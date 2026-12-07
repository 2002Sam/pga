"""HTTP API (services/api in the spec's layout).

Phase 1 has no authentication: run it single-tenant on a trusted network.
Every endpoint here acts as the USER, except /events, which ingests external
content (Origin.EXTERNAL) that can raise tension but never change goals.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi import Path as Path_
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from pga import __version__, permissions, qa_pool
from pga.aims import AimError, AimService
from pga.bodies import BodyError, BodyService
from pga.evolution import EvolutionError, EvolutionService, r0_state, r0_tick
from pga.evolution.telemetry import SIGNALS
from pga.allocator import AllocationError, RunRequest
from pga.api import schemas as sc
from pga.chat import chat_turn
from pga.config import get_policy, get_settings
from pga.db.models import (Belief, Evidence, LinkedAgent, Job, Message, Notification, Responsibility, Run, Source,
                           TensionChange, UsageRecord, User)
from pga.db.session import get_sessionmaker
from pga.db.types import (PERPETUAL_STATUSES, TERMINAL_STATUSES, CommKind, FactType, JobStatus, NotificationStatus,
                          Origin, ResponsibilityStatus, RunStatus, SourceKind, utcnow)
from pga.llm import UsageContext, catalog
from pga.responsibility import (
    LimitExceeded, PermissionDenied, PromotionError, ResponsibilityError, TransitionError,
)
from pga.runtime import Runtime
from pga.notify import NotifyError
from pga.situation import SituationError
from pga.sources import SourceError
from pga.tension import IncomingEvidence, Signals
from pga.translation import GlossaryService
from pga.vault import VaultExportError, build_vault, export_vault, vault_zip
from pga.workflow import WorkflowError

_AGENT_TEST_LIMIT = threading.BoundedSemaphore(4)
from pga.workflow.scheduler import heartbeat

log = logging.getLogger("pga.api")

RuntimeFactory = Callable[[Session], Runtime]


VENDOR_ADAPTER = {"claude_code": "claude_local", "chatgpt": "codex_local", "codex": "codex_local", "hermes": "hermes_local",
                  "workbuddy": "codebuddy_local", "codebuddy": "codebuddy_local", "gemini": "gemini_local",
                  "antigravity": "antigravity_local", "agy": "antigravity_local"}


CONV_GAP = timedelta(hours=2)            # a pause longer than this starts a new conversation


def _agent_test_provider(provider, timeout_s: float):
    """Give an LLM probe a private deadline without changing the shared chat provider."""
    import copy
    from pga.llm.router import AnthropicProvider, ClaudeCLIProvider, GeminiCLIProvider, OpenAICompatibleProvider

    if isinstance(provider, OpenAICompatibleProvider):
        class DeadlineClient:
            def __init__(self, client, timeout):
                self._client, self._timeout = client, timeout

            def post(self, *args, **kwargs):
                kwargs["timeout"] = self._timeout
                return self._client.post(*args, **kwargs)

        probe = copy.copy(provider)
        probe.RETRIES = 0
        probe._client = DeadlineClient(provider._client, timeout_s)
        return probe
    if isinstance(provider, AnthropicProvider):
        probe = copy.copy(provider)
        probe._client = provider._client.with_options(timeout=timeout_s, max_retries=0)
        return probe
    if isinstance(provider, (ClaudeCLIProvider, GeminiCLIProvider)):
        probe = copy.copy(provider)
        probe.timeout_s = timeout_s
        return probe
    return provider


def _conversation_planets(rt, u, add, links, nodes, aim_ids, now) -> None:
    """Each conversation is a small planet: your recent talks orbit the model you talked to; the questions a
    motivation's agents are discussing orbit its black hole, tied to the agents that asked and answered them."""
    from datetime import timedelta as _td

    from pga.db.models import AgentRun, AimNote
    try:
        from pga.agents.pool import load as _load_pool
        adapters = {n: (a or {}).get("adapter") for n, a in (_load_pool().get("agents") or {}).items()}
    except Exception:  # noqa: BLE001 - no pool config: no planets for it
        adapters = {}
    model_node = {}                                              # pool agent → the octahedron of the model it runs
    for n in nodes:
        if n.get("kind") == "ai":
            for name, ad in adapters.items():
                if VENDOR_ADAPTER.get(n.get("vendor")) == ad:
                    model_node.setdefault(name, n["id"])
    since = now - _td(hours=48)
    convs: dict[str, dict] = {}
    for r in rt.session.scalars(select(AgentRun).where(AgentRun.user_id == u.id, AgentRun.parent_id.is_(None),
                                                       AgentRun.workflow == "ask", AgentRun.started_at >= since)
                                .order_by(AgentRun.started_at.desc()).limit(200)):
        cid = (r.data or {}).get("conversation") or f"run:{r.id}"
        c = convs.setdefault(cid, {"agent": (r.data or {}).get("agent") or r.agent, "title": " ".join((r.prompt or "").split())[:60],
                                   "turns": 0, "at": r.started_at, "folder": ((r.data or {}).get("project") or {}).get("id")})
        c["turns"] += 1
        c["title"] = " ".join((r.prompt or "").split())[:60] or c["title"]       # the first thing you said
    for cid, c in list(convs.items())[:14]:
        parent = model_node.get(c["agent"], "you")
        add({"id": f"cv:{cid}"[:180], "kind": "conv", "label": c["title"] or "对话", "agent": c["agent"], "parent": parent,
             "conversation": cid, "turns": c["turns"], "at": c["at"].isoformat()})
        links.append({"source": parent, "target": f"cv:{cid}"[:180], "kind": "conv"})
        if c.get("folder"):                                      # it worked in this folder
            links.append({"source": f"cv:{cid}"[:180], "target": f"fd:{c['folder']}", "kind": "rel", "rel": "references"})
    # the agents' self-dialogue: one planet per continuous conversation (questions less than CONV_GAP apart), not per question
    qs = list(rt.session.scalars(select(AimNote).where(AimNote.user_id == u.id, AimNote.kind == "question",
                                                       AimNote.aim_id.in_(aim_ids) if aim_ids else AimNote.id.is_(None))
                                 .order_by(AimNote.aim_id, AimNote.created_at)))
    sessions: list[list] = []
    for q in qs:
        if sessions and sessions[-1][-1].aim_id == q.aim_id and q.created_at - sessions[-1][-1].created_at <= CONV_GAP:
            sessions[-1].append(q)
        else:
            sessions.append([q])
    per_aim: dict = {}
    for sess in sorted(sessions, key=lambda x: x[-1].created_at, reverse=True):
        aim_id = sess[0].aim_id
        if per_aim.get(aim_id, 0) >= 6:                          # the latest few conversations of each motivation
            continue
        per_aim[aim_id] = per_aim.get(aim_id, 0) + 1
        first, last = sess[0], sess[-1]
        qid = f"cq:{first.id}"
        open_n = sum(q.status in ("open", "for_you") for q in sess)
        agents = sorted({a for q in sess for a in (q.agent, (q.data or {}).get("answered_by")) if a and a != "you"})
        add({"id": qid, "kind": "conv", "label": first.text[:80], "parent": f"aim:{aim_id}", "turns": len(sess),
             "open": open_n, "agents": agents, "at": last.created_at.isoformat(), "question": str(first.id),
             "status": "open" if open_n else "answered", "codes": [(q.data or {}).get("code") for q in sess][:40]})
        for who in agents:                                       # the agents who took part
            if who in model_node:
                links.append({"source": model_node[who], "target": qid, "kind": "talk"})

    # what the agents found out is not drawn piece by piece: it is curated into the motivation's knowledge dataset


SOURCE = {"claude_code": "claude", "codebuddy": "claude", "workbuddy": "claude", "codex": "codex", "hermes": "hermes"}


def run_steps(run) -> dict | None:
    """How one of PGA's agent runs went step by step (secrets redacted), when its agent kept the session."""
    from pga.hub.connectors import redact_how
    from pga.hub.steps import run_how
    h = run_how(run)
    return redact_how(h) if h and (h.get("steps") or h.get("effort")) else None


def create_app(session_factory: sessionmaker[Session] | None = None,
               runtime_factory: RuntimeFactory | None = None) -> FastAPI:
    make_runtime = runtime_factory or (lambda s: Runtime(s))

    def factory() -> sessionmaker[Session]:
        return session_factory or get_sessionmaker()

    from pga.mesh.config import load_mesh_config
    from pga.mesh.hub import MeshHub, router as mesh_router

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        cfg = load_mesh_config()
        hub = MeshHub(factory(), cfg) if cfg.enabled else None
        import asyncio
        app.state.mesh = hub
        app.state.mesh_factory = factory()
        app.state.mesh_setup_lock = asyncio.Lock()
        try:
            if hub:
                await hub.start()
            with factory()() as s:
                from pga.manager_dispatch import recover_manager_tasks
                recover_manager_tasks(s)
                GlossaryService(s).seed()
                s.commit()
            yield
        finally:
            if app.state.mesh:
                await app.state.mesh.close()

    app = FastAPI(title="Perpetual Generalist Agent", version=__version__, lifespan=lifespan,
                  description="Phase 1 core: translation gateway, responsibilities, tension, allocator, quota, audit.")

    from pga.filepreview import router as preview_router
    app.include_router(preview_router)
    app.include_router(mesh_router)
    from pga.updates import router as updates_router
    app.include_router(updates_router)

    def get_rt() -> Iterator[Runtime]:
        session = factory()()
        try:
            yield make_runtime(session)
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    # ---------------------------------------------------------------- errors

    def _err(status: int):
        async def handler(_: Request, exc: Exception) -> JSONResponse:
            body: dict[str, Any] = {"error": type(exc).__name__, "detail": str(exc)}
            if isinstance(exc, PromotionError):
                body["failures"] = exc.failures
            return JSONResponse(status_code=status, content=body)
        return handler

    for exc_type, status in [(PermissionDenied, 403), (permissions.PermissionChangeDenied, 403),
                             (PermissionError, 403), (TransitionError, 409), (PromotionError, 409),
                             (LimitExceeded, 409), (StaleDataError, 409), (SituationError, 422),
                             (AllocationError, 422), (ResponsibilityError, 422), (SourceError, 422),
                             (NotifyError, 422), (WorkflowError, 409), (VaultExportError, 422), (AimError, 422), (BodyError, 422), (EvolutionError, 409)]:
        app.add_exception_handler(exc_type, _err(status))

    def user_or_404(rt: Runtime, user_id: uuid.UUID) -> User:
        u = rt.session.get(User, user_id)
        if u is None:
            raise HTTPException(404, "user not found")
        return u

    def resp_or_404(rt: Runtime, rid: uuid.UUID) -> Responsibility:
        r = rt.session.get(Responsibility, rid)
        if r is None:
            raise HTTPException(404, "responsibility not found")
        return r

    def user_ctx(user: User) -> UsageContext:
        return UsageContext(category="user_reserve", proactive=False, user_id=user.id)

    def canonical(rt: Runtime, user: User, text: str) -> tuple[str, str | None]:
        """User-typed text → (canonical_en, raw_text-if-translated)."""
        if not text:
            return text, None
        with rt.billing(user_ctx(user)):
            en, _lang, _status, _ = rt.gateway.to_canonical(text, user.id)
        return en, (text if en != text else None)

    def relayer(rt: Runtime, user: User, ref: str) -> None:
        """An item changed: cut its pyramid by rule now (so every process has something), and queue the model build."""
        rt.layers.build(user, ref, use_model=False)
        rt.workflow.enqueue("layers.build", user_id=user.id, payload={"ref": ref}, dedupe_key=f"layers:{ref}",
                            created_by=Origin.USER, priority=60)

    # ---------------------------------------------------------------- web app

    WEB = Path(__file__).resolve().parent.parent / "web"

    @app.get("/", include_in_schema=False)
    def web_app() -> FileResponse:
        """PGA: the trees as bars on the left; a tree beside its dialogue; everyday chats; the two models and the library."""
        return FileResponse(WEB / "app.html", headers={"Cache-Control": "no-cache"})   # windows on the stage load it too: never a stale copy

    # the pages before the forest, kept as they were (the old workbench embeds the old sky as its map)
    @app.get("/archive/console", include_in_schema=False)
    def web_archive_console() -> FileResponse:
        return FileResponse(WEB / "archive" / "console.html")

    @app.get("/archive/sky", include_in_schema=False)
    def web_archive_sky() -> FileResponse:
        return FileResponse(WEB / "archive" / "sky.html")

    @app.get("/console", include_in_schema=False)
    def web_console(request: Request):
        """Old links to the workbench land on its archived copy."""
        return RedirectResponse("/archive/console" + (f"?{request.url.query}" if request.url.query else ""))

    @app.get("/forest", include_in_schema=False)
    def web_forest(request: Request):
        return RedirectResponse("/" + (f"?{request.url.query}" if request.url.query else ""))

    @app.get("/agents", include_in_schema=False)
    def web_agents() -> FileResponse:
        """The agents PGA works with: connections, quota, what each is doing, and who gets each kind of work first."""
        return FileResponse(WEB / "agents.html")

    @app.get("/tree", include_in_schema=False)
    def web_tree(request: Request):
        """Old links to a tree open it in the app."""
        q = dict(request.query_params)
        tree = "you" if q.pop("you", None) else q.pop("aim", "")
        from urllib.parse import urlencode
        return RedirectResponse("/?" + urlencode({**({"tree": tree} if tree else {}), **q}))

    @app.get("/ui/vendor/monaco/0.52.2/{asset:path}", include_in_schema=False)
    def editor_asset(asset: str) -> FileResponse:
        root = (WEB / "vendor" / "monaco" / "0.52.2").resolve()
        path = (root / asset).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise HTTPException(404, "no such editor asset")
        return FileResponse(path, headers={"Cache-Control": "public, max-age=31536000, immutable"})

    @app.get("/ui/vendor/pdfjs/6.5.438/{asset:path}", include_in_schema=False)
    def pdf_asset(asset: str) -> FileResponse:
        root = (WEB / "vendor" / "pdfjs").resolve()
        path = (root / asset).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise HTTPException(404, "no such PDF asset")
        return FileResponse(path, media_type="text/javascript" if path.suffix == ".mjs" else None,
                            headers={"Cache-Control": "public, max-age=31536000, immutable"})

    @app.get("/ui/file-page.html", include_in_schema=False)
    def web_file_page() -> FileResponse:
        """The stage's embedded file reader must be served before the script-only route."""
        return FileResponse(WEB / "file-page.html", media_type="text/html", headers={"Cache-Control": "no-cache"})

    @app.get("/ui/{name}", include_in_schema=False)
    def web_script(name: str) -> FileResponse:
        f = WEB / name
        if "/" in name or name.startswith(".") or not name.endswith((".js", ".css")) or not f.is_file():
            raise HTTPException(404, "no such script")
        return FileResponse(f, media_type="text/css" if name.endswith(".css") else "text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/v1/version", include_in_schema=False)
    def web_version() -> dict:
        """Which page the browser should be running: open pages compare it and refresh themselves when it changes."""
        fs = [WEB / "app.html", WEB / "app.css", WEB / "skins.css", WEB / "shell.js", WEB / "tree.js", *sorted(WEB.glob("app-*.js"))]
        sts = [f.stat() for f in fs if f.is_file()]
        return {"ui": f"{int(max(x.st_mtime for x in sts))}-{sum(x.st_size for x in sts)}", "branch_copy": True, "branch_reply_titles": True, "branch_question_titles": True, "conversation_projects": True, "project_shared_context": True, "file_view": True, "knowledge_capture": True, "history_compaction": "model-summary-v2"}

    ICONS = Path(__file__).resolve().parent.parent / "web" / "icons"

    @app.get("/icons/{name}", include_in_schema=False)
    def web_icon(name: str) -> FileResponse:
        f = ICONS / name
        if "/" in name or name.startswith(".") or not f.is_file():
            raise HTTPException(404, "no such icon")
        return FileResponse(f, headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def web_manifest() -> JSONResponse:
        """So the app installed from the browser (and its Dock icon) gets the real icon, not a letter."""
        return JSONResponse({"name": "PGA 助理", "short_name": "PGA", "start_url": "/", "scope": "/", "display": "standalone",
                             "background_color": "#05070b", "theme_color": "#0b0f16",
                             "icons": [{"src": "/icons/icon-192.png?v=witch-cat-1", "sizes": "192x192", "type": "image/png"},
                                       {"src": "/icons/icon-512.png?v=witch-cat-1", "sizes": "512x512", "type": "image/png"}]},
                            media_type="application/manifest+json")

    @app.get("/mobile/", include_in_schema=False)
    @app.get("/mobile", include_in_schema=False)
    def mobile_home() -> FileResponse:
        """Small offline-capable companion for iPhone and other mobile browsers."""
        return FileResponse(WEB / "mobile.html", media_type="text/html")

    @app.get("/mobile/{name}", include_in_schema=False)
    def mobile_assets(name: str) -> FileResponse:
        if name not in {"mobile.js", "mobile.css", "mobile.webmanifest", "mobile-sw.js"}:
            raise HTTPException(404, "no such mobile asset")
        return FileResponse(WEB / name)

    # ---------------------------------------------------------------- health

    @app.get("/healthz")
    def healthz() -> dict:
        p = get_policy()
        out = {"ok": True, "llm_provider": p.llm.provider, **_system_brief()}
        if catalog.CONFIG.exists():                                  # Settings → 模型与 API
            m = catalog.load()
            pid = m["model"]["provider"]
            out.update(llm_provider=pid, llm_provider_name=m["providers"].get(pid, {}).get("name", pid))
        return out

    def _system_brief() -> dict:
        """The owner and the last recovery (shown once in the UI after PGA comes back)."""
        from pga import snapshot
        from pga.owner import owner_id
        with factory()() as s:
            own = owner_id(s)
            rec = snapshot.last(s, "recovered")
            r = (rec.data or {}).get("recovery") if rec else None
            return {"owner": str(own) if own else None,
                    "recovery": {"id": str(rec.id), "at": rec.at.isoformat(), "downtime_s": r.get("downtime_s"),
                                 "clean_stop": r.get("clean_stop"), "requeued": len(r.get("requeued_jobs") or []),
                                 "interrupted": (r.get("interrupted_runs") or 0) + (r.get("interrupted_agent_runs") or 0),
                                 "overdue": r.get("overdue_jobs")} if rec and r else None}

    # ---------------------------------------------------------------- users

    @app.post("/v1/users", response_model=sc.UserOut, status_code=201)
    def create_user(body: sc.UserCreate, rt: Runtime = Depends(get_rt)):
        pp = permissions.create_default_policy(rt.session, rt.policy)
        u = User(locale=body.locale, timezone=body.timezone, preferences=body.preferences,
                 model_language=rt.policy.locale.model_language, permission_policy_id=pp.id)
        rt.session.add(u)
        rt.session.flush()
        return u

    @app.get("/v1/users/{user_id}", response_model=sc.UserOut)
    def get_user(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        return user_or_404(rt, user_id)

    # ---------------------------------------------------------------- 世界树: every conversation in one hierarchy of topics (pga.worldtree)
    WORLD_BUILD: dict[str, dict] = {}
    INPUTS_INDEX: dict[str, dict] = {}

    def world_node_or_404(rt, u, node_id):
        from pga.worldtree import WorldTree
        n = WorldTree(rt).get(u, node_id)
        if n is None:
            raise HTTPException(404, "no such topic")
        return n

    PLACING: dict[str, float] = {}

    def place_soon(uid: uuid.UUID, delay: float = 20.0) -> None:
        """A conversation just got a question: in a moment (once the answer is in) it is placed in the world tree."""
        import threading
        import time as _t
        key = str(uid)
        if _t.time() - PLACING.get(key, 0) < 15:
            return
        PLACING[key] = _t.time()
        sm = factory()

        def run() -> None:
            _t.sleep(delay)
            from pga.worldtree import WorldTree, WorldTreeDeferred
            with sm() as s2:
                try:
                    rt2 = make_runtime(s2)
                    user = s2.get(User, uid)
                    wt = WorldTree(rt2)
                    if user is not None and wt.built(user):
                        wt.place(user, limit=20)
                        s2.commit()
                except WorldTreeDeferred:
                    s2.rollback()
                except Exception:  # noqa: BLE001
                    log.exception("placing a new conversation failed")
                    s2.rollback()
        threading.Thread(target=run, daemon=True, name="pga-world-place").start()

    @app.get("/v1/users/{user_id}/world")
    def world_tree(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga.worldtree import WorldTree
        u = user_or_404(rt, user_id)
        return {**WorldTree(rt).out(u), "building": WORLD_BUILD.get(str(u.id))}

    @app.post("/v1/users/{user_id}/world/build", status_code=202)
    def world_build(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Build the world tree from all your conversations (a model groups them and summarises each topic). Runs in the
        background; GET /world shows how far it is."""
        import threading
        u = user_or_404(rt, user_id)
        key = str(u.id)
        if (WORLD_BUILD.get(key) or {}).get("state") == "running":
            return WORLD_BUILD[key]
        WORLD_BUILD[key] = {"state": "running", "step": "start", "done": 0, "total": 0, "at": utcnow().isoformat()}
        sm = factory()

        def run() -> None:
            from pga.worldtree import WorldTree, WorldTreeDeferred
            def say(step, done, total):
                WORLD_BUILD[key].update(step=step, done=done, total=total)
            with sm() as s2:
                rt2 = make_runtime(s2)
                try:
                    user = s2.get(type(u), u.id)
                    with rt2.billing(user_ctx(user)):
                        r = WorldTree(rt2).build(user, progress=say)
                    s2.commit()
                    WORLD_BUILD[key].update(state="done", result=r)
                except WorldTreeDeferred as exc:
                    s2.rollback()
                    WORLD_BUILD[key].update(state="deferred", error=str(exc))
                except Exception as exc:  # noqa: BLE001
                    log.exception("world tree build failed")
                    s2.rollback()
                    WORLD_BUILD[key].update(state="error", error=str(exc)[:300])
        threading.Thread(target=run, daemon=True, name="pga-world-build").start()
        return WORLD_BUILD[key]

    @app.post("/v1/users/{user_id}/world/place")
    def world_place(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """New conversations to their place now (it also happens on its own every few minutes), and stale summaries rewritten."""
        from pga.worldtree import WorldTree, WorldTreeDeferred
        u = user_or_404(rt, user_id)
        wt = WorldTree(rt)
        try:
            with rt.billing(user_ctx(u)):
                return {**wt.place(u), **wt.refresh(u, limit=24)}
        except WorldTreeDeferred as exc:
            raise HTTPException(429, str(exc)) from exc

    @app.post("/v1/users/{user_id}/polish")
    def polish_prompt(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """提示词润色: a few polished versions of what you are about to send, written with your personal model (pga.polish)."""
        from pga.polish import polish
        u = user_or_404(rt, user_id)
        try:
            with rt.billing(user_ctx(u)):
                return {"versions": polish(rt, u, str(body.get("text") or ""), int(body.get("n") or 3), str(body.get("conversation") or "") or None)}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    # ------------------------------------------------ 做梦: looking back while you are away, tidying with your say-so (pga.dream)
    @app.get("/v1/users/{user_id}/dreams")
    def dreams_list(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga.db.models import Dream
        from pga.dream import Dreamer, cfg
        u = user_or_404(rt, user_id)
        dm = Dreamer(rt)
        ds = rt.session.scalars(select(Dream).where(Dream.user_id == u.id).order_by(Dream.created_at.desc()).limit(12))
        return {"settings": cfg(u), "dreams": [dm.view(d) for d in ds]}

    @app.post("/v1/users/{user_id}/dreams")
    def dreams_now(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Dream now instead of waiting until you are away."""
        from pga.dream import Dreamer
        from pga.worldtree import WorldTreeDeferred
        u = user_or_404(rt, user_id)
        dm = Dreamer(rt)
        try:
            with rt.billing(user_ctx(u)):
                d = dm.dream(u)
        except WorldTreeDeferred as exc:
            raise HTTPException(429, str(exc)) from exc
        if d is None:
            raise HTTPException(422, "nothing to dream over yet: the world tree has no conversations with a gist")
        return dm.view(d)

    @app.post("/v1/users/{user_id}/dreams/{dream_id}/ops/{i}")
    def dreams_decide(user_id: uuid.UUID, dream_id: uuid.UUID, i: int, body: dict, rt: Runtime = Depends(get_rt)):
        """Approve a proposal (it is carried out now) or reject it, with your reason if you like."""
        from pga.db.models import Dream
        from pga.dream import Dreamer
        u = user_or_404(rt, user_id)
        d = rt.session.get(Dream, dream_id)
        if d is None or d.user_id != u.id:
            raise HTTPException(404, "no such dream")
        dm = Dreamer(rt)
        try:
            dm.decide(u, d, i, bool(body.get("approve")), str(body.get("reason") or ""))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return dm.view(d)

    @app.put("/v1/users/{user_id}/dream-settings")
    def dreams_settings(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga.dream import cfg
        u = user_or_404(rt, user_id)
        u.preferences = {**(u.preferences or {}), "dream": {**cfg(u), "on": bool(body.get("on"))}}
        return cfg(u)

    @app.patch("/v1/world/{node_id}")
    def world_edit(node_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Rename a topic, or move a topic or conversation under another topic."""
        from pga.db.models import WorldNode
        from pga.worldtree import WorldTree
        n0 = rt.session.get(WorldNode, node_id)
        if n0 is None:
            raise HTTPException(404, "no such topic")
        u = user_or_404(rt, n0.user_id)
        wt = WorldTree(rt)
        wt.edit(u, n0, title=str(body.get("title") or "") or None,
                summary=str(body["summary"]) if "summary" in body else None, gist=str(body["gist"]) if "gist" in body else None)
        if body.get("parent"):
            try:
                wt.move(u, n0, world_node_or_404(rt, u, uuid.UUID(str(body["parent"]))))
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        rt.session.flush()
        return {"id": str(n0.id), "title": n0.title, "parent": str(n0.parent_id) if n0.parent_id else None}

    @app.post("/v1/world/{node_id}/children", status_code=201)
    def world_add(node_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """A topic you add by hand, under this one."""
        from pga.db.models import WorldNode
        from pga.worldtree import WorldTree
        n0 = rt.session.get(WorldNode, node_id)
        if n0 is None or n0.kind == "leaf":
            raise HTTPException(404, "no such topic")
        title = str(body.get("title") or "").strip()
        if not title:
            raise HTTPException(422, "a title is needed")
        m = WorldTree(rt).add_topic(user_or_404(rt, n0.user_id), n0, title, str(body.get("summary") or ""))
        return {"id": str(m.id), "title": m.title}

    @app.delete("/v1/world/{node_id}")
    def world_remove(node_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """A topic goes (its parts move up a level); a conversation leaves the tree (it stays in 所有对话)."""
        from pga.db.models import WorldNode
        from pga.worldtree import WorldTree
        n0 = rt.session.get(WorldNode, node_id)
        if n0 is None:
            raise HTTPException(404, "no such topic")
        try:
            return WorldTree(rt).remove(user_or_404(rt, n0.user_id), n0)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/users/{user_id}/world/search")
    def world_search(user_id: uuid.UUID, q: str = Query(..., min_length=1, max_length=200), rt: Runtime = Depends(get_rt)):
        from pga.worldtree import WorldTree
        u = user_or_404(rt, user_id)
        wt = WorldTree(rt)
        return [{"id": str(n.id), "title": n.title, "kind": n.kind, "gist": (n.data or {}).get("gist"), "summary": n.summary[:200],
                 "path": " › ".join(x.title for x in wt.path(n)[1:-1])} for n in wt.search(u, q)]

    @app.post("/v1/world/{node_id}/expand")
    def world_expand(node_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Grow a topic one level down: directions worth taking next, as planned subtopics."""
        from pga.db.models import WorldNode
        from pga.worldtree import WorldTree, WorldTreeDeferred
        n0 = rt.session.get(WorldNode, node_id)
        if n0 is None:
            raise HTTPException(404, "no such topic")
        u = user_or_404(rt, n0.user_id)
        try:
            with rt.billing(user_ctx(u)):
                made = WorldTree(rt).expand(u, n0)
        except WorldTreeDeferred as exc:
            raise HTTPException(429, str(exc)) from exc
        return [{"id": str(m.id), "title": m.title, "summary": m.summary} for m in made]

    @app.get("/v1/world/{node_id}/context")
    def world_context(node_id: uuid.UUID, q: str = "", rt: Runtime = Depends(get_rt)):
        """What an agent reads when you talk to this topic."""
        from pga.db.models import WorldNode
        from pga.worldtree import WorldTree
        n0 = rt.session.get(WorldNode, node_id)
        if n0 is None:
            raise HTTPException(404, "no such topic")
        return {"context": WorldTree(rt).context(n0, q)}

    # ---------------------------------------------------------------- the finest level: segments, the data tree, every question
    @app.get("/v1/world/{node_id}/detail")
    def world_detail(node_id: uuid.UUID, split: bool = True, rt: Runtime = Depends(get_rt)):
        """A conversation in the world tree, in full: your questions, the segments they fall into (worked out once and
        kept), and its data tree (what it read, cited and did)."""
        from pga import segments as sg
        from pga.db.models import WorldNode
        n = rt.session.get(WorldNode, node_id)
        if n is None:
            raise HTTPException(404, "no such node")
        u = rt.session.get(User, n.user_id)
        if n.kind != "leaf":
            raise HTTPException(422, "only a conversation has segments")
        qs = sg.questions(rt, u, n.ref)
        with rt.billing(user_ctx(u)):
            segs = sg.segments(rt, u, n, qs, use_model=split)               # split=false: only what was worked out before
        rt.session.commit()
        return {"id": str(n.id), "ref": n.ref, "title": n.title, "questions": qs, "segments": segs,
                "context": sg.context(rt, u, n.ref) if split else None}

    @app.get("/v1/users/{user_id}/conversation-projects")
    def conversation_projects(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga import category_actions, projectsort, recycle
        from pga.db.models import AgentRun
        u = user_or_404(rt, user_id)
        st = projectsort.state(u)
        if not st.get("empty_cleanup") or not st.get("default_category_v1"):
            u = rt.session.get(User, user_id, with_for_update=True, populate_existing=True)
            st = projectsort.state(u)
            if not st.get("default_category_v1"):
                prefs = dict(u.preferences or {})
                for field in ("project_managers", "scoped_chats"):
                    prefs[field] = {k: projectsort.EVERYDAY if v == projectsort.LEGACY_EVERYDAY else v
                                    for k, v in prefs.get(field, {}).items()}
                shared = dict(prefs.get("project_shared", {}))
                old = shared.get(projectsort.LEGACY_EVERYDAY)
                if old and projectsort.EVERYDAY not in shared:
                    shared[projectsort.EVERYDAY] = {**old, "project": projectsort.EVERYDAY}
                    prefs["project_shared"] = shared
                u.preferences = prefs
                conversation = AgentRun.data["conversation"].as_string()
                for key in rt.session.scalars(select(conversation).where(
                        AgentRun.user_id == u.id, conversation.like("chat:free-%")).distinct()):
                    st["of"].setdefault(key, projectsort.EVERYDAY)
                st["default_category_v1"] = True
                projectsort.save(u, st)
            category_actions.clean_empty(rt.session, u)
        st = projectsort.state(u)
        merged = st.get("merged") or {}
        archived = set(recycle.archived(u))
        groups = st.get("archived_groups", {})
        return {"names": list(dict.fromkeys(merged.get(p, p) for p in [*st["list"], projectsort.EVERYDAY] if p not in groups or p == projectsort.EVERYDAY)),
                "archived_groups": list(groups), "category_aliases": list(merged), "archived_keys": sorted(archived),
                "deleted_keys": (u.preferences or {}).get("deleted_chat_keys", []),
                "of": {k: merged.get(v, v) for k, v in st["of"].items()},
                "drafts": {k: v for k, v in st.get("drafts", {}).items() if not k.startswith("chat:mt-") and k not in archived}}

    @app.post("/v1/users/{user_id}/conversation-projects/rename")
    def rename_conversation_project(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga import projectsort
        user = user_or_404(rt, user_id)
        rt.session.refresh(user, with_for_update=True)
        old, name = body.get("old"), body.get("name")
        if not isinstance(old, str) or not isinstance(name, str):
            raise HTTPException(422, "Section names are required")
        try:
            name = projectsort.rename(user, old, name)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        rt.session.commit()
        return {"project": name}

    @app.post("/v1/users/{user_id}/conversation-actions")
    def conversation_action(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga import category_actions
        user_or_404(rt, user_id)
        u = rt.session.get(User, user_id, with_for_update=True, populate_existing=True)
        try:
            category_actions.apply(rt.session, u, body.get("action"), body.get("project"), body.get("key"))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"ok": True}

    @app.post("/v1/users/{user_id}/conversation-projects")
    def conversation_project_set(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga import projectsort
        u = user_or_404(rt, user_id)
        project = str(body.get("project") or "").strip()
        create = body.get("create") is True
        prefix = "chat:mt-" if body.get("manager") is True and body.get("internal_only") is True else "chat:"
        key = f"{prefix}{uuid.uuid4().hex}" if create else str(body.get("key") or "")
        try:
            key = projectsort.assign(u, key, project, create=create)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        st = projectsort.state(u)
        if create:
            st["drafts"] = {**st.get("drafts", {}), key: {"at": utcnow().isoformat()}}
            projectsort.save(u, st)
            # A category is not itself a filesystem workspace. Bind only an
            # unambiguous registered project, never guess a path from its name.
            from pga.projects import Projects
            from pga import project_context
            manager_created = body.get("manager") is True
            manager = project_context.manager_key(u, st["of"][key]) if manager_created else ""
            acc = access_for(u, manager)
            prefs = (u.preferences or {}).get("agent_access") or {}
            explicit_folder = ((prefs.get("keys") or {}).get(manager) or {}).get("folder") if manager_created else acc["folder"]
            if not explicit_folder:
                matches = [p for p in Projects(rt.session).list(u.id)
                           if p.name.casefold() == st["of"][key].casefold() and os.path.isdir(p.path)]
                if len(matches) == 1:
                    acc = {**acc, "folder": matches[0].path}
                    if not manager_created and not prefs.get("default"):
                        acc["access"] = "full" if matches[0].full_access else "read"
            access_for(u, key, acc)
        return {"key": key, "project": st["of"][key], "created": create}

    @app.get("/v1/users/{user_id}/project-context")
    def project_context_view(user_id: uuid.UUID, project: str, rt: Runtime = Depends(get_rt)):
        from pga import project_context
        try:
            return project_context.view(rt, user_or_404(rt, user_id), project)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.put("/v1/users/{user_id}/project-context")
    def project_context_save(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga import project_context
        try:
            return project_context.update(rt, user_or_404(rt, user_id), str(body.get("project") or ""), body)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/users/{user_id}/unread-projects")
    def unread_projects(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga import project_context
        return project_context.unread_projects(rt, user_or_404(rt, user_id))

    @app.get("/v1/users/{user_id}/project-activity")
    def project_activity(user_id: uuid.UUID, project: str, rt: Runtime = Depends(get_rt)):
        from pga import project_context
        return project_context.activity(rt, user_or_404(rt, user_id), project)

    @app.post("/v1/users/{user_id}/task-results/{run_id}/seen")
    def task_result_seen(user_id: uuid.UUID, run_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga.db.models import AgentRun
        run = rt.session.scalar(select(AgentRun).where(
            AgentRun.id == run_id, AgentRun.user_id == user_id, AgentRun.workflow == "ask",
            AgentRun.parent_id.is_(None), AgentRun.status == "SUCCEEDED").with_for_update())
        if run is None:
            raise HTTPException(404, "task result not found")
        if (run.data or {}).get("result_unread"):
            run.data = {**run.data, "result_unread": False}
        rt.session.commit()
        return {"seen": True}

    @app.post("/v1/users/{user_id}/project-map")
    def project_map(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """A category's manager page: its conversations as a tree of what grew from what and what was wired into what
        (the stage sends the wires it shows), the world-tree topics they sit under, and the manager's conversation key."""
        from pga import project_context
        u = user_or_404(rt, user_id)
        try:
            project = str(body.get("project") or "")
            if body.get("manager_only") is True:
                # Opening a manager needs its stable conversation key; building the
                # full graph and timeline overview can happen after its page appears.
                if body.get("create_category") is True:
                    from pga import projectsort
                    if not isinstance(body.get("project"), str):
                        raise ValueError("Invalid conversation category")
                    rt.session.refresh(u, with_for_update=True)
                    project = projectsort.ensure_category(u, project.strip())
                else:
                    project = project_context.project_name(u, project)
                manager = project_context.manager_key(u, project)
                defaults = project_context.manager_defaults(u, project)
                rt.session.commit()
                return {"project": project, "manager": manager, "defaults": defaults}
            project_context.save_refs(u, body.get("shown"), body.get("refs"))
            out = project_context.overview(rt, u, project)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        rt.session.commit()
        return out

    @app.get("/v1/users/{user_id}/project-context/search")
    def project_context_search(user_id: uuid.UUID, project: str, q: str = Query(min_length=1, max_length=600), page: int = Query(1, ge=1), page_size: int = Query(8, ge=1, le=30), rt: Runtime = Depends(get_rt)):
        from pga import project_context
        try:
            return project_context.search_page(rt, user_or_404(rt, user_id), project, q, page, page_size)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/users/{user_id}/project-context/importable")
    def project_context_importable(user_id: uuid.UUID, key: str = Query("", max_length=120), rt: Runtime = Depends(get_rt)):
        from pga import project_context
        return {"categories": project_context.importable(rt, user_or_404(rt, user_id), key)}

    @app.post("/v1/users/{user_id}/projects/sort")
    def projects_sort(user_id: uuid.UUID, again: bool = Query(False), rt: Runtime = Depends(get_rt)):
        """File the conversations not filed yet under their projects (pga.projectsort); the import pipeline does it too.
        again: file every conversation afresh."""
        from pga import projectsort
        u = user_or_404(rt, user_id)
        with rt.billing(user_ctx(u)):
            return projectsort.sort(rt, u, limit=600, again=again)

    INPUTS: dict[str, tuple[float, list]] = {}

    @app.get("/v1/users/{user_id}/inputs")
    def recent_inputs(user_id: uuid.UUID, limit: int = Query(80, ge=1, le=300), rt: Runtime = Depends(get_rt)):
        """What you typed lately, across every conversation, newest first (your words only), each with where it opens."""
        import time as _t
        from pga import segments as sg
        from pga.redact import redact
        from pga.timeline import Timeline
        u = user_or_404(rt, user_id)
        hit = INPUTS.get(str(u.id))
        if hit and _t.time() - hit[0] < 45:
            return {"inputs": hit[1][:limit]}
        items = sorted(Timeline(rt).items(u, utcnow() - timedelta(days=30)), key=lambda it: max(it.times) if it.times else utcnow(), reverse=True)[:30]
        out = []
        for it in items:
            try:
                qs = sg.questions(rt, u, it.key)[-8:]
            except Exception:  # noqa: BLE001 - one unreadable conversation does not stop the list
                continue
            for q in qs:
                text = redact(re.sub(r'@"[^"]*"|@\S+\.(?:png|jpe?g|gif|webp|pdf)\b', "📎", q["text"]).strip())   # an attached file: its path says nothing
                if len(re.sub(r"\W", "", text)) < 2 or text.startswith("[System"):     # "。", a bare file: nothing to find it by
                    continue
                out.append({"key": it.key, "title": it.title, "text": text[:400], "at": q.get("at") or (max(it.times).isoformat() if it.times else None), "run": q.get("run")})
        out.sort(key=lambda q: q.get("at") or "", reverse=True)
        INPUTS[str(u.id)] = (_t.time(), out)
        return {"inputs": out[:limit]}

    @app.get("/v1/users/{user_id}/chats/{key}/questions")
    def chat_questions(user_id: uuid.UUID, key: str, rt: Runtime = Depends(get_rt)):
        """What you asked in one conversation, oldest first: your words only, each with the turn it opens at (no model call)."""
        from pga import segments as sg
        u = user_or_404(rt, user_id)
        return {"key": key, "questions": sg.questions(rt, u, key)}

    @app.get("/v1/users/{user_id}/world/{node_id}/questions")
    def world_questions(user_id: uuid.UUID, node_id: uuid.UUID, limit: int = Query(80, ge=1, le=400), rt: Runtime = Depends(get_rt)):
        """A project's questions: what you asked in every conversation filed under this folder of the world tree, newest first
        (your words only, no answers), each with the conversation and the turn it opens at."""
        from pga import segments as sg
        from pga.db.models import WorldNode
        from pga.worldtree import WorldTree
        u = user_or_404(rt, user_id)
        n = rt.session.get(WorldNode, node_id)
        if n is None or n.user_id != u.id:
            raise HTTPException(404, "no such folder")
        out = []
        for leaf in WorldTree(rt).leaves_under(n):
            if leaf.kind != "leaf" or not leaf.ref or (leaf.data or {}).get("hidden"):
                continue
            for q in sg.questions(rt, u, leaf.ref)[-40:]:
                if q["text"].lstrip().startswith("[System"):           # notes the app wrote into the chat, not yours
                    continue
                out.append({"key": leaf.ref, "title": leaf.title, "text": q["text"][:600], "at": q.get("at"), "run": q.get("run"), "i": q["i"]})
        out.sort(key=lambda q: q.get("at") or "", reverse=True)
        return {"folder": {"id": str(n.id), "title": n.title}, "questions": out[:limit]}

    @app.get("/v1/users/{user_id}/chats/{key}/context")
    def chat_context(user_id: uuid.UUID, key: str, rt: Runtime = Depends(get_rt)):
        """One conversation's data tree, and its segments when it is in the world tree (worked out once and kept)."""
        from pga import segments as sg
        from pga.worldtree import WorldTree
        u = user_or_404(rt, user_id)
        leaf = WorldTree(rt).leaf_of(u, key)
        qs = sg.questions(rt, u, key)
        segs = []
        if leaf is not None:
            with rt.billing(user_ctx(u)):
                segs = sg.segments(rt, u, leaf, qs)
            rt.session.commit()
        return {"key": key, "leaf": str(leaf.id) if leaf else None, "questions": qs, "segments": segs, "context": sg.context(rt, u, key)}

    @app.get("/v1/users/{user_id}/inputs-index")
    def inputs_index_get(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga import segments as sg
        u = user_or_404(rt, user_id)
        p = sg.INDEX_DIR / f"{u.id}.md"
        return {**(INPUTS_INDEX.get(str(u.id)) or {}), "path": str(p), "exists": p.exists(),
                "updated": datetime.fromtimestamp(p.stat().st_mtime).isoformat() if p.exists() else None}

    @app.post("/v1/users/{user_id}/inputs-index", status_code=202)
    def inputs_index_build(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Write every question you asked into one file (notes/inputs/<you>.md), by topic, conversation and segment."""
        import threading
        u = user_or_404(rt, user_id)
        key = str(u.id)
        if (INPUTS_INDEX.get(key) or {}).get("state") == "running":
            return INPUTS_INDEX[key]
        INPUTS_INDEX[key] = {"state": "running"}
        sm = factory()

        def run() -> None:
            from pga import segments as sg
            with sm() as s2:
                try:
                    rt2 = make_runtime(s2)
                    INPUTS_INDEX[key] = {"state": "done", **sg.build_index(rt2, s2.get(User, u.id))}
                    s2.commit()
                except Exception as exc:  # noqa: BLE001
                    log.exception("the questions index failed")
                    s2.rollback()
                    INPUTS_INDEX[key] = {"state": "error", "error": str(exc)[:300]}
        threading.Thread(target=run, daemon=True, name="pga-inputs-index").start()
        return INPUTS_INDEX[key]

    # ---------------------------------------------------------------- 无限画布 (pga.canvas) and the notepad (pga.pad)
    @app.get("/v1/users/{user_id}/canvas")
    def canvas_board(user_id: uuid.UUID, world: str = "top", rt: Runtime = Depends(get_rt)):
        """The board for a topic of the world tree (`world` = its id, or "top"): made from the tree the first time."""
        from pga.canvas import Boards, CanvasError
        u = user_or_404(rt, user_id)
        try:
            b = Boards(rt)
            c = b.board(u, world)
            rt.session.commit()
            return b.out(u, c)
        except CanvasError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.put("/v1/users/{user_id}/canvas/{canvas_id}")
    def canvas_save(user_id: uuid.UUID, canvas_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga.canvas import Boards, CanvasConflict, CanvasError
        u = user_or_404(rt, user_id)
        try:
            c = Boards(rt).save(u, canvas_id, body.get("data"), body.get("rev"))
            rt.session.commit()
            return {"rev": c.rev}
        except CanvasConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except CanvasError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/v1/users/{user_id}/canvas/merge")
    def canvas_merge(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """The output node: what its branches said, merged into one answer."""
        from pga.agents.council import CouncilError
        from pga.canvas import Boards, CanvasError
        u = user_or_404(rt, user_id)
        try:
            with rt.billing(user_ctx(u)):
                text = Boards(rt).merge(u, str(body.get("question") or ""), [p for p in body.get("parts") or [] if isinstance(p, dict)])
            rt.session.commit()
            return {"text": text}
        except (CanvasError, CouncilError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/users/{user_id}/canvas-palette")
    def canvas_palette(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """What can become a node besides conversations: the skills on this machine and the pictures you uploaded."""
        from pga import canvas
        user_or_404(rt, user_id)
        return {"skills": canvas.skills(), "images": canvas.images()}

    @app.get("/v1/users/{user_id}/canvas-skill")
    def canvas_skill(user_id: uuid.UUID, path: str, rt: Runtime = Depends(get_rt)):
        from pga import canvas
        user_or_404(rt, user_id)
        try:
            return canvas.skill_text(path)
        except canvas.CanvasError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/v1/users/{user_id}/canvas-image")
    def canvas_image(user_id: uuid.UUID, path: str, rt: Runtime = Depends(get_rt)):
        from pga import canvas
        user_or_404(rt, user_id)
        try:
            return FileResponse(canvas.image_path(path), headers={"Cache-Control": "private, max-age=3600"})
        except canvas.CanvasError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/v1/users/{user_id}/pad")
    def pad_read(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga import pad
        u = user_or_404(rt, user_id)
        return pad.read(u.id)

    @app.put("/v1/users/{user_id}/pad")
    def pad_write(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Keep the notepad as you wrote it (a Markdown file), and which of its ideas went to which agent."""
        from pga import pad
        u = user_or_404(rt, user_id)
        try:
            return pad.write(u.id, body["text"] if isinstance(body.get("text"), str) else None, body.get("rev"),
                             body["sent"] if isinstance(body.get("sent"), list) else None)
        except pad.PadConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/net/test")
    def net_test():
        """Reach a handful of well-known endpoints from this machine, with PGA's proxy settings, and say how long each took."""
        from pga import netenv
        return netenv.probe()

    # ---------------------------------------------------------------- 归档整理 (pga.consolidate)
    def _tidy(fn):
        from pga import consolidate
        try:
            return fn()
        except consolidate.Deferred as exc:
            raise HTTPException(503, f"not now: {exc}") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/users/{user_id}/consolidate")
    def consolidate_log(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga import consolidate
        return {"log": consolidate.history(user_or_404(rt, user_id))[:20]}

    @app.post("/v1/users/{user_id}/consolidate/plan")
    def consolidate_plan(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """What tidying one folder would do: the conversations that stay, and the groups the older ones fall into. Changes nothing."""
        from pga import consolidate
        u = user_or_404(rt, user_id)
        if body.get("together"):
            return {"members": consolidate.category_members(rt, u, str(body.get("project") or "")[:80])}
        return _tidy(lambda: consolidate.plan(rt, u, str(body.get("project") or "")[:80], [str(k) for k in (body.get("protect") or [])][:200]))

    @app.post("/v1/users/{user_id}/consolidate/apply")
    def consolidate_apply(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """One group of a plan: written up as a new conversation; its originals archived."""
        from pga import consolidate
        u = user_or_404(rt, user_id)
        members = [str(k) for k in (body.get("members") or [])]
        return _tidy(lambda: consolidate.apply_group(rt, u, str(body.get("project") or "")[:80], str(body.get("title") or "归档")[:60],
                                                     members if body.get("together") else members[:200], all_dates=bool(body.get("together"))))

    @app.post("/v1/users/{user_id}/consolidate/undo")
    def consolidate_undo(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga import consolidate
        u = user_or_404(rt, user_id)
        return _tidy(lambda: consolidate.undo(rt, u, str(body.get("id") or "")))

    @app.post("/v1/users/{user_id}/consolidate/structure/plan")
    def consolidate_structure_plan(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga import consolidate
        u = user_or_404(rt, user_id)
        return _tidy(lambda: consolidate.structure_plan(rt, u))

    @app.post("/v1/users/{user_id}/consolidate/structure/apply")
    def consolidate_structure_apply(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga import consolidate
        u = user_or_404(rt, user_id)
        return _tidy(lambda: consolidate.structure_apply(rt, u, [m for m in (body.get("merges") or []) if isinstance(m, dict)][:30],
                                                         [m for m in (body.get("renames") or []) if isinstance(m, dict)][:30]))

    # ---------------------------------------------------------------- 备忘 (pga.memos)
    @app.get("/v1/users/{user_id}/memos")
    def memos_list(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga import memos
        return {"memos": memos.listing(user_or_404(rt, user_id).id)}

    @app.post("/v1/users/{user_id}/memos")
    def memos_new(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga import memos
        return memos.create(user_or_404(rt, user_id).id)

    @app.get("/v1/users/{user_id}/memos/{mid}")
    def memos_read(user_id: uuid.UUID, mid: str, rt: Runtime = Depends(get_rt)):
        from pga import memos
        try:
            return memos.read(user_or_404(rt, user_id).id, mid)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(404, "no such memo") from exc

    @app.put("/v1/users/{user_id}/memos/{mid}")
    def memos_write(user_id: uuid.UUID, mid: str, body: dict, rt: Runtime = Depends(get_rt)):
        from pga import memos
        if not isinstance(body.get("text"), str):
            raise HTTPException(422, "text required")
        try:
            return memos.write(user_or_404(rt, user_id).id, mid, body["text"], body.get("rev"))
        except memos.MemoConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, "no such memo") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.delete("/v1/users/{user_id}/memos/{mid}")
    def memos_delete(user_id: uuid.UUID, mid: str, rt: Runtime = Depends(get_rt)):
        from pga import memos
        try:
            memos.delete(user_or_404(rt, user_id).id, mid)
        except ValueError as exc:
            raise HTTPException(404, "no such memo") from exc
        return {"ok": True}

    @app.post("/v1/users/{user_id}/memo-suggest")
    def memo_suggest(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga import memos
        query = str(body.get("query") or "")
        open_keys = body.get("open_keys") if isinstance(body.get("open_keys"), list) else []
        limit = body.get("limit", 6)
        return memos.suggest(rt, user_or_404(rt, user_id), query, open_keys=open_keys, limit=limit)

    @app.post("/v1/users/{user_id}/memo-images")
    def memo_image_add(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga import memos
        try:
            return {"name": memos.save_image(user_or_404(rt, user_id).id, str(body.get("data") or ""))}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/users/{user_id}/memo-images/{name}")
    def memo_image_get(user_id: uuid.UUID, name: str, rt: Runtime = Depends(get_rt)):
        from fastapi.responses import FileResponse
        from pga import memos
        try:
            return FileResponse(memos.image_path(user_or_404(rt, user_id).id, name))
        except FileNotFoundError as exc:
            raise HTTPException(404, "no such picture") from exc

    # ---------------------------------------------------------------- 时间表 (pga.timetables)
    @app.get("/v1/users/{user_id}/timetables")
    def timetables_list(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga import timetables
        return {"timetables": timetables.listing(user_or_404(rt, user_id).id)}

    @app.post("/v1/users/{user_id}/timetables")
    def timetables_new(user_id: uuid.UUID, body: dict | None = None, rt: Runtime = Depends(get_rt)):
        from pga import timetables
        b = body if isinstance(body, dict) else {}
        try:
            return timetables.create(
                user_or_404(rt, user_id).id,
                tid=b.get("id"),
                title=b.get("title"),
                date_str=b.get("date"),
                ensure=bool(b.get("ensure")),
            )
        except timetables.TimetableConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/users/{user_id}/timetables/{tid}")
    def timetables_read(user_id: uuid.UUID, tid: str, rt: Runtime = Depends(get_rt)):
        from pga import timetables
        try:
            return timetables.read(user_or_404(rt, user_id).id, tid)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(404, "no such timetable") from exc

    @app.put("/v1/users/{user_id}/timetables/{tid}")
    def timetables_write(user_id: uuid.UUID, tid: str, body: dict, rt: Runtime = Depends(get_rt)):
        from pga import timetables
        if not isinstance(body, dict):
            raise HTTPException(422, "object body required")
        try:
            return timetables.write(
                user_or_404(rt, user_id).id,
                tid,
                title=body.get("title"),
                date_str=body.get("date"),
                blocks=body.get("blocks"),
                rev=body.get("rev"),
            )
        except timetables.TimetableConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, "no such timetable") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.delete("/v1/users/{user_id}/timetables/{tid}")
    def timetables_delete(user_id: uuid.UUID, tid: str, rt: Runtime = Depends(get_rt)):
        from pga import timetables
        try:
            timetables.delete(user_or_404(rt, user_id).id, tid)
        except ValueError as exc:
            raise HTTPException(404, "no such timetable") from exc
        return {"ok": True}

    # ---------------------------------------------------------------- 页面 (pga.pages): saved states of the stage
    @app.get("/v1/users/{user_id}/pages")
    def pages_list(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga import pages
        u = user_or_404(rt, user_id)
        return pages.list_pages(u.id)

    @app.get("/v1/users/{user_id}/pages/{page_id}")
    def pages_get(user_id: uuid.UUID, page_id: str, rt: Runtime = Depends(get_rt)):
        from pga import pages
        u = user_or_404(rt, user_id)
        try:
            return pages.get(u.id, page_id)
        except pages.PageError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.put("/v1/users/{user_id}/pages/{page_id}")
    def pages_put(user_id: uuid.UUID, page_id: str, body: dict, rt: Runtime = Depends(get_rt)):
        """Make a page or change it: its name, and/or the stage it holds (`snap`)."""
        from pga import pages
        u = user_or_404(rt, user_id)
        try:
            return pages.put(u.id, page_id, body.get("name") if isinstance(body.get("name"), str) else None,
                             body.get("snap") if "snap" in body else None)
        except pages.PageError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.delete("/v1/users/{user_id}/pages/{page_id}", status_code=204)
    def pages_delete(user_id: uuid.UUID, page_id: str, rt: Runtime = Depends(get_rt)):
        from pga import pages
        u = user_or_404(rt, user_id)
        try:
            pages.delete(u.id, page_id)
        except pages.PageError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.put("/v1/users/{user_id}/chat-world")
    def chat_world_set(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Which level a conversation talks to: itself (node empty), or a topic above it in the world tree."""
        from pga.worldtree import set_chat_node
        u = user_or_404(rt, user_id)
        key = str(body.get("key") or "")[:120]
        if not key:
            raise HTTPException(422, "key is needed")
        node = str(body.get("node") or "") or None
        if node:
            world_node_or_404(rt, u, uuid.UUID(node))
        set_chat_node(u, key, node)
        rt.session.flush()
        return {"key": key, "node": node}

    # ---------------------------------------------------------------- the fact graph (pga.kg, after graphiti)
    FACT_FILL: dict[str, dict] = {}

    @app.get("/v1/users/{user_id}/facts")
    def facts_overview(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """How much is in the fact graph, the newest facts, and the ones most recently found no longer true."""
        from pga.db.models import KgEdge, KgEntity
        from pga.kg.service import FactGraph
        u = user_or_404(rt, user_id)
        fg = FactGraph(rt)
        names = {x.id: x.name for x in rt.session.scalars(select(KgEntity).where(KgEntity.user_id == u.id))}
        cur = list(rt.session.scalars(select(KgEdge).where(KgEdge.user_id == u.id, KgEdge.expired_at.is_(None), KgEdge.invalid_at.is_(None))
                                      .order_by(KgEdge.created_at.desc()).limit(20)))
        old = list(rt.session.scalars(select(KgEdge).where(KgEdge.user_id == u.id, KgEdge.expired_at.is_not(None))
                                      .order_by(KgEdge.expired_at.desc()).limit(20)))
        return {**fg.stats(u), "pending": len(fg.pending(u)), "filling": FACT_FILL.get(str(u.id)),
                "recent": [fg.out_edge(e, names) for e in cur], "superseded": [fg.out_edge(e, names) for e in old]}

    @app.get("/v1/users/{user_id}/facts/search")
    def facts_search(user_id: uuid.UUID, q: str = Query(..., min_length=1, max_length=400), history: bool = False, rt: Runtime = Depends(get_rt)):
        from pga.db.models import KgEntity
        from pga.kg.service import FactGraph
        u = user_or_404(rt, user_id)
        fg = FactGraph(rt)
        names = {x.id: x.name for x in rt.session.scalars(select(KgEntity).where(KgEntity.user_id == u.id))}
        return [fg.out_edge(e, names) for e in fg.search(u, q, k=20, current_only=not history)]

    @app.post("/v1/users/{user_id}/facts/fill", status_code=202)
    def facts_fill(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Read your conversations into the fact graph, newest first (in the background; GET /facts shows how far)."""
        import threading
        u = user_or_404(rt, user_id)
        key = str(u.id)
        if (FACT_FILL.get(key) or {}).get("state") == "running":
            return FACT_FILL[key]
        days = int(body.get("days") or 30)
        limit = max(1, min(400, int(body.get("limit") or 60)))
        FACT_FILL[key] = {"state": "running", "done": 0, "total": 0, "now": "", "days": days}
        sm = factory()

        def run() -> None:
            from pga.kg.service import FactGraph, FactGraphDeferred
            def say(i, total, title):
                FACT_FILL[key].update(done=i, total=total, now=title[:60])
            with sm() as s2:
                rt2 = make_runtime(s2)
                user = s2.get(type(u), u.id)
                fg = FactGraph(rt2)
                try:
                    todo = fg.pending(user, since=utcnow() - timedelta(days=days))[:limit]
                    for i, x in enumerate(todo):
                        say(i, len(todo), x.get("title") or "")
                        try:
                            fg.ingest(user, x)
                            s2.commit()
                        except FactGraphDeferred as exc:
                            s2.rollback()
                            FACT_FILL[key].update(state="deferred", error=str(exc))
                            return
                        except Exception:  # noqa: BLE001 - one conversation failing does not stop the rest
                            log.exception("fact graph: %s failed", x.get("key"))
                            s2.rollback()
                    FACT_FILL[key].update(state="done", done=len(todo), total=len(todo))
                except Exception as exc:  # noqa: BLE001
                    log.exception("fact graph fill failed")
                    FACT_FILL[key].update(state="error", error=str(exc)[:300])
        threading.Thread(target=run, daemon=True, name="pga-fact-fill").start()
        return FACT_FILL[key]

    @app.get("/v1/world/{node_id}/facts")
    def world_facts(node_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """What the conversations under this topic established: what holds now, and what no longer does (and what replaced it)."""
        from pga.db.models import KgEntity, WorldNode
        from pga.kg.service import FactGraph
        from pga.worldtree import WorldTree
        n0 = rt.session.get(WorldNode, node_id)
        if n0 is None:
            raise HTTPException(404, "no such topic")
        u = user_or_404(rt, n0.user_id)
        fg = FactGraph(rt)
        refs = [n0.ref] if n0.kind == "leaf" and n0.ref else WorldTree(rt).refs_under(n0)
        cur, old = fg.topic_facts(u, refs, 40, 20)
        names = {x.id: x.name for x in rt.session.scalars(select(KgEntity).where(KgEntity.user_id == u.id))}
        return {"current": [fg.out_edge(e, names) for e in cur], "superseded": [fg.out_edge(e, names) for e in old]}

    # ---------------------------------------------------------------- the memory graph (pga.graph)
    @app.get("/v1/users/{user_id}/memory-graph")
    def memory_graph(user_id: uuid.UUID, days: int = Query(90, ge=1, le=3650), rt: Runtime = Depends(get_rt)):
        """Everything PGA remembers about you as nodes and edges: models, motivations, lines, conversations, knowledge, agents."""
        from pga.graph import build
        return build(rt, user_or_404(rt, user_id), days)

    @app.post("/v1/users/{user_id}/memory-graph/link", status_code=201)
    def memory_graph_link(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """A line you drew on the graph: a tree and knowledge → the tree references it; two pieces of knowledge → related."""
        from pga.bodies import BodyError
        from pga.graph import link
        try:
            return link(rt, user_or_404(rt, user_id), str(body.get("a") or ""), str(body.get("b") or ""), str(body.get("note") or "")[:500])
        except BodyError as exc:
            raise HTTPException(422, str(exc)) from exc

    # ---------------------------------------------------------------- while you are away (pga.idle)
    @app.post("/v1/users/{user_id}/activity")
    def user_activity(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """You are here (a click, a key, a scroll in any PGA page): what started on its own while you were away pauses."""
        from pga import idle
        return {"paused": idle.touch(rt.session, user_or_404(rt, user_id))}

    @app.get("/v1/users/{user_id}/idle")
    def user_idle(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga import idle
        u = user_or_404(rt, user_id)
        return {**idle.cfg(u), "last": idle.state(u).get("last"),
                "auto": [{"task": str(t.id), "aim": str(t.aim_id), "since": t.settings["_idle_since"]} for t in idle.auto_tasks(rt.session, u.id)]}

    @app.put("/v1/users/{user_id}/idle")
    def user_idle_set(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Whether your motivations start on their own while you are away, and after how many minutes."""
        from pga import idle
        u = user_or_404(rt, user_id)
        cur = idle.cfg(u)
        new = {"on": bool(body.get("on", cur["on"])), "minutes": int(body.get("minutes") or cur["minutes"])}
        u.preferences = {**(u.preferences or {}), "idle_run": new}
        rt.session.flush()
        return idle.cfg(u)

    @app.patch("/v1/users/{user_id}/preferences", response_model=sc.UserOut)
    def patch_preferences(user_id: uuid.UUID, body: sc.PreferencesPatch, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        u.preferences = {**(u.preferences or {}), **body.preferences}
        rt.session.flush()
        return u

    # ---------------------------------------------------------------- long-range aims (one solar system each)

    def aim_out(a) -> dict:
        return {"id": a.id, "text": a.text, "text_en": a.text_en, "position": a.position, "created_at": a.created_at}

    @app.get("/v1/users/{user_id}/aims")
    def list_aims(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        return [aim_out(a) for a in AimService(rt.session).list(user_or_404(rt, user_id))]

    @app.post("/v1/users/{user_id}/aims", status_code=201)
    def create_aim(user_id: uuid.UUID, body: sc.AimCreate, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        aims = AimService(rt.session)
        aims.list(u)                                     # adopt a legacy single aim first, so positions stay in order
        a = aims.create(u, body.text, canonical(rt, u, body.text.strip())[0])
        relayer(rt, u, f"aim:{a.id}")
        return aim_out(a)

    @app.patch("/v1/aims/{aim_id}")
    def update_aim(aim_id: uuid.UUID, body: sc.AimCreate, rt: Runtime = Depends(get_rt)):
        from pga.db.models import Aim
        a = rt.session.get(Aim, aim_id)
        if a is None:
            raise HTTPException(404, "aim not found")
        u = user_or_404(rt, a.user_id)
        a = AimService(rt.session).update(a, body.text, canonical(rt, u, body.text.strip())[0])
        relayer(rt, u, f"aim:{a.id}")
        return aim_out(a)

    @app.delete("/v1/aims/{aim_id}", status_code=204)
    def delete_aim(aim_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga.db.models import Aim
        a = rt.session.get(Aim, aim_id)
        if a is None:
            raise HTTPException(404, "aim not found")
        AimService(rt.session).delete(a)

    # ---------------------------------------------------------------- information pyramid (gist · brief · full)

    def layer_ref(rt: Runtime, user_id: uuid.UUID, ref: str):
        from pga.layers import LayerError
        try:
            src = rt.layers.source(ref)
        except LayerError as exc:
            raise HTTPException(404, str(exc)) from exc
        if src.user_id != user_id:
            raise HTTPException(404, "not found for this user")
        return src

    @app.get("/v1/users/{user_id}/layers")
    def get_layers(user_id: uuid.UUID, ref: str, rt: Runtime = Depends(get_rt)):
        """One item at three levels of detail: 1 gist (要点), 2 brief (概要), 3 full (全量)."""
        user_or_404(rt, user_id)
        layer_ref(rt, user_id, ref)
        return rt.layers.get(ref).as_dict()

    @app.post("/v1/users/{user_id}/layers/build")
    def build_layers(user_id: uuid.UUID, body: sc.LayersBuildIn, rt: Runtime = Depends(get_rt)):
        """Build the pyramid now (the user asked); otherwise the worker does it after every change."""
        u = user_or_404(rt, user_id)
        layer_ref(rt, user_id, body.ref)
        with rt.billing(user_ctx(u)):
            return rt.layers.build(u, body.ref, force=body.force).as_dict()

    # ---------------------------------------------------------------- bodies (databases, skills) and bridges

    def body_out(b) -> dict:
        return {"id": b.id, "ref": f"k:{b.id}", "kind": b.kind, "title": b.title, "title_en": b.title_en,
                "description": b.description, "aim_id": b.aim_id, "private": b.private, "origin": b.origin.value,
                "system": b.system, "compiled_at": b.compiled_at, "created_at": b.created_at}

    def bridge_out(br) -> dict:
        return {"id": br.id, "a": br.a_ref, "b": br.b_ref, "note": br.note, "kind": br.kind, "created_at": br.created_at}

    @app.get("/v1/users/{user_id}/bodies")
    def list_bodies(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        return [body_out(b) for b in BodyService(rt).list(user_id)]

    @app.post("/v1/users/{user_id}/bodies", status_code=201)
    def create_body(user_id: uuid.UUID, body: sc.BodyIn, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        title_en = canonical(rt, u, body.title)[0]
        desc_en = canonical(rt, u, body.description)[0] if body.description and not body.private else body.description
        b = BodyService(rt).create(u, kind=body.kind, title=body.title, title_en=title_en, description=body.description,
                                   description_en=desc_en, aim_id=body.aim_id, private=body.private)
        relayer(rt, u, f"k:{b.id}")
        return body_out(b)

    @app.patch("/v1/bodies/{body_id}")
    def patch_body(body_id: uuid.UUID, body: sc.BodyPatch, rt: Runtime = Depends(get_rt)):
        from pga.db.models import Body
        b = rt.session.get(Body, body_id)
        if b is None:
            raise HTTPException(404, "body not found")
        u = user_or_404(rt, b.user_id)
        if body.title is not None:
            b.title, b.title_en = body.title.strip(), canonical(rt, u, body.title.strip())[0]
        if body.description is not None:
            b.description = body.description.strip()
            b.description_en = canonical(rt, u, b.description)[0] if b.description and not b.private else b.description
        if body.private is not None:
            b.private = body.private
        if body.aim_id is not None:
            b.aim_id = AimService(rt.session).get(u.id, body.aim_id).id if body.aim_id else None
        rt.session.flush()
        if body.title is not None or body.description is not None or body.private is not None:
            relayer(rt, u, f"k:{b.id}")
        return body_out(b)

    @app.delete("/v1/bodies/{body_id}", status_code=204)
    def delete_body(body_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga.db.models import Body
        b = rt.session.get(Body, body_id)
        if b is None:
            raise HTTPException(404, "body not found")
        if b.system in ("user", "world"):
            raise HTTPException(409, "用户和世界知识库一直存在，不能删除")
        BodyService(rt).delete(b)

    @app.get("/v1/bodies/{body_id}/document")
    def body_document(body_id: uuid.UUID, lang: str = "", rt: Runtime = Depends(get_rt)):
        """A dataset as its pyramid: title, summary and the full text."""
        from pga.db.models import Body
        b = rt.session.get(Body, body_id)
        if b is None:
            raise HTTPException(404, "body not found")
        lv = rt.layers.rows([f"k:{b.id}"]).get(f"k:{b.id}", {})
        en = lang.startswith("en")
        out = {"id": b.id, "title": b.title, "system": b.system, "compiled_at": b.compiled_at,
               "gist": (lv[1].text_en if en else lv[1].text) if 1 in lv else b.title,
               "summary": (lv[2].text_en if en else lv[2].text) if 2 in lv else None,
               "full": b.description_en if en and b.description_en else b.description, "words": len((b.description_en or "").split()),
               "dims": ((b.data or {}).get("dims_en" if en else "dims")) if b.system == "user" else None}
        if en:
            from pga.i18n import translate_many
            out["title"] = translate_many(rt, [b.title], "en")[0]
        return out

    @app.post("/v1/users/{user_id}/knowledge-notes", status_code=201)
    def knowledge_note_create(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga.knowledge import distill
        try:
            return distill.create(rt, user_or_404(rt, user_id), str(body.get("conversation") or ""),
                                  str(body.get("title") or ""), str(body.get("id") or "") or None)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/users/{user_id}/knowledge-notes")
    def knowledge_notes_list(user_id: uuid.UUID, key: str = "", rt: Runtime = Depends(get_rt)):
        from pga.knowledge import distill
        user_or_404(rt, user_id)
        return {"notes": distill.listing(user_id, key)}

    @app.get("/v1/users/{user_id}/knowledge-notes/{kid}")
    def knowledge_note_read(user_id: uuid.UUID, kid: str, rt: Runtime = Depends(get_rt)):
        from pga.knowledge import distill
        user_or_404(rt, user_id)
        try:
            return distill.read(user_id, kid)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(404, "找不到这份知识汇总") from exc

    @app.post("/v1/users/{user_id}/knowledge/upload", status_code=201)
    def knowledge_upload(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Put a document into your knowledge base (text read on this machine; nothing is sent anywhere)."""
        from pga.knowledge.uploads import UploadError, save
        u = user_or_404(rt, user_id)
        try:
            b = save(rt, u.id, str(body.get("name") or ""), str(body.get("data") or ""),
                     uuid.UUID(str(body["aim_id"])) if body.get("aim_id") else None)
        except (UploadError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"id": str(b.id), "title": b.title, "chars": b.data["chars"], "passages": b.data["passages"]}

    @app.put("/v1/bodies/{body_id}/facts")
    def body_facts(body_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Edit the personal model yourself: add something about you, take an item out, rewrite a dimension's summary.
        What you change is kept when the model is rebuilt."""
        from pga.db.models import Body
        from pga.knowledge.datasets import DatasetError, edit_facts
        b = rt.session.get(Body, body_id)
        if b is None or b.system != "user":
            raise HTTPException(404, "not the personal model")
        try:
            return edit_facts(b, str(body.get("dim") or ""), add=body.get("add"), remove=body.get("remove"), summary=body.get("summary"))
        except DatasetError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/v1/bodies/{body_id}/compile")
    def compile_body(body_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Rebuild a curated dataset now (you asked), instead of waiting for its turn."""
        from pga.db.models import Body
        from pga.knowledge.datasets import Datasets
        b = rt.session.get(Body, body_id)
        if b is None or not b.system:
            raise HTTPException(404, "not a curated dataset")
        u = user_or_404(rt, b.user_id)
        with rt.billing(user_ctx(u)):
            out = Datasets(rt).compile(u, b)
        return {"status": out.status, "words": out.words, "note": out.note}

    @app.post("/v1/aims/{aim_id}/expand")
    def expand_aim(aim_id: uuid.UUID, per_kind: int = Query(5, ge=1, le=8), rt: Runtime = Depends(get_rt)):
        """Ask the model which databases and skills this ambition needs, and add them to its map."""
        from pga.db.models import Aim
        a = rt.session.get(Aim, aim_id)
        if a is None:
            raise HTTPException(404, "aim not found")
        u = user_or_404(rt, a.user_id)
        with rt.billing(user_ctx(u)):
            made = BodyService(rt).expand(u, a, per_kind=per_kind)
        return [body_out(b) for b in made]

    @app.get("/v1/users/{user_id}/bridges")
    def list_bridges(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        return [bridge_out(br) for br in BodyService(rt).bridges(user_id)]

    @app.post("/v1/users/{user_id}/bridges", status_code=201)
    def create_bridge(user_id: uuid.UUID, body: sc.BridgeIn, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        return bridge_out(BodyService(rt).bridge(user_id, body.a, body.b, body.note, body.kind))

    @app.delete("/v1/bridges/{bridge_id}", status_code=204)
    def delete_bridge(bridge_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga.db.models import Bridge
        br = rt.session.get(Bridge, bridge_id)
        if br is None:
            raise HTTPException(404, "bridge not found")
        rt.session.delete(br)

    # ---------------------------------------------------------------- R0 and the Evolution Loop

    def version_out(v, full: bool = False) -> dict:
        out = {"id": v.id, "label": v.label, "status": v.status, "parent_id": v.parent_id, "proposal_id": v.proposal_id,
               "round_id": v.round_id, "files": v.files, "verification": v.verification, "note": v.note, "branch": v.branch,
               "canary_until": v.canary_until, "created_at": v.created_at, "promoted_at": v.promoted_at,
               "patch_lines": len(v.patch.splitlines()) if v.patch else 0}
        if full:
            out["patch"] = v.patch
        return out

    def proposal_out(p) -> dict:
        return {"id": p.id, "code": p.code, "title": p.title, "problem": p.problem, "change": p.change, "proposer": p.proposer,
                "expected_gain": p.expected_gain, "risk": p.risk, "evaluation_plan": p.evaluation_plan, "files": p.files,
                "scores": p.scores, "value": p.value, "status": p.status, "evidence": p.evidence[-5:],
                "last_reviewed_at": p.last_reviewed_at, "created_at": p.created_at}

    @app.get("/v1/users/{user_id}/evolution")
    def evolution(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga.db.models import AgentVersion, EvolutionRound, ImprovementProposal, MotivationDecision
        user_or_404(rt, user_id)
        st = r0_state(rt, user_id)
        tele = []
        for k, sig in SIGNALS.items():
            v = (st.telemetry or {}).get(k, {})
            tele.append({"key": k, "label": sig.label_zh, "value": v.get("value"), "n": v.get("n", 0), "good": sig.good, "bad": sig.bad,
                         "severity": round(sig.severity(v.get("value"), v.get("n", 0)), 3)})
        rounds = list(rt.session.scalars(select(EvolutionRound).where(EvolutionRound.user_id == user_id)
                                         .order_by(EvolutionRound.created_at.desc()).limit(5)))
        decisions = list(rt.session.scalars(select(MotivationDecision).where(MotivationDecision.user_id == user_id, MotivationDecision.subject == "R0")
                                            .order_by(MotivationDecision.created_at.desc()).limit(5)))
        return {"r0": {"tension": st.tension, "wake": rt.policy.evolution.r0_wake, "paused": st.paused, "enabled": rt.policy.evolution.enabled,
                       "telemetry": tele, "counts": (st.telemetry or {}).get("_counts", {}), "ledger": (st.ledger or [])[:12],
                       "updated_at": st.updated_at, "can_start": EvolutionService(rt).can_start(user_id, utcnow()),
                       "coding_agent": rt.policy.evolution.coding_agent},
                "rounds": [{"id": r.id, "phase": r.phase, "trigger": r.trigger, "problem": r.problem, "log": r.log[-14:],
                            "stop_reason": r.stop_reason, "created_at": r.created_at, "ended_at": r.ended_at} for r in rounds],
                "decisions": [{"decision": d.decision, "answers": d.answers, "fallback": d.fallback, "tension": d.tension,
                               "created_at": d.created_at} for d in decisions],
                "backlog": [proposal_out(p) for p in rt.session.scalars(select(ImprovementProposal).where(ImprovementProposal.user_id == user_id)
                                                                         .order_by(ImprovementProposal.value.desc(), ImprovementProposal.created_at))],
                "versions": [version_out(v) for v in rt.session.scalars(select(AgentVersion).where(AgentVersion.user_id == user_id)
                                                                         .order_by(AgentVersion.created_at))]}

    @app.post("/v1/users/{user_id}/evolution/tick")
    def evolution_tick(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        st = r0_tick(rt, user_id)
        return {"tension": st.tension, "ledger": (st.ledger or [])[:3]}

    @app.patch("/v1/users/{user_id}/evolution")
    def evolution_patch(user_id: uuid.UUID, body: sc.EvolutionPatch, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        st = r0_state(rt, user_id)
        st.paused = body.paused
        return {"paused": st.paused}

    @app.post("/v1/users/{user_id}/evolution/round", status_code=201)
    def evolution_round(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Start one bounded round now (the user asked; the minimum interval is waived, the other bounds are not)."""
        u = user_or_404(rt, user_id)
        r0_tick(rt, user_id)
        rnd = EvolutionService(rt).start(u, trigger="user", force=True)
        return {"id": rnd.id, "phase": rnd.phase}

    def version_or_404(rt: Runtime, vid: uuid.UUID):
        from pga.db.models import AgentVersion
        v = rt.session.get(AgentVersion, vid)
        if v is None:
            raise HTTPException(404, "version not found")
        return v

    @app.get("/v1/evolution/versions/{vid}")
    def get_version(vid: uuid.UUID, rt: Runtime = Depends(get_rt)):
        return version_out(version_or_404(rt, vid), full=True)

    @app.post("/v1/evolution/versions/{vid}/{op}")
    def version_action(vid: uuid.UUID, op: str, rt: Runtime = Depends(get_rt)):
        """promote / reject / rollback — every change to the live code goes through the user here."""
        svc, v = EvolutionService(rt), version_or_404(rt, vid)
        try:
            if op == "promote":
                svc.promote(v)
            elif op == "reject":
                svc.reject(v)
            elif op == "rollback":
                svc.rollback(v)
            else:
                raise HTTPException(404, f"unknown operation {op!r}")
        except EvolutionError as exc:
            raise HTTPException(409, str(exc)) from exc
        return version_out(v)

    @app.get("/v1/responsibilities/{rid}/motivation")
    def motivation_history(rid: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga.db.models import MotivationDecision
        resp_or_404(rt, rid)
        return [{"decision": d.decision, "answers": d.answers, "budget": d.budget, "stop_condition": d.stop_condition,
                 "fallback": d.fallback, "tension": d.tension, "created_at": d.created_at}
                for d in rt.session.scalars(select(MotivationDecision).where(MotivationDecision.responsibility_id == rid)
                                            .order_by(MotivationDecision.created_at.desc()).limit(10))]

    @app.put("/v1/users/{user_id}/aim")
    def set_aim(user_id: uuid.UUID, body: sc.AimIn, rt: Runtime = Depends(get_rt)):
        """Set (or, with "", remove) the first long-range aim. Kept for clients that only know one aim."""
        u = user_or_404(rt, user_id)
        aims = AimService(rt.session)
        first, text = aims.primary(u), body.text.strip()
        if not text:
            if first:
                aims.delete(first)
            return {"aim": None, "aim_en": None}
        en = canonical(rt, u, text)[0]
        a = aims.update(first, text, en) if first else aims.create(u, text, en)
        relayer(rt, u, f"aim:{a.id}")
        return {"id": a.id, "aim": a.text, "aim_en": a.text_en}

    @app.get("/v1/users/{user_id}/permissions")
    def get_permissions(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        return {"version": u.permission_policy.version, "rules": u.permission_policy.rules}

    @app.patch("/v1/users/{user_id}/permissions")
    def patch_permissions(user_id: uuid.UUID, body: sc.PermissionsPatch, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        pp = permissions.update_rules(rt.session, u, body.rules, actor=Origin.USER)
        return {"version": pp.version, "rules": pp.rules}

    # ---------------------------------------------------------------- chat

    def msg_out(m: Message) -> sc.MessageOut:
        return sc.MessageOut(id=m.id, role=m.role.value, display_text=m.display_text,
                             display_language=m.display_language, canonical_en=m.canonical_en,
                             raw_language=m.raw_language, translation_status=m.translation_status.value,
                             requested_output_language=m.requested_output_language, created_at=m.created_at)

    @app.post("/v1/chat", response_model=sc.ChatOut)
    def chat(body: sc.ChatIn, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, body.user_id)
        focus = None
        if body.responsibility_id:
            focus = resp_or_404(rt, body.responsibility_id)
            if focus.user_id != u.id:
                raise HTTPException(404, "responsibility not found")
        turn = chat_turn(rt, u, body.text, body.conversation_id, focus=focus)
        return sc.ChatOut(conversation_id=turn.user_message.conversation_id, user_message=msg_out(turn.user_message),
                          reply=msg_out(turn.reply), allocation=turn.decision.as_dict(),
                          run_id=turn.run.id if turn.run else None)

    @app.get("/v1/conversations/{conversation_id}/messages", response_model=list[sc.MessageOut])
    def conversation(conversation_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        rows = rt.session.scalars(select(Message).where(Message.conversation_id == conversation_id)
                                  .order_by(Message.created_at))
        return [msg_out(m) for m in rows]

    # ---------------------------------------------------------------- situation

    @app.post("/v1/users/{user_id}/situation", status_code=201)
    def add_fact(user_id: uuid.UUID, body: sc.FactIn, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        en, raw = canonical(rt, u, body.text)
        f = rt.situation.add(user_id=u.id, type=body.type, canonical_en=en, origin=Origin.USER, raw_text=raw or body.text,
                             raw_language=None, source_uri=body.source_uri, confidence=body.confidence,
                             topic=body.topic, valid_until=body.valid_until)
        return {"id": f.id, "type": f.type.value, "canonical_en": f.canonical_en, "topic": f.topic}

    @app.get("/v1/users/{user_id}/situation")
    def situation(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        return [{"id": f.id, "type": f.type.value, "canonical_en": f.canonical_en, "raw_text": f.raw_text,
                 "topic": f.topic, "origin": f.origin.value, "confidence": f.confidence,
                 "valid_until": f.valid_until} for f in rt.situation.current(user_id)]

    # ---------------------------------------------------------------- responsibilities

    def r_out(r: Responsibility) -> sc.ResponsibilityOut:
        return sc.ResponsibilityOut(
            id=r.id, parent_id=r.parent_id, aim_id=r.aim_id, title_en=r.title_en, title_display=r.raw_title or r.title_en,
            raw_title=r.raw_title, description_en=r.description_en, status=r.status.value, tension=round(r.tension, 4),
            wake_threshold=r.wake_threshold, sleep_threshold=r.sleep_threshold, paused_by_user=r.paused_by_user,
            created_by=r.created_by.value, keywords=list(r.keywords or []), useful_outcomes=r.useful_outcomes,
            candidate_expires_at=r.candidate_expires_at, next_review_at=r.next_review_at, updated_at=r.updated_at)

    @app.post("/v1/users/{user_id}/responsibilities", response_model=sc.ResponsibilityOut, status_code=201)
    def create_responsibility(user_id: uuid.UUID, body: sc.ResponsibilityIn, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        title_en, raw_title = canonical(rt, u, body.title)
        desc_en, _ = canonical(rt, u, body.description)
        keywords = [canonical(rt, u, k)[0] for k in body.keywords]
        r = rt.responsibilities.create(
            user_id=u.id, title_en=title_en, raw_title=raw_title, description_en=desc_en, keywords=keywords,
            priority_bias=body.priority_bias, compute_budget=body.compute_budget, actor=Origin.USER,
            wake_threshold=body.wake_threshold, sleep_threshold=body.sleep_threshold,
            initial_status=ResponsibilityStatus(body.initial_status))
        aims = AimService(rt.session)
        if body.aim_id:
            r.aim_id = aims.get(u.id, body.aim_id).id
        elif (first := aims.primary(u)) is not None:
            r.aim_id = first.id
        rt.session.flush()
        relayer(rt, u, str(r.id))
        return r_out(r)

    @app.get("/v1/users/{user_id}/responsibilities", response_model=list[sc.ResponsibilityOut])
    def list_responsibilities(user_id: uuid.UUID, include_closed: bool = False, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        rows = rt.responsibilities.list(user_id)
        if not include_closed:
            rows = [r for r in rows if r.status not in {ResponsibilityStatus.COMPLETED, ResponsibilityStatus.ARCHIVED}]
        return [r_out(r) for r in rows]

    @app.get("/v1/responsibilities/{rid}", response_model=sc.ResponsibilityOut)
    def get_responsibility(rid: uuid.UUID, rt: Runtime = Depends(get_rt)):
        return r_out(resp_or_404(rt, rid))

    @app.patch("/v1/responsibilities/{rid}", response_model=sc.ResponsibilityOut)
    def patch_responsibility(rid: uuid.UUID, body: sc.ResponsibilityPatch, rt: Runtime = Depends(get_rt)):
        r = resp_or_404(rt, rid)
        u = user_or_404(rt, r.user_id)
        fields: dict[str, Any] = {}
        if body.title is not None:
            fields["title_en"], fields["raw_title"] = canonical(rt, u, body.title)
        if body.description is not None:
            fields["description_en"] = canonical(rt, u, body.description)[0]
        if body.keywords is not None:
            fields["keywords"] = [canonical(rt, u, k)[0] for k in body.keywords]
        if body.aim_id is not None:
            fields["aim_id"] = AimService(rt.session).get(u.id, body.aim_id).id if body.aim_id else None
        for k in ("priority_bias", "wake_threshold", "sleep_threshold", "compute_budget", "next_review_at"):
            v = getattr(body, k)
            if v is not None:
                fields[k] = v
        rt.responsibilities.update(r, actor=Origin.USER, **fields)
        if body.title is not None or body.description is not None:
            relayer(rt, u, str(r.id))
        return r_out(r)

    @app.post("/v1/responsibilities/{rid}/actions/{op}", response_model=sc.ResponsibilityOut)
    def responsibility_action(rid: uuid.UUID, op: str, body: sc.ActionIn | None = None, rt: Runtime = Depends(get_rt)):
        r = resp_or_404(rt, rid)
        rt.tension.decay(r)
        rt.responsibilities.transition(r, op, actor=Origin.USER, reason=(body.reason if body else ""))
        if op in {"pause", "cancel", "complete", "archive"}:
            rt.workflow.cancel_for_responsibility(r.id, actor=Origin.USER, reason=f"responsibility {op}d by the user")
        elif op in {"resume", "unpause"}:
            rt.workflow.signal_user(r.user_id, {"op": op}, responsibility_id=r.id)
        return r_out(r)

    @app.get("/v1/responsibilities/{rid}/why")
    def why(rid: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Why is this responsibility awake (or not)? Tension ledger + last wake reason."""
        r = resp_or_404(rt, rid)
        rt.tension.decay(r)
        return rt.tension.why_awake(r)

    @app.post("/v1/responsibilities/{rid}/reject", response_model=sc.ResponsibilityOut)
    def reject(rid: uuid.UUID, body: sc.RejectIn, rt: Runtime = Depends(get_rt)):
        r = resp_or_404(rt, rid)
        rt.tension.reject_direction(r, cluster_id=body.cluster_id, note=body.note, actor=Origin.USER)
        return r_out(r)

    @app.post("/v1/responsibilities/{rid}/tension", response_model=sc.ResponsibilityOut)
    def adjust_tension(rid: uuid.UUID, body: sc.AdjustIn, rt: Runtime = Depends(get_rt)):
        r = resp_or_404(rt, rid)
        rt.tension.adjust(r, body.delta, reason=body.reason, actor=Origin.USER)
        return r_out(r)

    # ---------------------------------------------------------------- events & tension

    @app.post("/v1/users/{user_id}/events")
    def ingest_event(user_id: uuid.UUID, body: sc.EventIn, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        signals = ({rid: Signals(**s.model_dump()) for rid, s in body.signals.items()} if body.signals else None)
        item = IncomingEvidence(text=body.text, source_type=body.source_type, source_uri=body.source_uri,
                                title=body.title, published_at=body.published_at, trust_score=body.trust_score,
                                event_key=body.event_key, expires_at=body.expires_at, signals=signals,
                                origin=Origin.EXTERNAL)
        with rt.billing(UsageContext(category="monitoring", proactive=True, user_id=u.id)):
            res = rt.tension.ingest(u.id, item)
        return {
            "evidence_id": res.evidence.id, "cluster_id": res.cluster.id, "new_cluster": res.new_cluster,
            "cluster_sources": res.cluster.source_count, "cluster_confidence": round(res.cluster.confidence, 4),
            "effects": [{"responsibility_id": e.responsibility_id, "delta": round(e.delta, 4),
                         "tension_before": round(e.tension_before, 4), "tension_after": round(e.tension_after, 4),
                         "transition": e.transition} for e in res.effects],
        }

    @app.post("/v1/users/{user_id}/tick")
    def tick(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        return rt.tension.tick(user_id)

    # ---------------------------------------------------------------- allocation, budget, quota, runs

    @app.post("/v1/allocations")
    def allocate(body: sc.AllocationIn, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, body.user_id)
        return rt.allocator.allocate(RunRequest(**body.model_dump())).as_dict()

    @app.get("/v1/users/{user_id}/budget")
    def budget(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        return rt.ledger.summary(user_id)

    def worker_status(rt: Runtime, user_id: uuid.UUID, now) -> dict:
        """Is anything processing this user's jobs? (drives the heartbeat vs. flatline)"""
        from pga.workflow import worker as worker_mod

        beat = worker_mod.LAST_BEAT
        counts = dict(rt.session.execute(select(Job.status, func.count()).where(
            Job.user_id == user_id, Job.status.in_([JobStatus.RUNNING, JobStatus.QUEUED, JobStatus.WAITING]))
            .group_by(Job.status)).all())
        last_hb = rt.session.scalar(select(func.max(Job.finished_at)).where(
            Job.user_id == user_id, Job.kind == "user.heartbeat", Job.status == JobStatus.SUCCEEDED))
        every = timedelta(minutes=rt.policy.workflow.heartbeat_minutes)
        in_process = beat is not None and now - beat < timedelta(seconds=30)
        alive = in_process or counts.get(JobStatus.RUNNING, 0) > 0 or (last_hb is not None and now - last_hb < every * 2)
        thinking = rt.session.scalar(select(func.count()).select_from(Run).where(
            Run.user_id == user_id, Run.status == RunStatus.RUNNING)) or 0
        return {"alive": bool(alive), "running_jobs": counts.get(JobStatus.RUNNING, 0),
                "queued_jobs": counts.get(JobStatus.QUEUED, 0) + counts.get(JobStatus.WAITING, 0),
                "running_runs": thinking, "last_beat": (beat or last_hb).isoformat() if (beat or last_hb) else None}

    @app.get("/v1/users/{user_id}/pressure")
    def pressure(user_id: uuid.UUID, hours: float = Query(24, gt=0, le=24 * 30), buckets: int = Query(120, ge=10, le=500),
                 rt: Runtime = Depends(get_rt)):
        """Pressure over time, stock-chart style: the line (and OHLC candles) is the highest tension among
        live responsibilities, replayed from the tension ledger; the volume is compute units spent."""
        user_or_404(rt, user_id)
        now = utcnow()
        # bucket edges sit on fixed multiples of the step, so successive polls agree on every finished candle;
        # the last bucket is the one still forming (it ends in the future and closes at the live value)
        step = timedelta(hours=hours) / buckets
        step_s = step.total_seconds()
        end_edge = datetime.fromtimestamp(math.ceil(now.timestamp() / step_s) * step_s, tz=timezone.utc)
        if end_edge <= now:
            end_edge += step
        start = end_edge - step * buckets
        live = [r for r in rt.responsibilities.list(user_id) if r.status not in TERMINAL_STATUSES]
        ids = [r.id for r in live]
        current: dict[Any, float] = {}
        created: dict[Any, datetime] = {}
        for r in live:
            before = rt.session.scalar(select(TensionChange.tension_after).where(
                TensionChange.responsibility_id == r.id, TensionChange.created_at < start)
                .order_by(TensionChange.created_at.desc()).limit(1))
            if before is not None:
                current[r.id] = before
            elif r.created_at < start:
                current[r.id] = 0.0
        changes = list(rt.session.execute(select(TensionChange.responsibility_id, TensionChange.created_at,
                                                 TensionChange.tension_after)
                                          .where(TensionChange.responsibility_id.in_(ids),
                                                 TensionChange.created_at >= start)
                                          .order_by(TensionChange.created_at))) if ids else []
        # a perpetual task's pressure is part of the system's pressure: it is what keeps that task working
        from pga.db.models import PerpetualTask
        perp = list(rt.session.scalars(select(PerpetualTask).where(PerpetualTask.user_id == user_id, PerpetualTask.status == "running")))
        for t in perp:
            key = f"perpetual:{t.id}"
            for e in reversed(t.ledger or []):
                try:
                    at = datetime.fromisoformat(e["at"])
                except (KeyError, ValueError):
                    continue
                if at < start:
                    current[key] = float(e.get("pressure") or 0.0)
                else:
                    changes.append((key, at, float(e.get("pressure") or 0.0)))
            created[key] = t.created_at
        changes.sort(key=lambda c: c[1])
        usage = list(rt.session.execute(select(UsageRecord.created_at, UsageRecord.units).where(
            UsageRecord.user_id == user_id, UsageRecord.created_at >= start)))
        created.update({r.id: r.created_at for r in live})

        def level() -> float:
            return max(current.values(), default=0.0)

        points, ci = [], 0
        for i in range(1, buckets + 1):
            edge = start + step * i
            for rid, at in created.items():
                if at <= edge:
                    current.setdefault(rid, 0.0)
            o = hi = lo = level()
            while ci < len(changes) and changes[ci][1] <= edge:
                current[changes[ci][0]] = changes[ci][2]
                ci += 1
                v = level()
                hi, lo = max(hi, v), min(lo, v)
            vals = list(current.values())
            units = sum(u for at, u in usage if edge - step < at <= edge)
            c = level()
            points.append({"t0": (edge - step).isoformat(), "t": edge.isoformat(), "p": round(c, 4), "o": round(o, 4), "h": round(hi, 4),
                           "l": round(lo, 4), "c": round(c, 4),
                           "avg": round(sum(vals) / len(vals), 4) if vals else 0.0, "units": round(units, 1)})
        tensions = [r.tension for r in live] + [t.pressure for t in perp]
        recent = sum(u for at, u in usage if at >= now - timedelta(minutes=2))
        last_change = rt.session.scalar(select(func.max(TensionChange.created_at)).where(
            TensionChange.responsibility_id.in_(ids))) if ids else None
        return {"start": start.isoformat(), "end": now.isoformat(), "step_seconds": step_s,
                "points": points,
                "now": {"p": round(max(tensions, default=0.0), 4),
                        "avg": round(sum(tensions) / len(tensions), 4) if tensions else 0.0,
                        "awake": sum(r.status == ResponsibilityStatus.ACTIVE for r in live),
                        "waiting": sum(r.status == ResponsibilityStatus.WAIT_USER for r in live),
                        "wake_threshold": min((r.wake_threshold for r in live), default=0.75),
                        "units_last_2m": round(recent, 1),
                        "last_event_at": last_change.isoformat() if last_change else None,
                        "worker": worker_status(rt, user_id, now),
                        "perpetual": [{"pressure": t.pressure, "phase": t.phase, "cycles": t.cycles} for t in perp]}}

    @app.get("/v1/users/{user_id}/graph")
    def graph(user_id: uuid.UUID, evidence_per_agent: int = Query(10, ge=0, le=40), rt: Runtime = Depends(get_rt)):
        """The network for the 3D view: you (with the core assistant beside you) → your long-range aims, each aim
        → the responsibility agents serving it → beliefs → evidence; sources feeding agents; the other AI agents
        you use; plus recent activity so the client can animate what just happened."""
        u = user_or_404(rt, user_id)
        now = utcnow()
        agents = [r for r in rt.responsibilities.list(user_id) if r.status not in TERMINAL_STATUSES]
        aim_rows = AimService(rt.session).list(u)
        nodes: list[dict] = [{"id": "you", "kind": "user", "label": "你"}, {"id": "core", "kind": "core", "label": "总助理"}]
        links: list[dict] = [{"source": "you", "target": "core", "kind": "talk"}]
        seen: set[str] = {"core", "you"}
        aim_ids = {a.id for a in aim_rows}
        from pga.db.models import PerpetualTask
        perp = {t.aim_id: t for t in rt.session.scalars(select(PerpetualTask).where(PerpetualTask.user_id == user_id))}
        for i, a in enumerate(aim_rows):
            t = perp.get(a.id)
            nodes.append({"id": f"aim:{a.id}", "kind": "aim", "aim_id": str(a.id), "label": a.text, "label_en": a.text_en,
                          "position": i, **({"tension": t.pressure if t.status == "running" else 0.0,
                                             "perpetual": {"pressure": t.pressure, "phase": t.phase, "status": t.status}} if t else {})})
            links.append({"source": "you", "target": f"aim:{a.id}", "kind": "aim"})
        if not aim_rows:
            nodes.append({"id": "aim:new", "kind": "aim", "aim_id": None, "label": "设定长期目标", "placeholder": True, "position": 0})
            links.append({"source": "you", "target": "aim:new", "kind": "aim"})
        seen.update(n["id"] for n in nodes)
        default_sun = nodes[2]["id"]

        def add(node: dict) -> None:
            if node["id"] not in seen:
                seen.add(node["id"])
                nodes.append(node)

        for r in agents:
            rid = str(r.id)
            add({"id": rid, "kind": "agent", "label": r.raw_title or r.title_en, "label_en": r.title_en,
                 "status": r.status.value, "tension": round(r.tension, 4), "wake": r.wake_threshold,
                 "paused": r.paused_by_user, "parent": str(r.parent_id) if r.parent_id else None,
                 "aim": f"aim:{r.aim_id}" if r.aim_id in aim_ids else default_sun})
            parent = str(r.parent_id) if r.parent_id and any(a.id == r.parent_id for a in agents) else \
                (f"aim:{r.aim_id}" if r.aim_id in aim_ids else default_sun)
            links.append({"source": parent, "target": rid, "kind": "candidate" if r.parent_id else "agent"})
            beliefs = list(rt.session.scalars(select(Belief).where(Belief.responsibility_id == r.id,
                                                                   Belief.superseded_by_id.is_(None))
                                              .order_by(Belief.confidence.desc()).limit(8)))
            for b in beliefs:
                bid = f"b:{b.id}"
                add({"id": bid, "kind": "belief", "label": b.statement_en[:160], "type": b.type.value,
                     "confidence": round(b.confidence, 3), "needs_review": b.needs_review, "agent": rid})
                links.append({"source": rid, "target": bid, "kind": "belief"})
                for e, stance in rt.beliefs.evidence_for(b.id)[:4]:
                    eid = f"e:{e.id}"
                    add({"id": eid, "kind": "evidence", "label": e.canonical_summary_en[:160], "url": e.source_uri,
                         "agent": rid})
                    links.append({"source": bid, "target": eid, "kind": "contradicts" if stance == "CONTRADICTS" else "supports"})
            if evidence_per_agent:
                recent = rt.session.execute(select(Evidence, TensionChange.delta).join(
                    TensionChange, TensionChange.evidence_id == Evidence.id).where(TensionChange.responsibility_id == r.id)
                    .order_by(TensionChange.created_at.desc()).limit(evidence_per_agent))
                for e, delta in recent:
                    eid = f"e:{e.id}"
                    if eid in seen:
                        continue
                    add({"id": eid, "kind": "evidence", "label": e.canonical_summary_en[:160], "url": e.source_uri,
                         "delta": round(delta, 3), "agent": rid})
                    links.append({"source": eid, "target": rid, "kind": "signal"})
        for src in rt.sources.list(user_id):
            sid = f"s:{src.id}"
            add({"id": sid, "kind": "source", "label": src.title or src.uri or src.query or src.kind.value,
                 "source_kind": src.kind.value, "enabled": src.enabled})
            target = str(src.responsibility_id) if src.responsibility_id and str(src.responsibility_id) in seen else "core"
            links.append({"source": sid, "target": target, "kind": "feed"})

        for a in rt.hub.list(user_id):
            aid = f"ai:{a.id}"
            summ = a.summary_display or a.summary or {}
            add({"id": aid, "kind": "ai", "label": a.name, "vendor": a.vendor, "usage": a.usage,
                 "conversations": a.conversation_count, "headline": summ.get("headline") if isinstance(summ, dict) else None})
            links.append({"source": aid, "target": "you", "kind": "ai"})
        _conversation_planets(rt, u, add, links, nodes, aim_ids, now)

        from pga.knowledge.datasets import Datasets
        Datasets(rt).ensure(u, now)                              # 用户 and 世界 always exist
        bodies = BodyService(rt)
        for b in bodies.list(user_id):
            kid = f"k:{b.id}"
            home = "you" if b.system in ("user", "world") else f"aim:{b.aim_id}" if b.aim_id in aim_ids else default_sun
            add({"id": kid, "kind": b.kind, "label": b.title, "label_en": b.title_en,
                 "description": b.description[:240] if b.system else b.description,
                 "aim": None if home == "you" else home, "private": b.private, "system": b.system,
                 "compiled_at": b.compiled_at.isoformat() if b.compiled_at else None,
                 "origin": b.origin.value, "body_id": str(b.id)})
            if b.system:                                         # who it describes / what it was compiled from
                links.append({"source": kid, "target": home, "kind": "rel", "rel": "derived_from" if b.system == "aim" else "relates"})
        # folders: a project folder serves a motivation (beside its sun) or stays free (near you)
        from pga.projects import Projects
        for p in Projects(rt.session).list(user_id):
            t = perp.get(p.aim_id) if p.aim_id else None
            add({"id": f"fd:{p.id}", "kind": "folder", "label": p.name, "path": p.path, "project_id": str(p.id),
                 "aim": f"aim:{p.aim_id}" if p.aim_id in aim_ids else None, "full_access": p.full_access,
                 "working": bool(t and t.project_id == p.id and t.status == "running")})
            links.append({"source": f"aim:{p.aim_id}" if p.aim_id in aim_ids else "you", "target": f"fd:{p.id}", "kind": "folder"})
        for br in bodies.bridges(user_id):
            if br.a_ref in seen and br.b_ref in seen:
                links.append({"source": br.a_ref, "target": br.b_ref, "kind": "bridge", "id": str(br.id), "note": br.note, "rel": br.kind})

        # the information pyramid: each item's gist (L1) for labels, and whether its pyramid is built
        layered = [n for n in nodes if n.get("kind") in ("aim", "agent", "database", "skill") and not n.get("placeholder")]
        rows = rt.layers.rows([n["id"] for n in layered])
        for n in layered:
            have = rows.get(n["id"], {})
            if 1 in have:
                n["gist"] = have[1].text
                n["layers"] = {"source_level": next((lv for lv, l in have.items() if l.mode == "source"), None),
                               "ready": len(have) == 3 and all(l.mode != "rule" for l in have.values()),
                               "words": [have[lv].words for lv in sorted(have)]}

        from pga.db.models import MotivationDecision
        for n in nodes:
            if n.get("kind") == "agent":
                d = rt.session.scalar(select(MotivationDecision).where(MotivationDecision.responsibility_id == uuid.UUID(n["id"]))
                                      .order_by(MotivationDecision.created_at.desc()).limit(1))
                if d:
                    n["forward"] = {"decision": d.decision, "reason": (d.answers or {}).get("reason"), "at": d.created_at.isoformat(),
                                    "fallback": d.fallback}

        ids = [r.id for r in agents]
        events = [] if not ids else [
            {"id": str(c.id), "at": c.created_at.isoformat(), "agent": str(c.responsibility_id),
             "evidence": f"e:{c.evidence_id}" if c.evidence_id else None, "kind": c.kind.value, "delta": round(c.delta, 4)}
            for c in rt.session.scalars(select(TensionChange).where(TensionChange.responsibility_id.in_(ids))
                                        .order_by(TensionChange.created_at.desc()).limit(30))]
        runs = [{"id": str(x.id), "kind": x.kind, "agent": str(x.responsibility_id) if x.responsibility_id else None,
                 "status": x.status.value, "at": x.started_at.isoformat()}
                for x in rt.session.scalars(select(Run).where(Run.user_id == user_id, Run.started_at >= now - timedelta(hours=1))
                                            .order_by(Run.started_at.desc()).limit(20))]
        perpetual = sum(r.status in PERPETUAL_STATUSES for r in agents)
        return {"nodes": nodes, "links": links, "events": events, "runs": runs,
                "free_slots": max(0, rt.policy.limits.max_perpetual_responsibilities_per_user - perpetual)}

    @app.get("/v1/quota")
    def quota(rt: Runtime = Depends(get_rt)):
        return [rt.ledger.quota(q).as_dict() for q in rt.policy.quotas]

    @app.post("/v1/quota/{quota_key}/observe")
    def observe_quota(quota_key: str, body: sc.QuotaObserveIn, rt: Runtime = Depends(get_rt)):
        try:
            return rt.ledger.observe_provider(quota_key, remaining=body.remaining, reset_time=body.reset_time).as_dict()
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc

    def run_out(run: Run) -> dict:
        return {c.name: getattr(run, c.name) for c in Run.__table__.columns}

    @app.get("/v1/users/{user_id}/runs")
    def list_runs(user_id: uuid.UUID, limit: int = Query(50, le=500), rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        rows = rt.session.scalars(select(Run).where(Run.user_id == user_id).order_by(Run.started_at.desc()).limit(limit))
        return [run_out(r) for r in rows]

    @app.get("/v1/runs/{run_id}")
    def get_run(run_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        run = rt.session.get(Run, run_id)
        if run is None:
            raise HTTPException(404, "run not found")
        return run_out(run)

    @app.post("/v1/runs/{run_id}/user-response")
    def user_response(run_id: uuid.UUID, body: sc.UserResponseIn, rt: Runtime = Depends(get_rt)):
        try:
            return run_out(rt.runs.record_user_response(run_id, body.response))
        except KeyError as exc:
            raise HTTPException(404, "run not found") from exc

    # ---------------------------------------------------------------- glossary

    @app.post("/v1/users/{user_id}/glossary/corrections", status_code=201)
    def glossary_correction(user_id: uuid.UUID, body: sc.GlossaryCorrectionIn, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        e = rt.gateway.glossary.correct(user_id, body.source_lang, body.target_lang, body.source_term, body.corrected)
        return {"id": e.id, "source_term": e.source_term, "target_term": e.target_term,
                "direction": f"{e.source_lang}->{e.target_lang}"}

    @app.post("/v1/users/{user_id}/glossary/do-not-translate", status_code=201)
    def glossary_dnt(user_id: uuid.UUID, body: sc.TermIn, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        e = rt.gateway.glossary.add_do_not_translate(user_id, body.term)
        return {"id": e.id, "term": e.source_term}

    # ---------------------------------------------------------------- Phase 2: sources

    def source_out(src: Source) -> dict:
        return {"id": src.id, "kind": src.kind.value, "uri": src.uri, "query": src.query, "title": src.title,
                "responsibility_id": src.responsibility_id, "interval_minutes": src.interval_minutes,
                "trust_score": src.trust_score, "enabled": src.enabled, "last_polled_at": src.last_polled_at,
                "last_status": src.last_status, "consecutive_failures": src.consecutive_failures}

    def source_or_404(rt: Runtime, sid: uuid.UUID) -> Source:
        src = rt.session.get(Source, sid)
        if src is None:
            raise HTTPException(404, "source not found")
        return src

    @app.post("/v1/users/{user_id}/sources", status_code=201)
    def add_source(user_id: uuid.UUID, body: sc.SourceIn, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        src = rt.sources.add(user_id=u.id, kind=SourceKind(body.kind), actor=Origin.USER, uri=body.uri,
                             query=body.query, title=body.title, responsibility_id=body.responsibility_id,
                             interval_minutes=body.interval_minutes, trust_score=body.trust_score)
        return source_out(src)

    @app.get("/v1/users/{user_id}/sources")
    def list_sources(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        return [source_out(x) for x in rt.sources.list(user_id)]

    @app.patch("/v1/sources/{source_id}")
    def patch_source(source_id: uuid.UUID, body: sc.SourcePatch, rt: Runtime = Depends(get_rt)):
        src = source_or_404(rt, source_id)
        for k in ("enabled", "interval_minutes", "title"):
            v = getattr(body, k)
            if v is not None:
                setattr(src, k, v)
        if body.enabled:
            src.consecutive_failures = 0
        rt.session.flush()
        return source_out(src)

    @app.post("/v1/sources/{source_id}/poll")
    def poll_source(source_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        src = source_or_404(rt, source_id)
        with rt.billing(UsageContext(category="monitoring", proactive=True, user_id=src.user_id)):
            res = rt.sources.poll(src)
        return {"status": res.status, "new_items": res.new_items, "effects": res.effects}

    # ---------------------------------------------------------------- Phase 2: beliefs

    @app.get("/v1/responsibilities/{rid}/beliefs")
    def beliefs(rid: uuid.UUID, include_history: bool = False, rt: Runtime = Depends(get_rt)):
        from sqlalchemy import select as _select

        from pga.db.models import Belief

        r = resp_or_404(rt, rid)
        q = _select(Belief).where(Belief.responsibility_id == r.id)
        if not include_history:
            q = q.where(Belief.superseded_by_id.is_(None))
        out = []
        for b in rt.session.scalars(q.order_by(Belief.created_at)):
            out.append({"id": b.id, "key": b.key, "type": b.type.value, "status": b.status.value,
                        "statement_en": b.statement_en, "confidence": b.confidence, "needs_review": b.needs_review,
                        "reviewed_at": b.reviewed_at, "superseded_by_id": b.superseded_by_id,
                        "evidence": [{"id": e.id, "stance": st, "summary": e.canonical_summary_en[:300],
                                      "source_uri": e.source_uri, "retrieved_at": e.retrieved_at}
                                     for e, st in rt.beliefs.evidence_for(b.id)]})
        return out

    # ---------------------------------------------------------------- Phase 2: notifications

    def note_out(n: Notification) -> dict:
        return {"id": n.id, "kind": n.kind.value, "status": n.status.value, "reasons": n.reasons,
                "title": n.display_title or n.title_en, "body": n.display_body if n.display_body is not None else n.body_en,
                "title_en": n.title_en, "body_en": n.body_en, "options": n.options,
                "responsibility_id": n.responsibility_id, "artifact_id": n.artifact_id, "run_id": n.run_id,
                "suppressed_reason": n.suppressed_reason, "channels": n.channels, "created_at": n.created_at,
                "delivered_at": n.delivered_at, "deliver_after": n.deliver_after, "answer_text": n.answer_text}

    def note_or_404(rt: Runtime, nid: uuid.UUID) -> Notification:
        n = rt.session.get(Notification, nid)
        if n is None:
            raise HTTPException(404, "notification not found")
        return n

    @app.get("/v1/users/{user_id}/notifications")
    def notifications(user_id: uuid.UUID, include_suppressed: bool = False, limit: int = Query(50, le=500),
                      rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        return [note_out(n) for n in rt.notify.list(user_id, include_suppressed, limit)]

    @app.post("/v1/notifications/{nid}/read")
    def read_note(nid: uuid.UUID, rt: Runtime = Depends(get_rt)):
        return note_out(rt.notify.mark_read(note_or_404(rt, nid)))

    @app.post("/v1/notifications/{nid}/dismiss")
    def dismiss_note(nid: uuid.UUID, rt: Runtime = Depends(get_rt)):
        return note_out(rt.notify.dismiss(note_or_404(rt, nid)))

    @app.post("/v1/notifications/{nid}/answer")
    def answer_note(nid: uuid.UUID, body: sc.AnswerIn, rt: Runtime = Depends(get_rt)):
        n = note_or_404(rt, nid)
        u = user_or_404(rt, n.user_id)
        with rt.billing(user_ctx(u)):
            d = rt.notify.answer(u, n, body.text)
        if n.responsibility_id:
            r = rt.session.get(Responsibility, n.responsibility_id)
            if r is not None and r.status == ResponsibilityStatus.WAIT_USER and not rt.notify.open_questions(r.id):
                rt.responsibilities.transition(r, "resume", actor=Origin.USER, reason="user answered")
            rt.workflow.signal_user(u.id, {"notification_id": str(n.id)}, responsibility_id=n.responsibility_id)
        if n.run_id:
            rt.runs.record_user_response(n.run_id, body.text)
        done = EvolutionService(rt).answer(n.dedupe_key, body.text)      # R0's approvals arrive as answers
        return {**note_out(n), "decision_id": d.id, "evolution": done}

    # ---------------------------------------------------------------- Phase 2: the loop

    def job_out(j: Job) -> dict:
        return {"id": j.id, "kind": j.kind, "status": j.status.value, "responsibility_id": j.responsibility_id,
                "run_at": j.run_at, "attempts": j.attempts, "max_attempts": j.max_attempts, "wait_for": j.wait_for,
                "last_error": j.last_error, "result": j.result, "created_at": j.created_at,
                "finished_at": j.finished_at, "workflow_version": j.workflow_version}

    @app.get("/v1/users/{user_id}/jobs")
    def jobs(user_id: uuid.UUID, limit: int = Query(50, le=500), rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        rows = rt.session.scalars(select(Job).where(Job.user_id == user_id)
                                  .order_by(Job.created_at.desc()).limit(limit))
        return [job_out(j) for j in rows]

    @app.post("/v1/jobs/{job_id}/cancel")
    def cancel_job(job_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        return job_out(rt.workflow.cancel(job_id, actor=Origin.USER, reason="cancelled by the user"))

    @app.post("/v1/jobs/{job_id}/retry")
    def retry_job(job_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        return job_out(rt.workflow.retry(job_id, actor=Origin.USER))

    @app.post("/v1/users/{user_id}/heartbeat")
    def run_heartbeat(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Run the deterministic planning step now (the worker does this on a schedule)."""
        return heartbeat(rt, user_or_404(rt, user_id))

    @app.post("/v1/responsibilities/{rid}/research")
    def queue_research(rid: uuid.UUID, rt: Runtime = Depends(get_rt)):
        r = resp_or_404(rt, rid)
        return job_out(rt.workflow.enqueue("responsibility.research", user_id=r.user_id, responsibility_id=r.id,
                                           dedupe_key=f"research:{r.id}", created_by=Origin.USER, priority=20))

    # ---------------------------------------------------------------- Agent Hub

    from pga.hub import HubError, detect_local

    def agent_out(a: LinkedAgent) -> dict:
        return {"id": a.id, "name": a.name, "vendor": a.vendor, "connector": a.connector, "usage": a.usage,
                "notes": a.notes, "conversation_count": a.conversation_count, "message_count": a.message_count,
                "first_activity_at": a.first_activity_at, "last_activity_at": a.last_activity_at,
                "last_synced_at": a.last_synced_at, "summary": a.summary_display or a.summary or None,
                "summary_en": a.summary or None, "summary_at": a.summary_at, "summary_stale": a.summary_stale}

    def digest_out(d) -> dict | None:
        return None if d is None else {"id": d.id, "content": d.content_display or d.content, "content_en": d.content,
                                       "agent_ids": d.agent_ids, "created_at": d.created_at}

    def hub_agent_or_404(rt: Runtime, aid: uuid.UUID) -> LinkedAgent:
        a = rt.session.get(LinkedAgent, aid)
        if a is None:
            raise HTTPException(404, "linked agent not found")
        return a

    app.add_exception_handler(HubError, _err(422))

    @app.get("/v1/users/{user_id}/hub")
    def hub(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        agents = rt.hub.list(user_id)
        linked = {a.connector for a in agents}
        return {"agents": [agent_out(a) for a in agents], "digest": digest_out(rt.hub.latest_digest(user_id)),
                "local": [c for c in detect_local() if c["connector"] not in linked],
                "provider": rt.provider.name}

    @app.post("/v1/users/{user_id}/hub/agents", status_code=201)
    def hub_add(user_id: uuid.UUID, body: sc.HubAgentIn, rt: Runtime = Depends(get_rt)):
        user_or_404(rt, user_id)
        a = rt.hub.create(user_id, name=body.name, vendor=body.vendor, connector=body.connector, usage=body.usage,
                          notes=body.notes)
        result = rt.hub.sync_local(a) if a.connector in ("claude_code", "hermes") else None
        return {**agent_out(a), "sync": result}

    @app.patch("/v1/hub/agents/{aid}")
    def hub_patch(aid: uuid.UUID, body: sc.HubAgentPatch, rt: Runtime = Depends(get_rt)):
        a = hub_agent_or_404(rt, aid)
        for k in ("name", "usage", "notes"):
            v = getattr(body, k)
            if v is not None:
                setattr(a, k, v)
        rt.session.flush()
        return agent_out(a)

    @app.delete("/v1/hub/agents/{aid}", status_code=204)
    def hub_delete(aid: uuid.UUID, rt: Runtime = Depends(get_rt)):
        rt.session.delete(hub_agent_or_404(rt, aid))

    @app.post("/v1/hub/agents/{aid}/import")
    async def hub_import(aid: uuid.UUID, request: Request, filename: str = Query("upload.json", max_length=300),
                         rt: Runtime = Depends(get_rt)):
        """Upload an export (ChatGPT/Claude/DeepSeek conversations.json or .zip, JSON, Markdown, text) as the raw body."""
        from starlette.concurrency import run_in_threadpool

        a = hub_agent_or_404(rt, aid)
        raw = await request.body()
        if len(raw) > 300 * 1024 * 1024:
            raise HTTPException(413, "file too large (300 MB max)")
        result = await run_in_threadpool(rt.hub.import_bytes, a, filename, raw)
        return {**agent_out(a), "import": result}

    @app.post("/v1/hub/agents/{aid}/sync")
    def hub_sync(aid: uuid.UUID, rt: Runtime = Depends(get_rt)):
        a = hub_agent_or_404(rt, aid)
        return {**agent_out(a), "sync": rt.hub.sync_local(a)}

    @app.post("/v1/hub/agents/{aid}/summarize")
    def hub_summarize(aid: uuid.UUID, rt: Runtime = Depends(get_rt)):
        a = hub_agent_or_404(rt, aid)
        with rt.billing(UsageContext(category="user_reserve", proactive=False, user_id=a.user_id)):
            rt.hub.summarize(a)
        return agent_out(a)

    @app.get("/v1/hub/agents/{aid}/conversations")
    def hub_conversations(aid: uuid.UUID, limit: int = Query(40, le=200), rt: Runtime = Depends(get_rt)):
        a = hub_agent_or_404(rt, aid)
        return [{"id": c.id, "title": c.title, "started_at": c.started_at, "updated_at": c.updated_at,
                 "message_count": c.message_count, "preview": c.excerpt[:280]} for c in rt.hub.conversations(a, limit)]

    @app.post("/v1/users/{user_id}/hub/digest")
    def hub_digest(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        with rt.billing(user_ctx(u)):
            d = rt.hub.digest(u)
        return digest_out(d)

    @app.post("/v1/users/{user_id}/hub/sync")
    def hub_sync_all(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """What the background job does: sync local agents, re-summarize changes, refresh the digest, notify."""
        u = user_or_404(rt, user_id)
        linked = rt.hub.link_local(u)                       # you pressed it: everything on this machine is brought in
        with rt.billing(user_ctx(u)):
            return {**rt.hub.background_sync(u), "linked": linked}

    # ---------------------------------------------------------------- 时间树: every conversation on one time axis (timeline.py)
    @app.get("/v1/users/{user_id}/conversation-history")
    def conversation_history(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga.timeline import Timeline
        return Timeline(rt).history_index(user_or_404(rt, user_id))

    @app.get("/v1/users/{user_id}/timeline")
    def time_tree(user_id: uuid.UUID, days: int = Query(90, ge=1, le=730), rt: Runtime = Depends(get_rt)):
        from pga.timeline import Timeline
        return Timeline(rt).build(user_or_404(rt, user_id), days)

    @app.post("/v1/users/{user_id}/timeline/organize", status_code=202)
    def time_tree_organize(user_id: uuid.UUID, body: dict | None = None, rt: Runtime = Depends(get_rt)):
        """Tidy the loose conversations into lines: same titles join at once; a model reads the rest in the background."""
        from pga.timeline import Timeline, _prefs, _save
        u = user_or_404(rt, user_id)
        out = Timeline(rt).organize_rules(u)
        if (body or {}).get("use_model", True):
            tl = _prefs(u)
            tl["pending"] = True
            _save(u, tl)
            rt.workflow.enqueue("timeline.organize", user_id=u.id, payload={}, dedupe_key=f"timeline:{u.id}", priority=60, created_by=Origin.USER)
        return {**out, "queued": bool((body or {}).get("use_model", True))}

    @app.put("/v1/users/{user_id}/timeline/items")
    def time_tree_move(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Put a conversation on another line (`line`), or back on its own (`line` empty)."""
        from pga.timeline import Timeline
        key = str(body.get("key") or "")[:120]
        if not key:
            raise HTTPException(422, "key is needed")
        Timeline(rt).move(user_or_404(rt, user_id), key, str(body.get("line") or "") or None)
        return {"key": key, "line": body.get("line") or None}

    @app.put("/v1/users/{user_id}/timeline/pin")
    def time_tree_pin(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Pin a line to the top of the list (or unpin it)."""
        from pga.timeline import _prefs, _save
        u = user_or_404(rt, user_id)
        line = str(body.get("line") or "")[:120]
        if not line:
            raise HTTPException(422, "line is needed")
        tl = _prefs(u)
        pins = [x for x in tl.get("pinned") or [] if x != line]
        if body.get("pinned", True):
            pins.insert(0, line)
        tl["pinned"] = pins[:50]
        _save(u, tl)
        return {"pinned": tl["pinned"]}

    @app.put("/v1/users/{user_id}/timeline/lines")
    def time_tree_rename(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga.timeline import Timeline
        if not str(body.get("line") or "") or not str(body.get("title") or "").strip():
            raise HTTPException(422, "line and title are needed")
        Timeline(rt).rename(user_or_404(rt, user_id), str(body["line"])[:120], str(body["title"]))
        return {"ok": True}

    @app.get("/v1/users/{user_id}/timeline/line")
    def time_tree_line(user_id: uuid.UUID, id: str = Query(..., max_length=160), rt: Runtime = Depends(get_rt)):
        """One line, whole: its conversations in order, each with the summary your conversation tree wrote for it."""
        from pga.timeline import Timeline
        return Timeline(rt).line_detail(user_or_404(rt, user_id), id)

    @app.post("/v1/users/{user_id}/timeline/line/summarize")
    def time_tree_line_summarize(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga.timeline import Timeline, TimelineDeferred
        u = user_or_404(rt, user_id)
        try:
            with rt.billing(user_ctx(u)):
                return {"summary": Timeline(rt).summarize_line(u, str(body.get("id") or "")[:160])}
        except TimelineDeferred as exc:
            raise HTTPException(429, str(exc)) from exc

    @app.post("/v1/users/{user_id}/timeline/line/steps")
    def time_tree_line_steps(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """A long discussion as a tree of steps (written by a model, then kept)."""
        from pga.timeline import Timeline, TimelineDeferred
        u = user_or_404(rt, user_id)
        try:
            with rt.billing(user_ctx(u)):
                return {"steps": Timeline(rt).steps_line(u, str(body.get("id") or "")[:160])}
        except TimelineDeferred as exc:
            raise HTTPException(429, str(exc)) from exc

    def resolve_file(user_id, body, rt, *, editor=False):
        from pga.localfiles import resolve_document
        from pga.db.models import AgentRun, AgentConversation
        u = user_or_404(rt, user_id)
        key = str(body.get("key") or "")[:120]
        folders = [access_for(u, key).get("folder") or ""]
        if key.startswith("imp:"):
            from pga.hub.connectors import session_home
            try:
                conversation = rt.session.get(AgentConversation, uuid.UUID(key[4:]))
            except ValueError:
                conversation = None
            linked = rt.session.get(LinkedAgent, conversation.linked_agent_id) if conversation else None
            if linked and linked.user_id == u.id:
                _, folder = session_home(linked.connector, conversation.external_id)
                if folder:
                    folders.append(folder)
        if key:
            runs = list(rt.session.scalars(select(AgentRun).where(
                AgentRun.user_id == u.id, AgentRun.parent_id.is_(None),
                AgentRun.data["conversation"].as_string() == key
            ).order_by(AgentRun.started_at.desc()).limit(30)))
            for run in runs:
                if run.workspace:
                    folders.append(run.workspace)
                folders.extend(rt.session.scalars(select(AgentRun.workspace).where(
                    AgentRun.parent_id == run.id, AgentRun.workspace.is_not(None))))
        try:
            return resolve_document(str(body.get("path") or "")[:4096], folders, editor=editor)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/v1/users/{user_id}/files/view")
    def file_view(user_id: uuid.UUID, body: dict, request: Request, rt: Runtime = Depends(get_rt)):
        from pga.editor import local_request
        from pga.filepreview import describe
        local_request(request)
        path = resolve_file(user_id, body, rt, editor=True)
        from pga.localfiles import jump
        out = describe(path, request.url.netloc)
        if path.suffix.lower() == '.xlsx':
            out.update(sheet_editable=True, editable=True)
        if path.suffix.lower() in ('.svg', '.csv', '.tsv') and out.get('kind') in ('image', 'sheet'):   # a drawing or a table: also its source, to read and edit
            out = {**describe_text(path), **out}
        return {**out, **jump(str(body.get("path") or ""))}

    def describe_text(path):
        from pga.localfiles import TEXT
        st = path.stat()
        if st.st_size > 5 * 1024 * 1024:
            return {}
        try:
            with path.open(encoding="utf-8-sig", newline="") as f:
                text = f.read()
            if "\x00" in text:
                return {}
        except (UnicodeError, OSError):
            return {}
        return {"text": text, "ext": path.suffix.lower(), "size": st.st_size, "mtime": str(st.st_mtime_ns), "editable": path.suffix.lower() in TEXT,
                "eol": "CRLF" if "\r\n" in text[:20000] else "LF"}

    @app.post("/v1/users/{user_id}/files/stat")
    def file_stat(user_id: uuid.UUID, body: dict, request: Request, rt: Runtime = Depends(get_rt)):
        """Has the file changed since the viewer read it (the viewer reloads what you have not edited)."""
        from pga.editor import local_request
        local_request(request)
        path = resolve_file(user_id, body, rt, editor=True)
        st = path.stat()
        return {"mtime": str(st.st_mtime_ns), "size": st.st_size}

    @app.post("/v1/users/{user_id}/files/save")
    def file_save(user_id: uuid.UUID, body: dict, request: Request, rt: Runtime = Depends(get_rt)):
        """Save a text file edited in the viewer (⌘S). Refused when it changed on disk since it was opened, unless `force`."""
        from pga.editor import local_request
        from pga.localfiles import save_text
        local_request(request)
        origin = request.headers.get("origin")
        if origin and urllib.parse.urlsplit(origin).netloc != request.url.netloc:
            raise HTTPException(403, "不允许跨站保存文件")
        if not isinstance(body.get("text"), str):
            raise HTTPException(422, "text is needed")
        path = resolve_file(user_id, body, rt, editor=True)
        try:
            mtime = save_text(path, body["text"], body.get("mtime"), bool(body.get("force")))
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            if str(exc) == "changed":
                raise HTTPException(409, "文件在别处被修改过了") from exc
            raise HTTPException(422, str(exc)) from exc
        return {"saved": True, "mtime": mtime, "size": path.stat().st_size}

    @app.post("/v1/users/{user_id}/files/sheet")
    def file_sheet(user_id: uuid.UUID, body: dict, request: Request, rt: Runtime = Depends(get_rt)):
        from pga.editor import local_request
        from pga.sheetedit import snapshot
        import zipfile
        from xml.etree.ElementTree import ParseError
        local_request(request)
        path = resolve_file(user_id, body, rt, editor=True)
        try:
            return snapshot(path)
        except (ValueError, KeyError, TypeError, OSError, zipfile.BadZipFile, ParseError) as exc:
            raise HTTPException(422, str(exc) if isinstance(exc, ValueError) else "无法读取此表格") from exc

    @app.post("/v1/users/{user_id}/files/sheet/save")
    def file_sheet_save(user_id: uuid.UUID, body: dict, request: Request, rt: Runtime = Depends(get_rt)):
        from pga.editor import local_request
        from pga.sheetedit import save_cells
        import zipfile
        from xml.etree.ElementTree import ParseError
        local_request(request)
        path = resolve_file(user_id, body, rt, editor=True)
        try:
            return save_cells(path, body.get("version"), body.get("changes"))
        except PermissionError as exc:
            raise HTTPException(403, "文件不可写，请检查系统权限") from exc
        except (ValueError, KeyError, TypeError, OSError, zipfile.BadZipFile, ParseError) as exc:
            if str(exc) == "changed":
                raise HTTPException(409, "文件在别处被修改过了，请重新载入后再编辑") from exc
            raise HTTPException(422, str(exc) if isinstance(exc, ValueError) else "无法保存此表格") from exc

    def reading_body(cls, body):
        from pydantic import ValidationError
        try:
            return cls.model_validate(body)
        except ValidationError as exc:
            raise HTTPException(422, "阅读请求无效，请检查字段与长度") from exc

    def reading_row(rt, user, key, *, lock=False):
        from pga import reading
        row = reading.get(rt, user, key, lock=lock)
        if row is None:
            raise HTTPException(404, "没有找到这份资料会话")
        return row

    @app.post("/v1/users/{user_id}/reading/open")
    def reading_open(user_id: uuid.UUID, body: dict, request: Request, rt: Runtime = Depends(get_rt)):
        from pga.editor import local_request
        from pga import reading
        local_request(request)
        u = user_or_404(rt, user_id)
        doc = reading_body(reading.OpenReading, body)
        if not doc.web:
            doc.source = str(resolve_file(user_id, {"path": doc.source, "key": doc.parent}, rt, editor=True))
        try:
            return reading.open_reading(rt, u, doc)
        except ValueError as exc:
            raise HTTPException(422, "请输入有效的网页地址") from exc

    @app.patch("/v1/users/{user_id}/reading/{key}/state")
    def reading_state(user_id: uuid.UUID, key: str, body: dict, request: Request, rt: Runtime = Depends(get_rt)):
        from pga.editor import local_request
        from pga import reading
        local_request(request)
        u = user_or_404(rt, user_id)
        state = reading_body(reading.ReadingState, body)
        row = reading_row(rt, u, key, lock=True)
        previous_title = (row.data or {}).get("title")
        result = reading.update_state(row, state)
        if state.title and result["title"] == state.title:
            rt.session.refresh(u, with_for_update=True)
            if ((u.preferences or {}).get("chat_titles") or {}).get(key) == previous_title:
                from pga.chats import set_title
                set_title(u, key, state.title)
        return result

    @app.get("/v1/users/{user_id}/reading/{key}/content")
    def reading_content(user_id: uuid.UUID, key: str, request: Request, rt: Runtime = Depends(get_rt)):
        from pga.editor import local_request
        from pga import webread
        import httpx
        local_request(request)
        row = reading_row(rt, user_or_404(rt, user_id), key)
        data = row.data or {}
        if not data["web"]:
            from pga.filepreview import describe
            path = resolve_file(user_id, {"path": data["source"], "key": data["parent"]}, rt, editor=True)
            return describe(path, request.url.netloc)
        try:
            return webread.read(data["source"])
        except webread.ReadError as exc:
            raise HTTPException(422, str(exc)) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, "网页载入失败，可以重试或在原站打开") from exc

    @app.get("/v1/users/{user_id}/reading/{key}/file-actions")
    def reading_file_actions(user_id: uuid.UUID, key: str, request: Request, rt: Runtime = Depends(get_rt)):
        """A local document's original download ticket and local path for the Finder action."""
        import httpx
        from pga.editor import local_request
        from pga import webread
        from pga.filepreview import describe
        local_request(request)
        user = user_or_404(rt, user_id)
        row = reading_row(rt, user, key)
        data = row.data or {}
        if not data.get("web"):
            path = resolve_file(user_id, {"path": data.get("source"), "key": data.get("parent")}, rt, editor=True)
            return describe(path, request.url.netloc)
        try:
            return webread.document_for_actions(str(data.get("source") or ""))
        except webread.ReadError as exc:
            raise HTTPException(422, str(exc)) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"下载文件失败（{type(exc).__name__}）；请在原站打开") from exc

    @app.post("/v1/users/{user_id}/reading/{key}/ask")
    def reading_ask(user_id: uuid.UUID, key: str, body: dict, request: Request, rt: Runtime = Depends(get_rt)):
        from pga.editor import local_request
        from pga.reader_ai import ReaderModelError
        from pga import reading
        local_request(request)
        u = user_or_404(rt, user_id)
        question = reading_body(reading.ReadingAsk, body)
        row = reading_row(rt, u, key, lock=True)
        try:
            with rt.billing(user_ctx(u)):
                return reading.answer(rt, u, row, question)
        except ReaderModelError as exc:
            raise HTTPException(502, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, "暂时无法回答，请检查问题或模型预算后重试") from exc

    @app.post("/v1/users/{user_id}/web/ask")
    def web_ask(user_id: uuid.UUID, body: dict, request: Request, rt: Runtime = Depends(get_rt)):
        """A stateless, tool-free question about the article currently in the reader."""
        from pydantic import ValidationError
        from pga.editor import local_request
        from pga.reader_ai import ReaderQuestion, ReaderModelError, ask
        local_request(request)
        u = user_or_404(rt, user_id)
        try:
            question = ReaderQuestion.model_validate(body)
        except ValidationError as exc:
            raise HTTPException(422, "Invalid reader question: check field types and length limits") from exc
        try:
            with rt.billing(user_ctx(u)):
                return {"answer": ask(rt, u, question)}
        except ReaderModelError as exc:
            raise HTTPException(502, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/v1/users/{user_id}/web/translate")
    def web_translate(user_id: uuid.UUID, body: dict, request: Request, rt: Runtime = Depends(get_rt)):
        from pydantic import ValidationError
        from pga.editor import local_request
        from pga.reader_translation import ReaderTranslation, ReaderTranslationError, translate
        local_request(request)
        u = user_or_404(rt, user_id)
        try:
            batch = ReaderTranslation.model_validate(body)
        except ValidationError as exc:
            raise HTTPException(422, "请检查内置翻译服务、语言和段落，每批最多 6 段、6000 字符") from exc
        # Older readers stored an Easydict preference. It did not opt the user into a paid cloud API.
        if "engine" not in body and "service" in body and batch.service not in ("Local", "GoogleWeb"):
            batch = batch.model_copy(update={"service": "Local"})
        try:
            return {"blocks": translate(rt, u, batch)}
        except ReaderTranslationError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.post("/v1/users/{user_id}/web/read")
    def web_read(user_id: uuid.UUID, body: dict, request: Request, rt: Runtime = Depends(get_rt)):
        """A link opened in PGA's reader: the article taken out of the page, or the PDF / picture behind it (pga.webread)."""
        import httpx
        from pga.editor import local_request
        from pga import webread
        local_request(request)
        user_or_404(rt, user_id)
        try:
            return webread.read(str(body.get("url") or "")[:4096])
        except webread.ReadError as exc:
            raise HTTPException(422, str(exc)) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"打不开这个网页（{type(exc).__name__}）；可以在浏览器里试试") from exc

    @app.post("/v1/users/{user_id}/files/open")
    def file_open(user_id: uuid.UUID, body: dict, request: Request, rt: Runtime = Depends(get_rt)):
        from pga.localfiles import resolve_document, open_document
        from pga.db.models import AgentRun, AgentConversation
        # Opening an application is only available to the local desktop/browser, via JSON POST.
        if request.client and request.client.host not in ("127.0.0.1", "::1", "testclient"):
            raise HTTPException(403, "只能从本机打开文件")
        origin = request.headers.get("origin")
        if origin and urllib.parse.urlsplit(origin).netloc != request.url.netloc:
            raise HTTPException(403, "不允许跨站打开文件")
        path = resolve_file(user_id, body, rt, editor=bool(body.get("reveal")))
        try:
            open_document(path, reveal=bool(body.get("reveal")))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            log.warning("Could not open document: %s", type(exc).__name__)
            raise HTTPException(500, "系统无法打开这个文件，请检查对应应用是否已安装") from exc
        return {"opened": True, "name": path.name}

    @app.get("/v1/users/{user_id}/dirs/recent")
    def dirs_recent(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Folders you are likely to want: your projects, and the folders you set for conversations (newest first)."""
        from pga.db.models import Project
        u = user_or_404(rt, user_id)
        out: list[dict] = []
        for k, v in reversed(list((((u.preferences or {}).get("agent_access") or {}).get("keys") or {}).items())):
            f = (v or {}).get("folder")
            if f and os.path.isdir(f) and f not in [x["path"] for x in out]:
                out.append({"path": f, "name": os.path.basename(f.rstrip("/")) or f, "from": "chat"})
        for p in rt.session.scalars(select(Project).where(Project.user_id == u.id).order_by(Project.last_used_at.desc().nulls_last())):
            if os.path.isdir(p.path) and p.path not in [x["path"] for x in out]:
                out.append({"path": p.path, "name": p.name, "from": "project"})
        return out[:12]

    @app.get("/v1/users/{user_id}/dirs")
    def dirs(user_id: uuid.UUID, path: str = Query("", max_length=1000), rt: Runtime = Depends(get_rt)):
        """Folders on this machine, for picking the one an agent works in: only folders (no files), only under your
        home folder, hidden ones left out."""
        user_or_404(rt, user_id)
        home = os.path.realpath(os.path.expanduser("~"))
        p = os.path.realpath(os.path.expanduser(path or "~"))
        if not (p == home or p.startswith(home + os.sep)) or not os.path.isdir(p):
            p = home
        try:
            kids = sorted((e.name for e in os.scandir(p) if e.is_dir(follow_symlinks=False) and not e.name.startswith(".")), key=str.lower)
        except OSError:
            kids = []
        return {"path": p, "home": home, "parent": os.path.dirname(p) if p != home else None, "dirs": kids[:400],
                "git": os.path.isdir(os.path.join(p, ".git")), "claude_md": os.path.isfile(os.path.join(p, "CLAUDE.md"))}

    @app.post("/v1/users/{user_id}/timeline/line/extract", status_code=201)
    def time_tree_line_extract(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Pull a line out into a tree of its own (a new motivation, not started: nothing runs until you press Start)."""
        from pga.timeline import Timeline
        u = user_or_404(rt, user_id)
        line = str(body.get("id") or "")[:160]
        tl = Timeline(rt)
        d = tl.line_detail(u, line)
        if not d["items"]:
            raise HTTPException(404, "this line has no conversations")
        if line.startswith("aim:"):
            raise HTTPException(409, "this line is already a tree")
        title = str(body.get("title") or d["title"] or "").strip()[:200]
        aims = AimService(rt.session)
        aims.list(u)
        a = aims.create(u, title, canonical(rt, u, title)[0])
        relayer(rt, u, f"aim:{a.id}")
        return {**tl.extract(u, line, a), "title": a.text}

    @app.get("/v1/users/{user_id}/imported/{cid}")
    def imported_one(user_id: uuid.UUID, cid: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """One conversation imported from another app: its title, where it ran, the excerpt PGA keeps, and the whole of it
        read again from the app's own store (when it is on this machine)."""
        from pga.db.models import AgentConversation, LinkedAgent
        c = rt.session.get(AgentConversation, cid)
        a = rt.session.get(LinkedAgent, c.linked_agent_id) if c else None
        if c is None or a is None or a.user_id != user_id:
            raise HTTPException(404, "conversation not found")
        from pga.hub.connectors import full_turns
        return {"id": str(c.id), "title": c.title, "agent": a.name, "agent_type": a.connector, "vendor": a.vendor, "project": c.project,
                "model": c.model, "messages": c.message_count, "excerpt": c.excerpt, "turns": full_turns(a.connector, c.external_id),
                **({"session": c.external_id, "source": SOURCE[a.connector]} if a.connector in SOURCE else {}),
                "started_at": c.started_at.isoformat() if c.started_at else None, "updated_at": c.updated_at.isoformat() if c.updated_at else None}

    # ---------------------------------------------------------------- how an answer got there, read again on demand
    @app.get("/v1/users/{user_id}/transcripts/{session}/step")
    def transcript_step(user_id: uuid.UUID, session: str = Path_(..., pattern=r"^[\w-]{1,80}$"),
                        ref: str = Query(..., pattern=r"^\d{1,9}(\.\d{1,4}){0,2}$"), out: str | None = Query(None, pattern=r"^\d{1,9}(\.\d{1,4}){0,2}$"),
                        kind: str = Query("claude", pattern=r"^(claude|codex|hermes)$"), rt: Runtime = Depends(get_rt)):
        """One step of a session in full (Claude Code, Codex, Hermes): the tool's input as code — a diff, a file, a
        command, a script — and what came back (secrets redacted), its pictures."""
        from pga.hub import steps
        user_or_404(rt, user_id)
        f = steps.transcript(session, kind)
        d = steps.detail(f, ref, out, kind, session) if f else None
        if d is None:
            raise HTTPException(404, "step not found")
        return d

    @app.get("/v1/users/{user_id}/transcripts/{session}/image")
    def transcript_image(user_id: uuid.UUID, session: str = Path_(..., pattern=r"^[\w-]{8,80}$"),
                         ref: str = Query(..., pattern=r"^\d{1,9}(\.\d{1,4}){1,2}$"), kind: str = Query("claude", pattern=r"^(claude|codex)$"),
                         rt: Runtime = Depends(get_rt)):
        """A screenshot (or a picture you sent) in a Claude Code or Codex session."""
        from pga.hub import steps
        user_or_404(rt, user_id)
        f = steps.transcript(session, kind)
        img = steps.image(f, ref, kind) if f else None
        if img is None:
            raise HTTPException(404, "image not found")
        return Response(content=img[0], media_type=img[1], headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/v1/users/{user_id}/hub/timeline")
    def hub_timeline(user_id: uuid.UUID, limit: int = Query(300, le=1000), agent: str | None = None, pga: bool = True,
                     rt: Runtime = Depends(get_rt)):
        """Past conversations from every agent (and PGA's own chats), newest first, each labelled with its agent and model."""
        from pga.agents import history
        user_or_404(rt, user_id)
        rows = rt.hub.timeline(user_id, limit=limit, agent=agent if agent and agent != "pga" else None) if agent != "pga" else []
        if pga and (not agent or agent == "pga"):
            rows += history.everything(rt.session, user_id, limit)
        rows.sort(key=lambda r: r["at"] or "", reverse=True)
        sources: dict[str, dict] = {}
        for a in rt.hub.list(user_id):
            sources[str(a.id)] = {"id": str(a.id), "name": a.name, "vendor": a.vendor, "connector": a.connector,
                                  "count": a.conversation_count, "synced": a.last_synced_at.isoformat() if a.last_synced_at else None}
        return {"items": rows[:limit], "sources": list(sources.values()), "sync_hours": rt.policy.workflow.hub_sync_hours}

    @app.post("/v1/users/{user_id}/notify/test")
    def notify_test(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Send a test message through every channel the user has switched on (bypasses daily limits)."""
        u = user_or_404(rt, user_id)
        n = Notification(user_id=u.id, kind=CommKind.NOTIFICATION, reasons=[], title_en="Test notification from PGA",
                         body_en="If you can see this, this notification method works.", options=[], channels=[],
                         status=NotificationStatus.PENDING, created_at=utcnow())
        rt.session.add(n)
        rt.session.flush()
        rt.notify.deliver(u, n)
        return {"channels": n.channels, "title": n.display_title, "body": n.display_body}

    # ---------------------------------------------------------------- knowledge vault (Obsidian format)

    def vault_dirs(u: User) -> tuple[str, str | None]:
        st, prefs = get_settings(), u.preferences or {}
        return (prefs.get("vault_dir") or st.vault_dir), (prefs.get("obsidian_vault") or st.obsidian_vault or None)

    @app.get("/v1/users/{user_id}/vault")
    def vault(user_id: uuid.UUID, external: bool = True, rt: Runtime = Depends(get_rt)):
        """Everything PGA knows as Obsidian notes (frontmatter, [[wikilinks]], #tags), plus — read-only — the
        user's own Obsidian vault when one is configured."""
        u = user_or_404(rt, user_id)
        out_dir, own = vault_dirs(u)
        v = build_vault(rt.session, u.id, obsidian_dir=own if external else None)
        return {**v.as_json(), "export_dir": str(Path(out_dir).expanduser()), "obsidian_vault": own}

    @app.post("/v1/users/{user_id}/vault/export")
    def vault_export(user_id: uuid.UUID, body: sc.VaultExportIn | None = None, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        target = (body.path if body and body.path else None) or vault_dirs(u)[0]
        return export_vault(build_vault(rt.session, u.id), target)

    @app.get("/v1/users/{user_id}/vault.zip")
    def vault_download(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        return Response(vault_zip(build_vault(rt.session, u.id)), media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="pga-vault.zip"'})

    # ---------------------------------------------------------------- model providers (Hermes-style models.yaml + .env)

    def _models_view(*, quick: bool = False) -> dict:
        data = catalog.load()
        for pid, p in data["providers"].items():
            p.update(catalog.key_hint(p.get("key_env")))
            if isinstance(p.get("models"), dict):
                p["models"] = list(p["models"].keys())
            if p.get("type") in catalog.HARNESS_TYPES:
                p["pipeline"] = catalog.probe_harness(pid, p, quick=quick)
        return {**data, "configured": catalog.CONFIG.exists(), "file": str(catalog.CONFIG),
                "presets": catalog.PRESETS, "types": list(catalog.TYPES),
                "harness_types": list(catalog.HARNESS_TYPES)}

    def _models_call(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except catalog.ModelConfigError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/models")
    def models_get(quick: bool = False):
        """The active provider, tier models and provider list. Keys are never returned, only whether one is set."""
        return _models_view(quick=quick)

    @app.put("/v1/models")
    def models_put(body: dict):
        """Save models.yaml; `keys` ({KEY_ENV: value}) go to .env. An empty value removes a key; a missing one keeps it."""
        for env, value in (body.pop("keys", None) or {}).items():
            if value is not None:
                _models_call(catalog.set_key, env, value)
        _models_call(catalog.save, {"model": body.get("model") or {}, "providers": body.get("providers") or {}})
        return _models_view()

    def _provider_from(body: dict) -> tuple[str, dict]:
        pid = str(body.get("id") or "")
        p = dict(body.get("provider") or catalog.load()["providers"].get(pid) or {})
        if not p:
            raise HTTPException(404, "unknown provider")
        if body.get("key"):                                  # a key typed but not yet saved
            env = "PGA_UNSAVED_TEST_KEY"
            os.environ[env] = body["key"]
            p["key_env"] = env
        return pid or "test", p

    @app.post("/v1/models/test")
    def models_test(body: dict):
        pid, p = _provider_from(body)
        try:
            return catalog.test(pid, p, str(body.get("model") or (p.get("tiers") or {}).get(1) or (p.get("tiers") or {}).get("1") or ""))
        finally:
            os.environ.pop("PGA_UNSAVED_TEST_KEY", None)

    @app.post("/v1/models/discover")
    def models_discover(body: dict):
        pid, p = _provider_from(body)
        try:
            return {"models": catalog.discover(p)}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"could not list models: {str(exc)[:200]}") from exc
        finally:
            os.environ.pop("PGA_UNSAVED_TEST_KEY", None)

    @app.post("/v1/models/pipeline/probe")
    def models_pipeline_probe(body: dict):
        """Probe CLI/harness binary, auth readiness, and agent pool sync status."""
        pid, p = _provider_from(body)
        try:
            return catalog.probe_harness(pid, p)
        finally:
            os.environ.pop("PGA_UNSAVED_TEST_KEY", None)

    def _refresh_harness_link(lg: catalog.HarnessLogin) -> None:
        if lg.status != "done" or getattr(lg, "_after", False):
            return
        lg._after = True
        try:
            from pga.agents import links, options as agent_options
            harness = lg.provider.get("harness") if isinstance(lg.provider.get("harness"), dict) else {}
            meta = catalog.HARNESS_TYPES.get(lg.ptype) or {}
            agent_id = str(harness.get("agent_id") or meta.get("default_agent") or "").strip().lower()
            if agent_id:
                agent_options._CACHE.pop(agent_id, None)
            if links.KEEPER and agent_id:
                links.KEEPER[0].check(agent_id)
        except Exception:  # noqa: BLE001 - best-effort immediate link refresh
            pass

    @app.post("/v1/models/pipeline/login", status_code=201)
    def models_pipeline_login(body: dict):
        """Start official CLI browser OAuth login (Gemini CLI / Claude Code CLI) and return the verification URL."""
        pid, p = _provider_from(body)
        open_browser = body.get("open_browser", True) is not False
        force = bool(body.get("force", False))
        try:
            lg = _models_call(catalog.start_harness_login, pid, p, open_browser=open_browser, force=force)
            _refresh_harness_link(lg)
            return lg.view(include_probe=(lg.status == "done"))
        finally:
            os.environ.pop("PGA_UNSAVED_TEST_KEY", None)

    @app.get("/v1/models/pipeline/login/{lid}")
    def models_pipeline_login_status(lid: str):
        lg = catalog.get_harness_login(lid)
        if lg is None:
            raise HTTPException(404, "no such browser login session")
        _refresh_harness_link(lg)
        return lg.view(include_probe=(lg.status == "done"))

    @app.post("/v1/models/pipeline/login/{lid}/code")
    def models_pipeline_login_code(lid: str, body: dict):
        """Submit the OAuth authorization code / redirect URL for CLIs that require terminal code paste (`agy acp --login`)."""
        lg = _models_call(catalog.submit_harness_login_code, lid, str((body or {}).get("code") or ""))
        if lg is None:
            raise HTTPException(404, "no such browser login session")
        _refresh_harness_link(lg)
        return lg.view(include_probe=(lg.status == "done"))

    @app.delete("/v1/models/pipeline/login/{lid}")
    def models_pipeline_login_cancel(lid: str):
        lg = catalog.cancel_harness_login(lid)
        if lg is None:
            raise HTTPException(404, "no such browser login session")
        return lg.view()

    @app.post("/v1/models/pipeline/install", status_code=201)
    def models_pipeline_install(body: dict):
        """Run the allowlisted official CLI installer for a Harness provider in the background."""
        pid, p = _provider_from(body)
        try:
            inst = _models_call(catalog.start_harness_install, pid, p)
            return inst.view(include_probe=(inst.status == "done"))
        finally:
            os.environ.pop("PGA_UNSAVED_TEST_KEY", None)

    @app.get("/v1/models/pipeline/install/{iid}")
    def models_pipeline_install_status(iid: str):
        inst = catalog.get_harness_install(iid)
        if inst is None:
            raise HTTPException(404, "no such install job")
        return inst.view(include_probe=(inst.status == "done"))

    @app.post("/v1/models/pipeline/sync")
    def models_pipeline_sync(body: dict):
        """Standardized onboarding pipeline: save models.yaml + .env keys and sync the CLI harness into agents.yaml."""
        pid = str(body.get("id") or "").strip()
        if not pid:
            raise HTTPException(422, "id is required")
        for env, value in (body.get("keys") or {}).items():
            if value is not None:
                _models_call(catalog.set_key, env, value)
        if body.get("providers"):
            _models_call(catalog.save, {"model": body.get("model") or {}, "providers": body.get("providers") or {}})
        saved = catalog.load()
        p = saved["providers"].get(pid)
        if not p:
            raise HTTPException(404, f"unknown provider {pid!r}")
        sync = _models_call(catalog.sync_harness_to_pool, pid, p)
        try:
            from pga.agents import links
            if links.KEEPER and sync.get("agent_id"):
                links.KEEPER[0].check(sync["agent_id"])
        except Exception:  # noqa: BLE001 - best-effort immediate link refresh
            pass
        return {**_models_view(), "sync": sync}

    @app.get("/v1/models/hermes")
    def models_hermes():
        return {"found": (h := catalog.hermes()) is not None, **(h or {})}

    @app.post("/v1/models/hermes/import")
    def models_hermes_import(copy_keys: bool = False):
        _models_call(catalog.import_hermes, copy_keys=copy_keys)
        return _models_view()

    # ---------------------------------------------------------------- owner, snapshots

    @app.post("/v1/users/{user_id}/owner")
    def claim_owner(user_id: uuid.UUID, force: bool = False, rt: Runtime = Depends(get_rt)):
        """Make this account the installation's owner (R0 lives here). Without force, only if there is none yet."""
        from pga.owner import claim, owner_id
        u = user_or_404(rt, user_id)
        claimed = claim(rt.session, u, force=force)
        return {"owner": str(owner_id(rt.session) or ""), "claimed": claimed}

    @app.get("/v1/system")
    def system_status(rt: Runtime = Depends(get_rt)):
        from pga import snapshot
        from pga.workflow import worker as wk
        snaps = list(rt.session.scalars(select(snapshot.Snapshot).order_by(snapshot.Snapshot.at.desc()).limit(12)))
        return {**_system_brief(), "worker_alive": wk.LAST_BEAT is not None, "last_beat": wk.LAST_BEAT,
                "snapshot_dir": str(snapshot.SNAP_DIR),
                "snapshots": [{"id": str(x.id), "kind": x.kind, "at": x.at, "worker": x.worker_id,
                               "running": len((x.data or {}).get("jobs", {}).get("running", [])),
                               "due": (x.data or {}).get("jobs", {}).get("due_now")} for x in snaps]}

    # ---------------------------------------------------------------- the agent pool (agents.yaml)

    def _pool_view(rt: Runtime, rank: bool = True) -> dict:
        from pga.agents import pool as ap
        from pga.agents.routing import AgentRouter
        import time as _t
        marks, t0 = [], _t.monotonic()
        mark = lambda what: marks.append((what, round(_t.monotonic() - t0, 2)))  # noqa: E731
        p = ap.AgentPool(rt)
        router = AgentRouter(rt, p)
        status = p.status()
        mark("status")
        from pga.agents import links
        lv = links.view() if links.active() else {}
        mark("links")
        for n in status:
            status[n]["quota"] = router.quota(n).as_dict()
            mark(f"quota:{n}")
            status[n]["link"] = lv.get(n)
        ranking = {c: router.rank(c) for c in (p.cfg["routing"].get("categories") or {})} if rank else {}
        mark("rank")
        if marks[-1][1] > 3:                                 # slow: say where the time went
            logging.getLogger("pga.api").warning("agents view took %.1fs: %s", marks[-1][1], marks)
        return {"links_active": links.active(), "agents": p.cfg["agents"], "workflows": p.cfg["workflows"], "routing": p.cfg["routing"], "run": p.cfg["run"],
                "status": status, "configured": ap.CONFIG.exists(), "file": str(ap.CONFIG), "spent_today": round(p.spent_today(), 4),
                "adapters": sorted(ap.ADAPTERS), "patterns": list(ap.PATTERNS), "modes": list(ap.MODES),
                "ranking": ranking}

    @app.get("/v1/agents")
    def agents_get(rt: Runtime = Depends(get_rt)):
        """Every agent the pool knows (installed or not), the workflows, and today's spend."""
        return _pool_view(rt)

    @app.put("/v1/agents")
    def agents_put(body: dict, rt: Runtime = Depends(get_rt)):
        from pga.agents import pool as ap
        try:
            ap.save(body)
        except ap.PoolError as exc:
            raise HTTPException(422, str(exc)) from exc
        return _pool_view(rt)

    @app.get("/v1/agents/fast")
    def agents_fast_get(rt: Runtime = Depends(get_rt)):
        """Configured fast-tier (快速档位) targets and available agents for free control."""
        from pga.agents import pool as ap
        p = ap.AgentPool(rt)
        cfg = p.cfg
        status = p.status()
        return {
            "targets": ap.fast_targets(cfg),
            "agents": [
                {
                    "name": n,
                    "role": a.get("role", ""),
                    "adapter": a.get("adapter", ""),
                    "enabled": a.get("enabled", True) is not False,
                    "available": bool((status.get(n) or {}).get("available", True)),
                }
                for n, a in cfg["agents"].items()
            ],
        }

    @app.put("/v1/agents/fast")
    def agents_fast_put(body: dict, rt: Runtime = Depends(get_rt)):
        """Update the ordered list of fast-tier models in agents.yaml."""
        from pga.agents import pool as ap
        cfg = ap.load()
        targets = body.get("targets") if isinstance(body, dict) else None
        if not isinstance(targets, list):
            raise HTTPException(422, "targets must be a list")
        cfg["routing"]["fast"] = {"targets": targets}
        try:
            saved = ap.save(cfg)
        except ap.PoolError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"ok": True, "targets": ap.fast_targets(saved)}

    @app.get("/v1/agents/avatars")
    def agents_avatars(rt: Runtime = Depends(get_rt)):
        """The avatars you set, by agent: the page draws them wherever that agent answers."""
        from pga.agents import avatars, pool as ap
        out = {}
        for name, a in ap.load()["agents"].items():
            v = avatars.view(name, a)
            if v["image"] or v["text"] or v["color"]:
                out[name] = v
        return {"avatars": out}

    @app.get("/v1/agents/{name}/avatar")
    def agent_avatar_file(name: str):
        from pga.agents import avatars
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", name) or (p := avatars.path(name)) is None:
            raise HTTPException(404, "no avatar")
        return FileResponse(p, headers={"Cache-Control": "public, max-age=31536000, immutable"})   # the URL carries its version

    @app.put("/v1/agents/{name}/avatar")
    def agent_avatar_put(name: str, body: dict, rt: Runtime = Depends(get_rt)):
        """Change an agent's avatar: `image` a data URL (null takes the picture away), `text` one or two characters or an
        emoji, `color` #rrggbb (empty: back to its own)."""
        from pga.agents import avatars, pool as ap
        cfg = ap.load()
        if name not in cfg["agents"]:
            raise HTTPException(404, "unknown agent")
        a = dict(cfg["agents"][name])
        try:
            if "image" in body:
                if body["image"]:
                    avatars.save(name, str(body["image"]))
                else:
                    avatars.remove(name)
        except avatars.AvatarError as exc:
            raise HTTPException(422, str(exc)) from exc
        if "text" in body:
            text = avatars.clean_text(body["text"])
            if str(body["text"] or "").strip() and not text:
                raise HTTPException(422, "头像文字最多两个字（或一个 emoji）")
            a["avatar_text"] = text
            if not text:
                a.pop("avatar_text")
        if "color" in body:
            color = str(body["color"] or "").strip()
            if color and not avatars.COLOR.match(color):
                raise HTTPException(422, "颜色要写成 #rrggbb")
            a["avatar_color"] = color
            if not color:
                a.pop("avatar_color")
        if a != cfg["agents"][name]:
            cfg["agents"][name] = a
            try:
                ap.save(cfg)
            except ap.PoolError as exc:
                raise HTTPException(422, str(exc)) from exc
        return {"name": name, "avatar": avatars.view(name, a)}

    @app.get("/v1/users/{user_id}/agents/{name}/profile")
    def agent_profile(user_id: uuid.UUID, name: str, rt: Runtime = Depends(get_rt)):
        """One agent as a profile: who it is, what it is good at and how you set it up (editable), and how it has done
        for you — its last 30 days of attempts, its usage, where your ranking puts it in each kind of work."""
        from pga.agents import links, pool as ap
        from pga.agents.options import options
        from pga.agents.routing import AgentRouter
        from pga.db.models import AgentRun
        u = user_or_404(rt, user_id)
        p = ap.AgentPool(rt)
        if name not in p.adapters:
            raise HTTPException(404, "unknown agent")
        cfg, router = p.cfg["agents"][name], AgentRouter(rt, p)
        st = p.status().get(name, {})
        cats = p.cfg["routing"].get("categories") or {}
        ranking = []
        for c, v in cats.items():
            rows = router.rank(c, user_id=u.id)
            row = next((x for x in rows if x["agent"] == name), None)
            ranking.append({"category": c, "label": (v or {}).get("label", c), "of": len(rows),
                            "position": rows.index(row) + 1 if row else None, "usable": bool(row and row.get("usable")),
                            "why_not": (row or {}).get("why_not")})
        try:
            opts = options(name, p.adapters[name], cfg, rt)
        except Exception:  # noqa: BLE001 - the profile shows without its model list
            opts = {"models": []}
        since = utcnow() - timedelta(days=30)
        tries = rt.session.execute(select(AgentRun.status, func.count(), func.avg(AgentRun.duration_s), func.max(AgentRun.started_at),
                                          func.sum(AgentRun.cost_usd))
                                   .where(AgentRun.user_id == u.id, AgentRun.parent_id.is_not(None), AgentRun.agent == name,
                                          AgentRun.started_at >= since).group_by(AgentRun.status)).all()
        by = {s: (n, d, last, cost) for s, n, d, last, cost in tries}
        total = sum(n for n, *_ in by.values())
        ok = by.get("SUCCEEDED", (0, None, None, None))
        last = max((x[2] for x in by.values() if x[2]), default=None)
        from pga.agents import avatars
        return {"name": name, "avatar": avatars.view(name, cfg), "adapter": cfg.get("adapter"), "type": p.adapters[name].type, "role": cfg.get("role") or "",
                "instructions": cfg.get("instructions") or "", "capabilities": list(cfg.get("capabilities") or []),
                "traits": {k: int((cfg.get("traits") or {}).get(k) or 3) for k in ("quality", "speed", "cost")},
                "max_concurrent": int(cfg.get("max_concurrent") or 1), "account": cfg.get("account") or "",
                "enabled": st.get("enabled", True), "available": st.get("available"), "detail": st.get("detail") or "",
                "link": (links.view() if links.active() else {}).get(name), "about_link": cfg.get("link") or "",
                "quota": router.quota(name).as_dict(), "ranking": ranking,
                "categories": {c: (v or {}).get("label", c) for c, v in cats.items()},
                "models": [{"id": m.get("id"), "label": m.get("label") or m.get("id")} for m in (opts.get("models") or [])][:24],
                "default_model": opts.get("default_model"), "default_effort": opts.get("default_effort"), "images": bool(opts.get("images")),
                "stats": {"days": 30, "tries": total, "succeeded": ok[0], "failed": sum(by.get(s, (0,))[0] for s in ("FAILED", "TIMEOUT", "INTERRUPTED")),
                          "stopped": by.get("STOPPED", (0,))[0], "avg_s": round(ok[1], 1) if ok[1] else None,
                          "last_at": last.isoformat() if last else None, "cost_usd": round(sum(x[3] or 0 for x in by.values()), 4)}}

    @app.put("/v1/agents/{name}/profile")
    def agent_profile_put(name: str, body: dict, rt: Runtime = Depends(get_rt)):
        """What you can change from an agent's profile: its introduction, standing instructions (given to it with every
        question), the kinds of work it takes, its traits for the ranking, how many tasks it runs at once, its account label."""
        from pga.agents import pool as ap
        cfg = ap.load()
        if name not in cfg["agents"]:
            raise HTTPException(404, "unknown agent")
        a = dict(cfg["agents"][name])
        if "role" in body:
            a["role"] = str(body["role"] or "").strip()[:120]
        if "instructions" in body:
            text = str(body["instructions"] or "").strip()[:2000]
            a["instructions"] = text
            if not text:
                a.pop("instructions")
        if "capabilities" in body:
            caps = [c for c in dict.fromkeys(str(x) for x in body["capabilities"] or []) if re.fullmatch(r"[a-z_]{1,24}", c)][:16]
            if not caps:
                raise HTTPException(422, "至少保留一种擅长的工作")
            a["capabilities"] = caps
        if isinstance(body.get("traits"), dict):
            a["traits"] = {**(a.get("traits") or {}), **{k: max(1, min(5, int(body["traits"][k]))) for k in ("quality", "speed", "cost")
                                                        if str(body["traits"].get(k, "")).lstrip("-").isdigit()}}
        if "max_concurrent" in body:
            try:
                a["max_concurrent"] = max(1, min(16, int(body["max_concurrent"])))
            except (TypeError, ValueError) as exc:
                raise HTTPException(422, "同时运行数要是 1–16 的整数") from exc
        if "account" in body:
            label = str(body["account"] or "").strip()[:80]
            a["account"] = label
            if not label:
                a.pop("account")
        cfg["agents"][name] = a
        try:
            ap.save(cfg)
        except ap.PoolError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"name": name, "saved": True}

    @app.put("/v1/agents/{name}/account")
    def agents_account(name: str, body: dict, rt: Runtime = Depends(get_rt)):
        """Which account an agent copy is signed in with (e.g. the e-mail), as a label shown next to its name. A
        Claude Code token from `claude setup-token` cannot tell its own account, so you say which one it is."""
        from pga.agents import pool as ap
        cfg = ap.load()
        if name not in cfg["agents"]:
            raise HTTPException(404, "unknown agent")
        label = str(body.get("account") or "").strip()[:80]
        cfg["agents"][name] = {**cfg["agents"][name], **({"account": label} if label else {})}
        if not label:
            cfg["agents"][name].pop("account", None)
        try:
            ap.save(cfg)
        except ap.PoolError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"name": name, "account": label or None}

    @app.put("/v1/agents/secrets")
    def agents_secrets(body: dict, rt: Runtime = Depends(get_rt)):
        """Tokens an agent CLI needs (e.g. CLAUDE_CODE_OAUTH_TOKEN): written to pga/.env only, never returned."""
        from pga.agents import pool as ap
        allowed = {n for ad in ap.AgentPool(rt).adapters.values() if hasattr(ad, "secret_names") for n in ad.secret_names()}
        for name, value in body.items():
            if name not in allowed:
                raise HTTPException(422, f"{name} is not a secret any agent declares")
            try:
                catalog.set_key(name, str(value or ""))
            except catalog.ModelConfigError as exc:
                raise HTTPException(422, str(exc)) from exc
        return _pool_view(rt)

    @app.post("/v1/agents/{name}/clone", status_code=201)
    def agents_clone(name: str, body: dict | None = None, rt: Runtime = Depends(get_rt)):
        """A second copy of an agent (another account or API key): same kind and settings, its own token / key, its own
        quota and history; it joins every category right after the original."""
        new = _clone(rt, name, body or {})
        return {"name": new, **_pool_view(rt)}

    def _clone(rt: Runtime, name: str, body: dict, env_for=None) -> str:
        import copy
        import re as _re

        from pga.agents import pool as ap
        data = ap.load()
        agents = data["agents"]
        if name not in agents:
            raise HTTPException(404, "unknown agent")
        new = str((body or {}).get("name") or "").strip().lower()
        if not new:
            i = 2
            while f"{name}-{i}" in agents:
                i += 1
            new = f"{name}-{i}"
        if not _re.match(r"^[a-z0-9][a-z0-9_-]{0,39}$", new) or new in agents:
            raise HTTPException(422, f"name {new!r} is taken or not allowed (lowercase letters, digits, - or _)")
        a = copy.deepcopy(agents[name])
        suffix = _re.sub(r"[^A-Z0-9]", "_", new.upper())
        ad = ap.AgentPool(rt).adapters[name]
        a["secret_keys"] = {env: f"{env}__{suffix}" for env in ad.secret_map()}
        if isinstance(a.get("api"), dict) and a["api"].get("key_env"):
            a["api"]["key_env"] = f"{str(a['api']['key_env']).split('__')[0]}__{suffix}"
        a["role"] = f"{a.get('role') or name} · #{new.rsplit('-', 1)[-1]}"
        a["link"] = (a.get("link") or "") + f"（{new} 是 {name} 的第二份：自己的令牌 / key、自己的额度）"
        a["clone_of"] = name
        if env_for is not None:                          # e.g. its own CODEX_HOME: a login of its own
            a["env"] = {**(a.get("env") or {}), **env_for(new)}
        # the new account's token(s), given with the same names as the original's (e.g. CLAUDE_CODE_OAUTH_TOKEN): saved
        # under the copy's own names before anything else, so a rejected token leaves no half-made agent behind
        given = (body or {}).get("secrets") or {}
        if not isinstance(given, dict):
            raise HTTPException(422, "secrets must be an object")
        names = dict(a["secret_keys"])
        api_orig = (agents[name].get("api") or {}).get("key_env")
        if api_orig and isinstance(a.get("api"), dict):
            names[str(api_orig)] = a["api"]["key_env"]
        for env, value in given.items():
            if env not in names:
                raise HTTPException(422, f"{name} has no secret called {env}")
            if not str(value or "").strip():
                raise HTTPException(422, "the token is empty")
            try:
                catalog.set_key(names[env], str(value).strip())
            except catalog.ModelConfigError as exc:
                raise HTTPException(422, str(exc)) from exc
        agents[new] = a
        for c in (data["routing"].get("categories") or {}).values():
            pref = c.get("prefer") or []
            if name in pref and new not in pref:
                pref.insert(pref.index(name) + 1, new)
        try:
            ap.save(data)
        except ap.PoolError as exc:
            raise HTTPException(422, str(exc)) from exc
        return new

    # ---------------------------------------------------------------- another account by signing in (Codex, Hermes)

    @app.post("/v1/agents/{name}/accounts/login", status_code=201)
    def agents_account_login(name: str, rt: Runtime = Depends(get_rt)):
        """Sign in another account: ChatGPT / Codex gets a copy with its own Codex folder; Hermes adds the login to its
        own account pool. Returns the link and one-time code to show; poll GET /v1/agents/logins/{id}."""
        from pga.agents import accounts
        from pga.agents import pool as ap
        p = ap.AgentPool(rt)
        ad = p.adapters.get(name)
        if ad is None:
            raise HTTPException(404, "unknown agent")
        exe = ad.exe()
        if not exe:
            raise HTTPException(422, f"{name} is not installed on this Mac")
        cfg = p.cfg["agents"][name]
        if ad.type == "codex_local":
            home = (cfg.get("env") or {}).get("CODEX_HOME")
            target = name
            if not (cfg.get("clone_of") and home):               # the original: make the copy with a folder of its own
                target = _clone(rt, name, {}, env_for=lambda new: {"CODEX_HOME": str(accounts.codex_home(new))})
                ad = ap.AgentPool(rt).adapters[target]
            lg = accounts.start(target, "codex", [exe, "login", "--device-auth"], ad.env(),
                                note=f"在打开的页面登录另一个 ChatGPT 账号；登录后它就是 {target}")
        elif ad.type == "hermes_local":
            lg = accounts.start(name, "hermes", [exe, "auth", "add", "openai-codex", "--no-browser"], ad.env(),
                                note="登录另一个 ChatGPT 账号：它会加进 Hermes 自己的账号池，一个用完自动换下一个")
        else:
            raise HTTPException(422, "this agent adds accounts with a token or key (＋ beside it)")
        import time as _time
        for _ in range(80):                                      # the link and code appear within a few seconds
            if lg.status != "starting":
                break
            _time.sleep(0.25)
        return {**lg.view(), **_pool_view(rt)}

    @app.get("/v1/agents/logins/{lid}")
    def agents_login_status(lid: str, rt: Runtime = Depends(get_rt)):
        from pga.agents import accounts, links
        lg = accounts.get(lid)
        if lg is None:
            raise HTTPException(404, "no such sign-in")
        v = lg.view()
        if v["status"] == "done" and not getattr(lg, "_after", False):
            lg._after = True
            accounts.forget_pool()
            try:
                if links.KEEPER:
                    links.KEEPER[0].check(lg.agent)             # see the new login at once
            except Exception:  # noqa: BLE001 - the heartbeat will look again
                pass
        return v

    @app.delete("/v1/agents/logins/{lid}")
    def agents_login_cancel(lid: str):
        from pga.agents import accounts
        lg = accounts.get(lid)
        if lg is None:
            raise HTTPException(404, "no such sign-in")
        lg.cancel()
        return lg.view()

    @app.get("/v1/agents/{name}/pool")
    def agents_pool_accounts(name: str, rt: Runtime = Depends(get_rt)):
        """Hermes' own account pool (the ChatGPT logins it rotates through)."""
        from pga.agents import accounts
        from pga.agents import pool as ap
        ad = ap.AgentPool(rt).adapters.get(name)
        if ad is None or ad.type != "hermes_local" or not ad.exe():
            return {"accounts": []}
        return {"accounts": accounts.hermes_pool(ad.exe())}

    @app.delete("/v1/agents/{name}")
    def agents_delete(name: str, rt: Runtime = Depends(get_rt)):
        """Remove an agent you added (a copy); the built-in ones can only be disabled."""
        from pga.agents import pool as ap
        data = ap.load()
        a = data["agents"].get(name)
        if a is None:
            raise HTTPException(404, "unknown agent")
        if not a.get("clone_of"):
            raise HTTPException(422, "only an agent you added can be removed; disable this one instead")
        del data["agents"][name]
        for c in (data["routing"].get("categories") or {}).values():
            c["prefer"] = [n for n in c.get("prefer") or [] if n != name]
        fast_cfg = data["routing"].get("fast")
        if isinstance(fast_cfg, dict) and isinstance(fast_cfg.get("targets"), list):
            fast_cfg["targets"] = [t for t in fast_cfg["targets"] if isinstance(t, dict) and t.get("agent") != name]
        for w in data["workflows"].values():
            for k in ("agents", "members", "workers"):
                if isinstance(w.get(k), list):
                    w[k] = [n for n in w[k] if n != name]
            for k in ("chair", "planner", "merge"):
                if w.get(k) == name:
                    w[k] = a["clone_of"]
        try:
            ap.save(data)
        except ap.PoolError as exc:
            raise HTTPException(422, str(exc)) from exc
        return _pool_view(rt)

    @app.get("/v1/agents/live/{lid}/image/{n}")
    async def agents_live_image(lid: str, n: int):
        """A screenshot a running answer took (the latest few are kept while it works)."""
        from pga.agents import live
        hub = getattr(app.state, "mesh", None)
        if hub and "~" in lid:
            res = await hub.forward(lid, "GET", "/v1/agents/live/{lid}/image/" + str(n))
            return Response(res.content, media_type=res.headers["content-type"])
        img = live.image(lid, n)
        if img is None or not re.fullmatch(r"image/(png|jpeg|gif|webp)", img[1]):
            raise HTTPException(404, "image not found")
        return Response(content=img[0], media_type=img[1], headers={"Cache-Control": "private, max-age=3600"})

    @app.post("/v1/users/{uid}/agents/live/{lid}/steer")
    async def agents_steer(uid: uuid.UUID, lid: str, body: dict):
        from pga.agents import live
        key, mid, text = body.get("conversation"), body.get("message_id"), body.get("text")
        if not all(isinstance(x, str) and x.strip() for x in (key, mid, text)) or len(key) > 80 or len(mid) > 100 or len(text) > 50000:
            raise HTTPException(422, "需要对话、消息编号和不超过 50000 字的补充文本")
        hub = getattr(app.state, "mesh", None)
        if hub and "~" in lid:
            path = f"/v1/users/{uid}/agents/live/{{lid}}/steer"
            return (await hub.forward(lid, "POST", path, body)).json()
        try:
            return live.steer(lid, f"{uid}:{key}", mid, text)
        except live.SteerRejected as exc:
            return {"status": "rejected", "error": str(exc)}

    @app.post("/v1/agents/live/{lid}/stop")
    async def agents_stop(lid: str):
        """Stop an answer while it is being written: the agent is interrupted, what it said so far is kept."""
        from pga.agents import live
        hub = getattr(app.state, "mesh", None)
        if hub and "~" in lid:
            return (await hub.forward(lid, "POST", "/v1/agents/live/{lid}/stop")).json()
        if not live.stop(lid):
            return {"stopping": None, "running": False, "id": lid}
        return {"stopping": lid}

    @app.get("/v1/agents/{name}/options")
    def agent_options(name: str, rt: Runtime = Depends(get_rt)):
        """What you can choose when talking to this agent: models (with their efforts), and whether it takes images."""
        from pga.agents import pool as ap
        from pga.agents.options import options
        p = ap.AgentPool(rt)
        if name not in p.adapters:
            raise HTTPException(404, "unknown agent")
        return options(name, p.adapters[name], p.cfg["agents"][name], rt)

    @app.get("/v1/agents/links")
    def agents_links():
        """How each agent is connected right now (API / app-server / session / CLI) and whether it is reachable."""
        from pga.agents import links
        return {"active": links.active(), "links": links.view(), "heartbeat_minutes": links.HEARTBEAT_MIN}

    @app.post("/v1/agents/links/check")
    def agents_links_check(body: dict | None = None):
        """Check one agent's link now (or all of them): the same probe the heartbeat runs."""
        from pga.agents import links
        if not links.KEEPER:
            raise HTTPException(409, "the link keeper is not running (start PGA with `python -m pga all`)")
        name = str((body or {}).get("agent") or "")
        k = links.KEEPER[0]
        done = {name: k.check(name)} if name else k.check_all()
        return {"checked": list(done), "links": links.view()}

    @app.post("/v1/agents/test")
    def agents_test(body: dict, rt: Runtime = Depends(get_rt)):
        """Test one agent with a short isolated prompt; optional model/effort are passed as explicit choices."""
        from pga.agents import AgentResult, AgentTask
        from pga.agents import pool as ap
        p = ap.AgentPool(rt)
        raw_name = body.get("agent")
        if not isinstance(raw_name, str) or not raw_name.strip() or len(raw_name) > 80:
            raise HTTPException(422, "agent must be a non-empty agent name")
        name = raw_name.strip()
        if name not in p.adapters:
            raise HTTPException(404, "unknown agent")
        ad, cfg = p.adapters[name], p.cfg["agents"][name]
        model, effort = body.get("model"), body.get("effort")
        # The model rail sends empty strings for its implicit/default choice.
        if model is not None and (not isinstance(model, str) or len(model) > 200):
            raise HTTPException(422, "model must be a model id up to 200 characters")
        if effort is not None and (not isinstance(effort, str) or len(effort) > 40):
            raise HTTPException(422, "effort must be a value up to 40 characters")
        model, effort = model.strip() if isinstance(model, str) else None, effort.strip() if isinstance(effort, str) else None
        model, effort = model or None, effort or None
        supports_model = ad.type in {"codex_local", "claude_local", "codebuddy_local", "gemini_local", "antigravity_local", "dsh_acp", "llm"}
        supports_effort = ad.type in {"codex_local", "claude_local", "codebuddy_local", "antigravity_local", "dsh_acp", "llm", "hermes_local"}
        if model and not supports_model:
            raise HTTPException(422, f"{name} does not accept a model override")
        if effort and not supports_effort:
            raise HTTPException(422, f"{name} does not accept a reasoning effort override")
        if effort and ad.type in ("dsh_acp", "llm"):
            available = agent_options(name, rt)
            selected = next((m for m in available["models"] if m["id"] == (model or available["default_model"])), None)
            if not selected or effort not in [level["id"] for level in selected["efforts"]]:
                raise HTTPException(422, "所选模型不支持这个思考强度")
        raw_timeout = body.get("timeout_s", 25)
        if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)) or not math.isfinite(raw_timeout):
            raise HTTPException(422, "timeout_s must be a finite number")
        timeout_s = max(1.0, min(float(raw_timeout), 45.0))
        task_prompt = "In one short sentence, say what 2 + 2 equals. Keep the answer under 20 words."
        started_at = time.monotonic()
        deadline = started_at + timeout_s

        # Share the regular per-agent capacity slots and limit all such probes together. Slots remain
        # occupied until an adapter really exits, even if the HTTP request has already timed out.
        if not _AGENT_TEST_LIMIT.acquire(blocking=False):
            return {"ok": False, "available": True, "busy": True, "status": "BUSY",
                    "detail": "model test capacity is full", "error": "测试较忙，请稍后重试", "duration_s": 0.0}
        agent_slot = ap._slot(name, int(cfg.get("max_concurrent", 1)))
        if not agent_slot.acquire(blocking=False):
            _AGENT_TEST_LIMIT.release()
            return {"ok": False, "available": True, "busy": True, "status": "BUSY",
                    "detail": "agent is at its concurrency limit", "error": "该模型正忙，请稍后重试", "duration_s": 0.0}
        worker_owns_slots = False
        try:
            ok, detail = ad.available()
            if not ok:
                return {"ok": False, "available": False, "detail": detail, "status": "UNAVAILABLE",
                        "duration_s": round(time.monotonic() - started_at, 2)}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {"ok": False, "available": True, "status": "TIMEOUT", "detail": detail,
                        "error": f"no answer within {timeout_s:.0f}s", "duration_s": round(time.monotonic() - started_at, 2)}
            worker_adapter = ad
            if isinstance(ad, ap.LLM):
                # Do not let a timed-out worker retain or use the request-scoped ORM session.
                # It gets a private provider configuration with a per-probe deadline and no retries.
                from types import SimpleNamespace
                model = model or ad.rt.router.model_for(int(cfg.get("tier", 2)))
                probe_provider = _agent_test_provider(ad.rt.router.provider, max(0.1, deadline - time.monotonic()))
                worker_adapter = ap.LLM(name, cfg, SimpleNamespace(
                    router=SimpleNamespace(provider=probe_provider)))
            # Hermes needs a second iteration to finalize even a tool-free answer.
            probe_turns = 2 if ad.type == "hermes_local" else 1
            task = AgentTask(prompt=task_prompt, kind="general", permissions="read_only", workspace=None,
                             timeout_s=remaining, max_turns=probe_turns,
                             meta={**({"model": model, "lock_model": True} if model else {}),
                                   **({"effort": effort, "lock_effort": True} if effort else {})})
            result_box: dict[str, Any] = {}

            def execute_test() -> None:
                try:
                    result_box["result"] = worker_adapter.run(task)
                except Exception as exc:  # a broken adapter must become a test result, not a 500
                    result_box["result"] = AgentResult(ok=False, status="FAILED", error=f"{type(exc).__name__}: {exc}"[:500])
                finally:
                    agent_slot.release()
                    _AGENT_TEST_LIMIT.release()

            worker = threading.Thread(target=execute_test, name=f"pga-agent-test-{name}", daemon=True)
            worker.start()
            worker_owns_slots = True
            worker.join(remaining)
            elapsed = round(time.monotonic() - started_at, 2)
            if worker.is_alive():
                r = AgentResult(ok=False, status="TIMEOUT", error=f"no answer within {timeout_s:.0f}s")
            else:
                r = result_box.get("result") or AgentResult(ok=False, status="FAILED", error="agent returned no result")
            actual_model = r.model or (r.data or {}).get("model")
            model_match = None
            if model and actual_model:
                requested, reported = model.casefold(), str(actual_model).casefold()
                model_match = requested in ("auto", "default") or requested == reported
                if not model_match and ad.type == "claude_local" and requested in {"opus", "sonnet", "haiku", "fable"}:
                    model_match = requested in reported
                if not model_match and ad.type != "llm":
                    r.ok, r.status = False, "FAILED"
                    r.error = f"所选模型 {model} 未被使用；agent 实际报告 {actual_model}"[:500]
            elif model:
                # Some CLIs accept an explicit model flag but do not report the effective id.
                # Return the requested id as the tested choice, while making that limitation visible.
                actual_model = model
            if r.ok and not str(r.text or "").strip():
                r.ok, r.status, r.error = False, "FAILED", r.error or "agent returned an empty answer"
            from pga.db.models import AgentRun
            rt.session.add(AgentRun(workflow="test", pattern="single", step="run", agent=name, adapter=ad.type,
                                    status=r.status, prompt=task_prompt, output=str(r.text or "")[:500], error=r.error,
                                    cost_usd=r.cost_usd, duration_s=elapsed, finished_at=utcnow()))
            if not worker.is_alive():
                from pga.agents import links
                from pga.agents import quota as aq
                aq.clear()
                if links.KEEPER:
                    threading.Thread(target=links.KEEPER[0].check, args=(name,), daemon=True).start()
            return {"ok": bool(r.ok), "available": True, "busy": False, "status": r.status,
                    "detail": detail, "reply": str(r.text or "")[:200], "error": r.error,
                    "duration_s": elapsed, "cost_usd": r.cost_usd, "via": (r.data or {}).get("via", "cli"),
                    "model": str(actual_model) if actual_model else None, "requested_model": model,
                    "model_confirmed": model_match,
                    "effort": effort or (r.data or {}).get("effort")}
        finally:
            if not worker_owns_slots:
                agent_slot.release()
                _AGENT_TEST_LIMIT.release()

    @app.post("/v1/users/{user_id}/agents/run", status_code=202)
    def agents_run(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Give work to the pool. In the background by default (a job); `wait: true` runs it now."""
        from pga.agents import pool as ap
        u = user_or_404(rt, user_id)
        flow, prompt = str(body.get("workflow") or "general"), str(body.get("prompt") or "").strip()
        if not prompt:
            raise HTTPException(422, "a prompt is needed")
        if flow not in ap.load()["workflows"]:
            raise HTTPException(422, f"unknown workflow {flow!r}")
        if body.get("wait"):
            with rt.billing(user_ctx(u)):
                return ap.AgentPool(rt).run(flow, prompt, user=u, system=str(body.get("system") or "")).as_dict()
        job = rt.workflow.enqueue("agents.run", user_id=u.id, payload={"workflow": flow, "prompt": prompt[:20000],
                                                                       "system": str(body.get("system") or "")[:4000]},
                                  created_by=Origin.USER, priority=40)
        return {"job_id": str(job.id), "status": job.status.value}

    @app.websocket("/v1/agents/live-stream")
    async def agents_live_stream(socket: WebSocket):
        import asyncio
        from pga.agents import live
        hub = getattr(app.state, "mesh", None)
        use_delta = socket.query_params.get("delta") == "1"
        previous_mesh = None
        previous_remote = {}
        await socket.accept()
        previous_payload, previous_revisions, heartbeat = None, None, 0
        try:
            while True:
                if hub and socket.query_params.get("mesh") == "1" and previous_mesh != hub.revision:
                    previous_mesh = hub.revision
                    await socket.send_json({"type": "mesh_revision", "revision": previous_mesh})
                if use_delta:
                    remote = {row["id"]: row for row in hub.live_rows()} if hub else {}
                    if previous_revisions is None:
                        payload, revisions = live.snapshot_full_delta()
                        if remote:
                            # Append to the encoded local array without decoding all local traces.
                            peers = json.dumps(list(remote.values()), ensure_ascii=False)
                            payload = payload[:-1] + ("," if revisions else "") + peers[1:]
                        has_changes = True
                    else:
                        # MeshHub replaces peer snapshots atomically. Row equality also
                        # detects updates from peers that do not send revision numbers.
                        if remote != previous_remote:
                            changed = [row for lid, row in remote.items() if row != previous_remote.get(lid)]
                            removed = sorted(previous_remote.keys() - remote.keys())
                            await socket.send_json({"type": "live_delta", "runs": changed, "removed": removed})
                            heartbeat = asyncio.get_running_loop().time()
                        revisions = live.snapshot_revisions()
                        has_changes = revisions != previous_revisions
                        if has_changes:
                            payload, revisions = live.snapshot_delta_payload(previous_revisions)
                        else:
                            payload = '{"type":"live_delta","runs":[],"removed":[]}'
                    previous_remote = remote
                else:
                    # Both rows and encoded JSON are shared with other stream clients.
                    # Elapsed time is rendered locally by clients and omitted on the wire.
                    payload = live.snapshot_payload()
                    if hub:
                        remote = hub.live_rows()
                        if remote:
                            payload = json.dumps(json.loads(payload) + remote, ensure_ascii=False)
                    has_changes = payload != previous_payload
                now = asyncio.get_running_loop().time()
                if has_changes or now - heartbeat >= 10:
                    if use_delta:
                        await socket.send_text(payload)
                        previous_revisions = revisions
                    else:
                        await socket.send_text(payload)
                        previous_payload = payload
                    heartbeat = now
                try:
                    message = await asyncio.wait_for(socket.receive(), timeout=0.08)
                    if message["type"] == "websocket.disconnect":
                        return
                except asyncio.TimeoutError:
                    pass
        except (WebSocketDisconnect, OSError, RuntimeError):
            return

    @app.get("/v1/agents/live")
    def agents_live():
        """Agents working right now (and just finished): what each has said so far — the constellation polls this."""
        from pga.agents import live
        hub = getattr(app.state, "mesh", None)
        return live.snapshot() + (hub.live_rows() if hub else [])

    @app.get("/v1/agents/route")
    def agents_route(text: str = "", category: str | None = None, rt: Runtime = Depends(get_rt)):
        """Which agent a request would go to, and why (no agent is run)."""
        from pga.agents.routing import AgentRouter, classify
        cat, why = (category, "指定的类别") if category else classify(text)
        return {"category": cat, "why": why, "ranking": AgentRouter(rt).rank(cat)}

    @app.get("/v1/agents/{name}/account-quota")
    def agent_account_quota(name: str, rt: Runtime = Depends(get_rt)):
        from pga.agents.pool import AgentPool
        from pga.agents.quota import antigravity_account
        pool = AgentPool(rt)
        adapter = pool.adapters.get(name)
        if not adapter or adapter.type != "antigravity_local" or not pool.cfg["agents"][name].get("enabled", True):
            raise HTTPException(404, "Account quota is unavailable for this agent")
        return antigravity_account(name, adapter).as_dict()

    # ---------------------------------------------------------------- what an agent may do in your conversations
    # Per conversation (the button by the composer) and a default for new ones: the access level (read: read and search;
    # auto: acts on its own, only what is risky is held back; full: everything approved), the folder it works in, and
    # whether your own MCP servers are on. New conversations start on auto. PGA's own long-running work is not affected.
    from pga.agents.access import DEFAULT as ACCESS_DEFAULT, OLD_LEVELS as _ACCESS_OLD, access_key, effective_access

    def _access_clean(d: dict) -> dict:
        from pga.agents.routing import ACCESS
        a = str(d.get("access") or "auto")
        a = _ACCESS_OLD.get(a, a)
        if a not in ACCESS:
            raise HTTPException(422, "access: read, auto or full")
        folder = str(d.get("folder") or "").strip()
        if folder:
            folder = os.path.abspath(os.path.expanduser(folder))
            if not os.path.isdir(folder):
                raise HTTPException(422, f"no such folder: {folder}")
        raw_imports = d.get("imports")
        imports: list[str] = []
        if isinstance(raw_imports, list):
            for x in raw_imports:
                s = str(x or "").strip()[:120]
                if s and s not in imports:
                    imports.append(s)
                if len(imports) >= 12:
                    break
        return {"access": a, "folder": folder, "mcp": bool(d.get("mcp")), "imports": imports}

    def access_for(u, key: str, body: dict | None = None) -> dict:
        """What applies to this conversation: what you just sent with the message (and it is kept for the
        conversation), what you set for it before, or your default."""
        # Split lanes are implementation details of one visible conversation.
        # Resolve their permissions live, rather than retaining creation-time copies.
        key = access_key(u, key)
        prefs = dict((u.preferences or {}).get("agent_access") or {})
        if body is not None and "access" in body:
            got = _access_clean(body)
            if remote := effective_access(u, key).get("remote_workspace"):
                got["remote_workspace"] = remote
            if key and (prefs.get("keys") or {}).get(key) != got:
                keys = dict(prefs.get("keys") or {})
                keys[key[:120]] = got
                prefs["keys"] = keys
                u.preferences = {**(u.preferences or {}), "agent_access": prefs}
            return got
        return effective_access(u, key)

    @app.get("/v1/users/{user_id}/access")
    def access_get(user_id: uuid.UUID, key: str = Query("", max_length=120), rt: Runtime = Depends(get_rt)):
        from pga.agents.adapters import _mcp_rules
        u = user_or_404(rt, user_id)
        prefs = (u.preferences or {}).get("agent_access") or {}
        dflt = {**ACCESS_DEFAULT, **(prefs.get("default") or {})}
        current = access_for(u, key)
        from pga import project_context
        if project_context.is_manager(key) and not ((prefs.get("keys") or {}).get(key) or {}).get("folder"):
            from pga.manager_dispatch import workspace
            category_folder = workspace(rt, u, project_context.category(u, key) or "").get("folder")
            if category_folder:
                current = {**current, "folder": category_folder}
        folder = current.get("folder") or ""
        if key and not folder:
            from pga.chats import runs_of
            from pga.db.models import AgentRun
            history = runs_of(rt, u.id, key)
            if history:
                run = history[-1]
                folder = run.workspace or rt.session.scalar(select(AgentRun.workspace).where(
                    AgentRun.parent_id == run.id, AgentRun.workspace.is_not(None)
                ).order_by(AgentRun.started_at.desc()).limit(1)) or ""
        current = {**current, "resolved_folder": folder}
        return {"default": {**dflt, "access": _ACCESS_OLD.get(dflt["access"], dflt["access"])}, "current": current,
                "mcp_servers": [x for x in _mcp_rules().split(",mcp__") if x]}

    @app.put("/v1/users/{user_id}/access")
    def access_put(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Set it for one conversation (`key`), or as the default for new ones (`as_default`)."""
        u = user_or_404(rt, user_id)
        got = _access_clean(body)
        rt.session.refresh(u, with_for_update=True)
        prefs = dict((u.preferences or {}).get("agent_access") or {})
        key = str(body.get("key") or "")
        remote = body.get("remote_workspace", effective_access(u, key).get("remote_workspace"))
        if remote:
            import re
            if (not isinstance(remote, dict) or not isinstance(remote.get("peer"), str)
                    or not re.fullmatch(r"[0-9a-f]{32}", remote["peer"])
                    or not isinstance(remote.get("path"), str) or not remote["path"].startswith("/")
                    or len(remote["path"]) > 1000 or "\x00" in remote["path"]):
                raise HTTPException(422, "无效的远程目录")
            if not key or body.get("as_default"):
                raise HTTPException(422, "请为单条对话选择远程目录")
            got.update(folder="", remote_workspace={"peer": remote["peer"], "path": remote["path"],
                       "name": str(remote.get("name") or remote["peer"])[:120]})
        if body.get("as_default"):
            prefs["default"] = got
        if body.get("key"):
            keys = dict(prefs.get("keys") or {})
            keys[access_key(u, str(body["key"]))] = got
            prefs["keys"] = keys
        u.preferences = {**(u.preferences or {}), "agent_access": prefs}
        rt.session.commit()
        return got

    @app.post("/v1/users/{user_id}/approvals/{node}~{approval_id}")
    async def approve_mesh_tool(user_id: uuid.UUID, node: str, approval_id: str, body: dict):
        hub = getattr(app.state, "mesh", None)
        if not hub:
            raise HTTPException(404)
        path = f"/v1/users/{user_id}/approvals/{{lid}}"
        return (await hub.forward(f"{node}~{approval_id}", "POST", path, body)).json()

    @app.post("/v1/users/{user_id}/approvals/{approval_id}")
    def approve_tool(user_id: uuid.UUID, approval_id: str, body: dict, rt: Runtime = Depends(get_rt)):
        from pga.agents import approvals
        u = user_or_404(rt, user_id)
        decision = body.get("decision")
        if decision not in ("allow", "deny", "full"):
            raise HTTPException(422, "decision: allow, deny or full")
        try:
            row = approvals.pending(approval_id, user_id)
        except KeyError:
            raise HTTPException(404, "Approval no longer pending")
        key = row["conversation"][len(str(user_id)) + 1:]
        access = None
        if decision == "full":
            from sqlalchemy import text as sql_text
            from sqlalchemy.exc import OperationalError
            try:
                if rt.session.get_bind().dialect.name == "postgresql":
                    rt.session.execute(sql_text("SET LOCAL lock_timeout = '2500ms'"))
                # Read fresh preferences under the lock: simultaneous approvals
                # must not overwrite another conversation's permission change.
                rt.session.refresh(u, with_for_update=True)
                access = {**access_for(u, key), "access": "full"}
                access_for(u, key, access)
                approvals.answer(approval_id, user_id, decision, persist=rt.session.commit)
            except KeyError:
                rt.session.rollback()
                raise HTTPException(409, "Approval expired; retry the operation")
            except OperationalError as exc:
                rt.session.rollback()
                raise HTTPException(503, "权限保存暂时被其他任务占用，尚未批准操作。请重试，或先点‘允许这次’继续当前操作。") from exc
        else:
            try:
                approvals.answer(approval_id, user_id, decision)
            except KeyError:
                raise HTTPException(409, "Approval expired; retry the operation")
        return {"ok": True, "key": key, "access": access}

    @app.post("/v1/users/{user_id}/agents/ask")
    def agents_ask(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """The agent chat: ask one agent (or `auto`: routed by category, preference and remaining usage)."""
        from pga.agents.routing import AgentRouter
        u = user_or_404(rt, user_id)
        text = str(body.get("text") or "").strip()
        if not text:
            raise HTTPException(422, "text is needed")
        from pga import project_context
        manager_key = str(body.get("conversation") or "")
        if project_context.is_manager(manager_key):
            return manager_submit(user_id, body, rt)
        if qa_pool.worker_prefix(manager_key):
            name = project_context.category(u, manager_key)
            if not name:
                raise HTTPException(404, "找不到这个对话总集")
            return manager_submit(user_id, {**body, "conversation": project_context.manager_key(u, name), "source_feed": manager_key}, rt)
        context, project = None, None
        if body.get("project_id"):                          # your project, whichever agent works in it
            from pga.projects import ProjectError, Projects
            try:
                ps = Projects(rt.session)
                project = ps.get(u.id, uuid.UUID(str(body["project_id"])))
                ps.touch(project)
            except (ProjectError, ValueError) as exc:
                raise HTTPException(404, str(exc)) from exc
        if body.get("aim_id") and body.get("role"):              # talking to one member of an aim's team
            from pga.db.models import Aim
            from pga.teams import TeamError, TeamService
            aim = rt.session.get(Aim, uuid.UUID(str(body["aim_id"])))
            if aim is None or aim.user_id != u.id:
                raise HTTPException(404, "aim not found")
            try:
                ts = TeamService(rt)
                context = ts.ask_context(aim, str(body["role"]))
                body["agent"] = body.get("agent") if body.get("agent") not in (None, "", "auto") else (ts.member(aim, str(body["role"])) or "auto")
            except TeamError as exc:
                raise HTTPException(422, str(exc)) from exc
        capture_kid = None
        try:
            tail = None
            if body.get("web"):                                     # look it up on the web (agents with web tools only)
                tail = ("[The user turned on web search for this message: search the web (WebSearch / WebFetch) for current, "
                        "first-hand information before answering, and cite the pages you used as links.]")
            if body.get("refs"):                                    # datasets you pinned: after the question (the cached opening stays the same)
                from pga.tree import refs_context
                tail = "\n\n".join(x for x in [tail, refs_context(rt, [str(x) for x in body["refs"]][:8], u.id, text)] if x) or None
            ckey = str(body.get("conversation") or "")
            from pga import project_context, recycle
            if ckey:
                recycle.touched(u, ckey)                           # a new message in a conversation the rules archived: it comes back
            if body.get("scope") and ckey:                         # a conversation a category's manager made: held to that category
                try:
                    want = project_context.project_name(u, str(body["scope"])[:80])
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
                if project_context.category(u, ckey) != want:
                    raise HTTPException(422, "这段对话不在管理员的分类里")
                project_context.hold(u, ckey, want)
                rt.session.commit()
            scope = project_context.scope_of(u, ckey)
            if body.get("history_from"):                          # same-chat replies also work outside managed categories
                src = str(body["history_from"])[:120]
                if src == ckey or (scope and project_context.category(u, src) == scope):
                    from pga.chats import history as chat_history
                    body["history"] = chat_history(rt, u, src)
            from pga import projectsort
            pst = projectsort.state(u)
            if ckey.startswith("chat:free-") and ckey not in pst["of"]:
                pst["of"] = {**pst["of"], ckey: projectsort.EVERYDAY}
                projectsort.save(u, pst)
            if ckey in pst.get("drafts", {}):
                pst["drafts"] = {k: v for k, v in pst["drafts"].items() if k != ckey}
                projectsort.save(u, pst)
                rt.session.commit()
            from pga.chats import name_branch_question, branch_of, history as chat_history
            branch = branch_of(u, ckey)
            bounded = branch is not None
            if qa_pool.summary_of(ckey):
                # Only server-owned turns of this worker, even when a client sent feed history.
                own_history = chat_history(rt, u, ckey)
                if own_history or not body.get("history_from") or body.get("history_from") == ckey:
                    body["history"] = own_history
            if bounded:
                body["history"] = chat_history(rt, u, ckey)
            replay_run = None
            if body.get("replay_question") and branch and branch.get("question_run"):
                from pga.db.models import AgentRun
                replay_run = rt.session.get(AgentRun, uuid.UUID(branch["question_run"]))
                if not replay_run or replay_run.user_id != u.id or replay_run.prompt != text or body["history"] != branch["snapshot"]:
                    raise HTTPException(409, "分支或原始提问已改变，请重新打开分支")
            if body.get("replay_question") and branch and branch.get("question_images"):
                import base64
                from pga.db.models import AgentConversation
                from pga.hub import steps
                src = branch["question_images"]
                record = rt.session.get(AgentConversation, uuid.UUID(src["import"]))
                linked = rt.session.get(LinkedAgent, record.linked_agent_id) if record else None
                kind = SOURCE.get(linked.connector) if linked and linked.user_id == u.id else None
                transcript = steps.transcript(record.external_id, kind) if kind else None
                body["images"] = []
                for ref in src["refs"][:6]:
                    image = steps.image(transcript, ref, kind) if transcript else None
                    if not image:
                        raise HTTPException(422, "找不到导入提问的原图，请重新附上后发送")
                    raw, mime = image
                    body["images"].append({"data": f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")})
            from pga.conversation_clipboard import context as clipboard_context
            try:
                stored_history = chat_history(rt, u, ckey) if ckey else []
                copied = clipboard_context(u.id, text, stored_history)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if copied:
                tail = "\n\n".join(x for x in (tail, copied) if x)
            if name_branch_question(rt, u, ckey, text):
                rt.session.commit()
            sysp = ((u.preferences or {}).get("chat_system") or {}).get(ckey) if ckey else None
            if sysp:                                               # your own instructions for this conversation
                context = ((context or "") + "\n\n<your_instructions_for_this_conversation>\n" + sysp + "\n</your_instructions_for_this_conversation>").strip()
            wired = ((u.preferences or {}).get("chat_ctx") or {}).get(ckey) if ckey else None
            if wired and not bounded:                              # pinned history cannot be widened by stage context
                from pga.agent.common import fence
                context = ((context or "") + "\n\n" + fence("context_wired_in_by_the_user", wired, 40000, note="notes, skills, documents, files and other conversations the user put in front of this conversation")).strip()
            # Branch history includes its parent's turns. Only the branch's own turns
            # determine whether this is its opening request.
            opening = not stored_history
            if bounded and stored_history:
                from pga.chats import runs_of
                opening = not runs_of(rt, u.id, ckey)
            shared = project_context.build(rt, u, ckey, text, force=bool(scope),
                                           predecessor=str(body.get("history_from") or "")[:120]) if opening else {}
            category_name = shared.get("project") if opening else project_context.category(u, ckey)
            if not opening and category_name == projectsort.EVERYDAY and not (scope or bounded or project_context.is_manager(ckey)):
                if not project_context.settings(u, category_name)["enabled"]:
                    category_name = None
            if scope:                                              # what it may draw on: this category, the web, and you
                context = ((context or "") + "\n\n" + project_context.SCOPE_NOTE.format(name=scope)).strip()
            if shared.get("text"):
                tail = "\n\n".join(x for x in [tail, shared["text"]] if x)
            if opening and project_context.is_manager(ckey) and category_name:
                tail = "\n\n".join(x for x in [project_context.brief(rt, u, project_context.category(u, ckey)), tail] if x)
            from pga.worldtree import WorldTree, chat_node
            wn = (chat_node(u, ckey) if ckey else None) or (str(body.get("world")) if body.get("world") else None)
            wt, node = WorldTree(rt), None
            if wn and not category_name and not bounded and not scope:
                try:
                    node = wt.get(u, uuid.UUID(wn))
                except ValueError:
                    node = None
                if node is not None:
                    context = ((context or "") + "\n\n" + wt.context(node)).strip()
                    rel = wt.related(node, text)
                    tail = "\n\n".join(x for x in [tail, rel] if x) or None
            if node is None and text.strip() and not category_name and not bounded and not scope: # not in the world tree yet: associations from all of it (pga.associate)
                from pga.associate import block as assoc_block
                try:
                    rel, wt.last_related = assoc_block(rt, u.id, text)
                except Exception:  # noqa: BLE001 - a bonus; the answer goes ahead without it
                    rel = ""
                tail = "\n\n".join(x for x in [tail, rel] if x) or None
            if ckey.startswith("chat:") and not (bounded or body.get("history_from") or qa_pool.summary_of(ckey)):
                supplied = body["history"] if isinstance(body.get("history"), list) else []
                # The UI normally sends only the tail. Use the authoritative full
                # transcript when it matches; preserve deliberately supplied context.
                if not supplied or (len(supplied) <= len(stored_history) and all(
                    isinstance(a, dict) and (a.get("role") == "user") == (b.get("role") == "user")
                    and a.get("text") == b.get("text") for a, b in zip(supplied, stored_history[-len(supplied):])
                )):
                    body["history"] = stored_history
                elif stored_history:
                    # The client edited or translated its tail. Keep that tail and
                    # give the summarizer the original messages preceding it.
                    count = sum(1 for row in supplied if isinstance(row, dict) and row.get("role") == "user")
                    boundary = len(stored_history)
                    if count:
                        starts = [i for i, row in enumerate(stored_history) if row.get("role") == "user"]
                        boundary = starts[-count] if count <= len(starts) else 0
                    body["history"] = stored_history[:boundary] + supplied
            from pga.segments import used_in_ask
            used = used_in_ask(wt, node, getattr(wt, "last_related", []), [str(x) for x in body.get("refs") or []], rt, u)
            acc = access_for(u, ckey, body)
            if scope and not (body.get("mcp") is True or (((u.preferences or {}).get("agent_access") or {}).get("keys") or {}).get(ckey[:120], {}).get("mcp") is True):
                acc = {**acc, "mcp": False}                         # your MCP servers reach outside the category: only where you turned them on
            if category_name and not bounded and (scope or project_context.settings(u, category_name)["enabled"]
                                                   or project_context.is_manager(ckey)):
                from pga.repository_context import snapshot
                folder = project_context.category_folder(rt, u, category_name) or acc.get("folder")
                repo_note = snapshot(folder)
                if repo_note:
                    tail = "\n\n".join(x for x in (tail, repo_note) if x)
            imported = project_context.build_imported(rt, u, ckey, acc.get("imports") or [], text)
            if imported["categories"] and scope:
                dirs_note = (" Read-only folders: " + ", ".join(imported["read_dirs"]) + ".") if imported["read_dirs"] else ""
                context = ((context or "") + "\n\n<imported_category_permissions>\n"
                           + f"In addition to your category \"{scope}\", the user explicitly imported these categories into this conversation: {', '.join(imported['categories'])}.{dirs_note} "
                           + "You are authorized to use their global descriptions, retrieved excerpts, and read files in their folders (read-only; do not modify files there).\n</imported_category_permissions>").strip()
            if imported["text"]:
                tail = "\n\n".join(x for x in [tail, imported["text"]] if x)
            if ckey and not ckey.startswith(("node:", "exchange:", "second:", "regen:", "multi:", "chat:mt-", project_context.MANAGER)):
                place_soon(u.id)
            if body.get("knowledge_id"):
                from pga.knowledge import distill
                capture = distill.claim(u.id, str(body["knowledge_id"]), ckey)
                capture_kid = capture["id"]
                # Put the command after the user's message too: resumed native agents receive the new-text tail.
                tail = "\n\n".join(x for x in [tail, distill.instruction(capture)] if x)
            from pga.knowledge import distill
            # Native tools can pause this request for approval. Release preference writes
            # before running the agent so a concurrent "full" approval can save its decision.
            rt.session.commit()
            with rt.billing(user_ctx(u)), distill.stream(u.id, capture if capture_kid else None):
                res = AgentRouter(rt).ask(u, text[:20000], agent=str(body.get("agent") or "auto"), context=context, tail=tail,
                                           access=acc["access"], folder=acc["folder"] or None, read_dirs=imported["read_dirs"] or None, mcp=acc["mcp"], web=bool(body.get("web")),
                                           model=str(body["model"]) if body.get("model") else None,
                                           effort=str(body["effort"]) if body.get("effort") else None,
                                           **({"manager_effort": body["manager_effort"]} if body.get("manager_effort") else {}),
                                           **({"auto_recommend": True} if body.get("auto_recommend") is True else {}),
                                           **({"manager_manual_model": True} if body.get("manager_manual_model") is True else {}),
                                           images=[x for x in body.get("images") or [] if isinstance(x, dict)][:6],
                                           files=[x for x in body.get("files") or [] if isinstance(x, dict)][:6],
                                           translate=bool(body.get("translate")), project=project,
                                           history=body.get("history") if isinstance(body.get("history"), list) else None,
                                           category=str(body["category"]) if body.get("category") else None,
                                           conversation=str(body["conversation"]) if body.get("conversation") else None,
                                           failover=bool(body.get("failover")),
                                           needs_code=body.get("needs_code") if isinstance(body.get("needs_code"), bool) else None,
                                           **({"replay_run": replay_run} if replay_run is not None else {}),
                                           **({"preview_request_id": str(body["preview_request_id"])[:80]} if body.get("preview_request_id") else {}),
                                           manager_task_id=str(body.get("manager_task_id") or "")[:40],
                                           fallback=[str(x)[:40] for x in body.get("fallback") or [] if isinstance(x, str)][:4])
            if shared.get("project"):
                res["project_context"] = {k: v for k, v in shared.items() if k != "text"}
            if (used or shared.get("project")) and res.get("run_id"):                       # what this question was given, for the conversation's data tree
                from pga.db.models import AgentRun
                try:
                    run = rt.session.get(AgentRun, uuid.UUID(res["run_id"]))
                except ValueError:
                    run = None
                if run is not None:
                    run.data = {**(run.data or {}), "context_used": used,
                                "project_context": {k: v for k, v in shared.items() if k != "text"}}
                    rt.session.commit()
            if capture_kid:
                from pga.knowledge import distill
                try:
                    res["knowledge"] = distill.finish(rt, u, capture_kid, res)
                except Exception as exc:
                    log.exception("knowledge capture finalization failed")
                    rt.session.rollback()
                    res["knowledge"] = distill.fail(u.id, capture_kid, "回答已保留，但知识归档失败，请重试。")
            if res.get("ok") and not res.get("stopped"):
                from pga import chat_titles
                title_key = ckey or (f"run:{res['run_id']}" if res.get("run_id") else "")
                rt.session.commit()  # publish the answer before its title worker reads it
                if getattr(rt.provider, "name", "") != "fake" and chat_titles.eligible(u, title_key):
                    chat_titles.schedule(factory(), make_runtime, u.id, title_key)
            return res
        except ValueError as exc:
            if capture_kid:
                from pga.knowledge import distill
                distill.fail(u.id, capture_kid, str(exc))
            raise HTTPException(422, str(exc)) from exc
        except Exception:
            if capture_kid:
                from pga.knowledge import distill
                distill.fail(u.id, capture_kid, "本次回答中断，尚未完成知识整理。")
            raise

    @app.post("/v1/users/{user_id}/agents/translate")
    def agents_translate(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Replies already on screen, into your language: what the live translation does, after the fact — turning
        译 on translates the answers that came before it too. Long ones go a few paragraphs at a time."""
        from pga.agents.routing import _live_translator, _reader_lang
        u = user_or_404(rt, user_id)
        texts = [str(t or "") for t in (body.get("texts") or [])][:20]
        if not texts:
            return {"texts": []}
        if sum(len(t) for t in texts) > 150_000:
            raise HTTPException(422, "too much text to translate at once")
        tr = _live_translator(rt, str(body.get("lang") or _reader_lang(u)))

        def one(text: str) -> str:
            if not text.strip():
                return text
            parts, cur = [], ""
            for para in text.split("\n\n"):                  # keep each call small enough for the model's reply
                if cur and len(cur) + len(para) > 3000:
                    parts.append(cur)
                    cur = ""
                cur += ("\n\n" if cur else "") + para
            parts.append(cur)
            try:
                return "\n\n".join(tr(p) if p.strip() else p for p in parts)
            except Exception as exc:  # noqa: BLE001 - the original stays on screen
                log.info("translating a reply failed: %s", exc)
                return text

        with rt.billing(user_ctx(u)):
            return {"texts": [one(t) for t in texts]}

    @app.get("/v1/users/{user_id}/agents/runs")
    def agents_runs(user_id: uuid.UUID, limit: int = Query(20, le=100), rt: Runtime = Depends(get_rt)):
        from pga.agents import AgentPool
        user_or_404(rt, user_id)
        return AgentPool(rt).history(user_id, limit)

    def _agent_sources(rt: Runtime, name: str) -> tuple[tuple[str, ...], str | None, str]:
        """Which past histories belong to this pool agent: its own app's (by adapter), or a vendor's imports."""
        from pga.agents import pool as ap
        from pga.hub.service import AGENT_SOURCES
        p = ap.AgentPool(rt)
        if name not in p.adapters:
            raise HTTPException(404, "unknown agent")
        t = p.adapters[name].type
        conns = tuple(p.cfg["agents"][name].get("history_from") or AGENT_SOURCES.get(t, ()))
        vendor = "deepseek" if t == "llm" and "deepseek" in name else None
        return conns, vendor, t

    def project_out(p) -> dict:
        return {"id": str(p.id), "name": p.name, "path": p.path, "notes": p.notes, "full_access": p.full_access,
                "aim_id": str(p.aim_id) if p.aim_id else None, "aim": p.aim.text if p.aim is not None else None,
                "created_at": p.created_at.isoformat(), "last_used_at": p.last_used_at.isoformat() if p.last_used_at else None}

    @app.get("/v1/users/{user_id}/projects")
    def projects_list(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Your projects: folders agents may work in, chosen per conversation, with any agent."""
        from pga.projects import Projects
        user_or_404(rt, user_id)
        return [project_out(p) for p in Projects(rt.session).list(user_id)]

    @app.post("/v1/users/{user_id}/projects", status_code=201)
    def projects_create(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga.projects import ProjectError, Projects
        u = user_or_404(rt, user_id)
        if (u.preferences or {}).get("demo"):
            raise HTTPException(403, "a demo account cannot open folders on this machine")
        try:
            return project_out(Projects(rt.session).create(user_id, path=str(body.get("path") or ""), name=str(body.get("name") or ""),
                                                           notes=str(body.get("notes") or ""), full_access=bool(body.get("full_access")),
                                                           aim_id=body.get("aim_id")))
        except ProjectError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.patch("/v1/users/{user_id}/projects/{pid}")
    def projects_update(user_id: uuid.UUID, pid: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga.projects import ProjectError, Projects
        user_or_404(rt, user_id)
        try:
            ps = Projects(rt.session)
            extra = {"aim_id": body.get("aim_id"), "user_id": user_id} if "aim_id" in body else {}
            return project_out(ps.update(ps.get(user_id, pid), name=body.get("name"), notes=body.get("notes"),
                                         full_access=body.get("full_access") if "full_access" in body else None, **extra))
        except ProjectError as exc:
            raise HTTPException(422 if "抱负" in str(exc) else 404, str(exc)) from exc

    @app.delete("/v1/users/{user_id}/projects/{pid}", status_code=204)
    def projects_delete(user_id: uuid.UUID, pid: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Forget a project (the folder itself is untouched)."""
        from pga.projects import ProjectError, Projects
        user_or_404(rt, user_id)
        try:
            ps = Projects(rt.session)
            ps.delete(ps.get(user_id, pid))
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/v1/users/{user_id}/projects/{pid}/tree")
    def projects_tree(user_id: uuid.UUID, pid: uuid.UUID, path: str = "", rt: Runtime = Depends(get_rt)):
        """One level of the folder, for the folder tree (read-only)."""
        from pga.projects import ProjectError, Projects, list_dir
        user_or_404(rt, user_id)
        try:
            return list_dir(Projects(rt.session).get(user_id, pid), path)
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/v1/users/{user_id}/projects/{pid}/file")
    def projects_file(user_id: uuid.UUID, pid: uuid.UUID, path: str, rt: Runtime = Depends(get_rt)):
        """A file in the folder, as text (read-only; large or binary files are described, not sent)."""
        from pga.projects import ProjectError, Projects, read_file
        user_or_404(rt, user_id)
        try:
            return read_file(Projects(rt.session).get(user_id, pid), path)
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/v1/users/{user_id}/projects/{pid}/activity")
    def projects_activity(user_id: uuid.UUID, pid: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Which agents worked in this project and what they changed, newest first."""
        from pga.projects import ProjectError, Projects
        user_or_404(rt, user_id)
        try:
            ps = Projects(rt.session)
            return ps.activity(ps.get(user_id, pid))
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/v1/users/{user_id}/agents/past-counts")
    def agents_past_counts(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """How many past conversations each pool agent had in its own app (for the dust around its planet)."""
        from pga.agents import pool as ap
        user_or_404(rt, user_id)
        by = rt.hub.counts(user_id)
        out = {}
        for name in ap.AgentPool(rt).adapters:
            conns, vendor, _t = _agent_sources(rt, name)
            hits = [v for k, v in by.items() if k.split("|")[0] in conns or (vendor and k.split("|")[1] == vendor)]
            if hits:
                out[name] = {"count": sum(h["count"] for h in hits), "recent": sum(h["recent"] for h in hits),
                             "last": max((h["last"] for h in hits if h["last"]), default=None)}
        return out

    @app.get("/v1/users/{user_id}/agents/{name}/past")
    def agents_past(user_id: uuid.UUID, name: str, limit: int = Query(120, le=500), rt: Runtime = Depends(get_rt)):
        """This agent's conversations in its own app (Codex, Claude Code, Hermes, WorkBuddy…), newest first."""
        user_or_404(rt, user_id)
        conns, vendor, _t = _agent_sources(rt, name)
        return rt.hub.timeline(user_id, limit=limit, connectors=conns, vendor=vendor)

    @app.get("/v1/users/{user_id}/agents/{name}/past/{cid}")
    def agents_past_one(user_id: uuid.UUID, name: str, cid: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """One past conversation in full, read again from its own app (secrets redacted); excerpt if it is gone."""
        from pga.db.models import AgentConversation, LinkedAgent
        from pga.hub.connectors import full_turns
        user_or_404(rt, user_id)
        c = rt.session.get(AgentConversation, cid)
        a = rt.session.get(LinkedAgent, c.linked_agent_id) if c else None
        if c is None or a is None or a.user_id != user_id:
            raise HTTPException(404, "conversation not found")
        turns = full_turns(a.connector, c.external_id)
        return {"id": str(c.id), "agent": a.name, "connector": a.connector, "model": c.model, "title": c.title, "project": c.project,
                "at": (c.updated_at or c.started_at or c.created_at).isoformat(), "turns": turns, "excerpt": c.excerpt if not turns else "",
                "resumable": a.connector in ("codex", "claude_code", "codebuddy", "workbuddy")}

    @app.post("/v1/users/{user_id}/agents/{name}/past/{cid}/continue")
    def agents_past_continue(user_id: uuid.UUID, name: str, cid: uuid.UUID, body: dict | None = None, rt: Runtime = Depends(get_rt)):
        """Carry on a past conversation in PGA and keep it going there. Its session still here: Codex resumes the very
        thread, Claude Code / CodeBuddy the very session, in the folder it was held in (where its cache is). Gone, or
        another app: the first answer reads its summary (the line's, `body.line`) or else its whole text, and the
        conversation then keeps a session of its own."""
        import secrets as _secrets

        from pga.agents import links
        from pga.db.models import AgentConversation, LinkedAgent
        from pga.hub.connectors import full_turns, session_home
        from pga.hub.service import CONTINUE
        u = user_or_404(rt, user_id)
        conns, _vendor, _t = _agent_sources(rt, name)
        c = rt.session.get(AgentConversation, cid)
        a = rt.session.get(LinkedAgent, c.linked_agent_id) if c else None
        if c is None or a is None or a.user_id != user_id:
            raise HTTPException(404, "conversation not found")
        conversation = f"agent:{name}:past-{_secrets.token_hex(4)}"
        key = f"{user_id}:{conversation}"
        how = CONTINUE.get(a.connector) if a.connector in conns else None
        here, cwd = session_home(a.connector, c.external_id) if how else (False, None)
        if how and (here or a.connector not in ("claude_code", "codebuddy")):   # Codex / WorkBuddy look it up themselves
            links._put("threads" if how == "thread" else "sessions", f"{name}|{key}", c.external_id)
            if cwd and os.path.isdir(cwd):
                links._put("cwds", f"{name}|{key}", cwd)
            if here:
                return {"conversation": conversation, "resumes": how, "folder": cwd}
        line = str((body or {}).get("line") or "")[:120]
        meta = ((u.preferences or {}).get("timeline") or {}).get("lines", {}).get(line, {}) if line else {}
        summary = str(meta.get("summary") or "").strip()
        if not summary and meta.get("steps"):
            summary = "\n".join(f"- {x.get('title')}: {x.get('summary')}" + "".join(f"\n  - {y.get('title')}: {y.get('summary')}" for y in x.get("children") or [])
                                for x in meta["steps"])
        if summary:
            seed, mode = f"<earlier_conversation title=\"{c.title[:120]}\" kind=\"summary\">\n{summary[:20000]}\n</earlier_conversation>", "summary"
        else:
            turns = full_turns(a.connector, c.external_id)
            text = "\n\n".join(f"{'User' if t['role'] == 'user' else 'Assistant'}: {t['text']}" for t in turns if t.get("role") in ("user", "agent", "assistant"))
            text = text or c.excerpt or ""
            if len(text) > 300_000:                        # the newest part, whole; the agent is told the start is cut
                text = "[… the start of the conversation is cut]\n" + text[-300_000:]
            seed, mode = (f"<earlier_conversation title=\"{c.title[:120]}\" kind=\"full\">\n{text}\n</earlier_conversation>", "full") if text else (None, "none")
        if seed:
            links._put("seeds", key, "This chat carries on an earlier conversation the user had in another app. It is below; "
                                     "pick up from where it ended.\n" + seed)
        return {"conversation": conversation, "resumes": how if how and a.connector not in ("claude_code", "codebuddy") else mode}

    @app.get("/v1/users/{user_id}/agents/conversations")
    def agents_conversations(user_id: uuid.UUID, card: str = Query(..., pattern=r"^((agent|cat):[A-Za-z0-9_-]{1,40}|team:[0-9a-f-]{36}:[a-z]{2,16})$"),
                             limit: int = Query(40, le=100), rt: Runtime = Depends(get_rt)):
        """Past conversations on one card (an agent, or a kind of work), newest first."""
        from pga.agents import history
        user_or_404(rt, user_id)
        return history.conversations(rt.session, user_id, card, limit)

    @app.get("/v1/users/{user_id}/agents/conversation")
    def agents_conversation(user_id: uuid.UUID, id: str = Query(..., max_length=120), rt: Runtime = Depends(get_rt)):
        """One past conversation, message by message."""
        from pga.agents import history
        user_or_404(rt, user_id)
        return {"id": id, "messages": history.messages(rt.session, user_id, id)}

    # ---------------------------------------------------------------- an aim's team and your corrections (teams.py)

    def aim_or_404(rt: Runtime, aim_id: uuid.UUID):
        from pga.db.models import Aim
        a = rt.session.get(Aim, aim_id)
        if a is None:
            raise HTTPException(404, "aim not found")
        return a

    def team_view(rt: Runtime, aim) -> dict:
        from pga.teams import ORDER, ROLES, TeamService
        ts = TeamService(rt)
        notes = ts.notes(aim, 80)
        return {"aim_id": str(aim.id), "auto": bool((aim.team or {}).get("auto")), "roster": ts.roster(aim),
                "roles": {r: {"label": ROLES[r]["label"], "does": ROLES[r]["en"]} for r in ORDER},
                "agents": sorted(ts.pool.adapters),
                "notes": [{"id": str(n.id), "kind": n.kind, "role": n.role, "agent": n.agent, "text": n.text, "status": n.status,
                           "data": n.data, "round_id": str(n.round_id) if n.round_id else None, "at": n.created_at.isoformat()} for n in notes],
                "running": [j.kind for j in rt.session.scalars(select(Job).where(
                    Job.kind.in_(["team.round", "aim.revise"]), Job.user_id == aim.user_id,
                    Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]))) if (j.payload or {}).get("aim_id") == str(aim.id)]}

    @app.get("/v1/aims/{aim_id}/team")
    def aim_team(aim_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """The aim's team (who plays which role), its board (corrections, plans, work, reviews, reports)."""
        return team_view(rt, aim_or_404(rt, aim_id))

    @app.put("/v1/aims/{aim_id}/team")
    def aim_team_set(aim_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Pin a role to an agent ({"role", "agent"}; agent null = automatic), or let the team meet on its own ({"auto"})."""
        from pga.teams import TeamError, TeamService
        aim = aim_or_404(rt, aim_id)
        if "auto" in body:
            aim.team = {**(aim.team or {}), "auto": bool(body["auto"])}
        if body.get("role"):
            try:
                TeamService(rt).set_member(aim, str(body["role"]), body.get("agent") or None)
            except TeamError as exc:
                raise HTTPException(422, str(exc)) from exc
        rt.session.flush()
        return team_view(rt, aim)

    @app.post("/v1/aims/{aim_id}/team/round", status_code=202)
    def aim_team_round(aim_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Hold a round now: the lead plans, the members work, the reviewer reviews, the lead reports."""
        aim = aim_or_404(rt, aim_id)
        job = rt.workflow.enqueue("team.round", user_id=aim.user_id, payload={"aim_id": str(aim.id)}, dedupe_key=f"team:{aim.id}",
                                  priority=60, created_by=Origin.USER)
        return job_out(job)

    @app.post("/v1/aims/{aim_id}/corrections", status_code=201)
    def aim_correct(aim_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Your own idea or correction to the aim: it counts at once; the lead then works out what should change."""
        from pga.teams import TeamError, TeamService
        aim = aim_or_404(rt, aim_id)
        u = user_or_404(rt, aim.user_id)
        text = str(body.get("text") or "").strip()[:4000]
        try:
            note = TeamService(rt).add_correction(aim, text, canonical(rt, u, text)[0] if text else "")
        except TeamError as exc:
            raise HTTPException(422, str(exc)) from exc
        rt.workflow.enqueue("aim.revise", user_id=aim.user_id, payload={"note_id": str(note.id), "aim_id": str(aim.id)}, priority=55,
                            created_by=Origin.USER)
        relayer(rt, u, f"aim:{aim.id}")
        return team_view(rt, aim)

    @app.post("/v1/aims/{aim_id}/corrections/{note_id}/apply")
    def aim_correct_apply(aim_id: uuid.UUID, note_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Apply one change the lead proposed for a correction (pause, resume, complete, a new responsibility) — as you."""
        from pga.db.models import AimNote
        from pga.teams import TeamError, TeamService
        aim = aim_or_404(rt, aim_id)
        note = rt.session.get(AimNote, note_id)
        if note is None or note.aim_id != aim.id:
            raise HTTPException(404, "correction not found")
        try:
            TeamService(rt).apply_proposal(aim, note, int(body.get("index", -1)))
        except (TeamError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return team_view(rt, aim)

    # ---------------------------------------------------------------- perpetual tasks (永续任务)

    def perpetual_view(rt: Runtime, aim) -> dict:
        from pga.db.models import AimNote, PerpetualTask
        from pga.perpetual import Perpetual
        t = rt.session.scalar(select(PerpetualTask).where(PerpetualTask.aim_id == aim.id))
        if t is None:
            return {"task": None}
        eng = Perpetual(rt)
        notes = list(rt.session.scalars(select(AimNote).where(AimNote.aim_id == aim.id, AimNote.kind.in_(
            ["question", "answer", "insight", "evolve", "reflect"])).order_by(AimNote.created_at.desc()).limit(120)))
        note = lambda n: {"id": str(n.id), "kind": n.kind, "status": n.status, "text": n.text, "role": n.role, "agent": n.agent,  # noqa: E731
                          "data": n.data or {}, "at": n.created_at.isoformat()}
        return {"task": eng.out(t), "questions": [note(n) for n in notes if n.kind == "question"],
                "findings": [note(n) for n in notes if n.kind != "question"][:40]}

    @app.get("/v1/users/{user_id}/perpetual")
    def perpetual_list(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga.db.models import PerpetualTask
        from pga.perpetual import Perpetual
        user_or_404(rt, user_id)
        eng = Perpetual(rt)
        return [eng.out(t) for t in rt.session.scalars(select(PerpetualTask).where(PerpetualTask.user_id == user_id)
                                                        .order_by(PerpetualTask.created_at))]

    @app.get("/v1/aims/{aim_id}/perpetual")
    def perpetual_get(aim_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """The aim as a perpetual task: what it is doing now, its pressure, rest and quota, its questions and findings."""
        return perpetual_view(rt, aim_or_404(rt, aim_id))

    @app.post("/v1/aims/{aim_id}/perpetual", status_code=201)
    def perpetual_start(aim_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Make the aim a perpetual task (or restart it): its team works on it without stopping, paced by pressure."""
        from pga.perpetual import Perpetual
        from pga.projects import ProjectError, Projects
        aim = aim_or_404(rt, aim_id)
        u = user_or_404(rt, aim.user_id)
        if (u.preferences or {}).get("demo"):
            raise HTTPException(403, "a demo account cannot run perpetual tasks")
        proj = None
        if body.get("project_id"):
            try:
                proj = Projects(rt.session).get(u.id, uuid.UUID(str(body["project_id"])))
            except (ProjectError, ValueError) as exc:
                raise HTTPException(404, str(exc)) from exc
        Perpetual(rt).create(u, aim, proj, settings=body.get("settings") or {})
        return perpetual_view(rt, aim)

    @app.patch("/v1/aims/{aim_id}/perpetual")
    def perpetual_patch(aim_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Pause, resume or stop it; change its settings (rest share, quota reserve, whether it may evolve code)."""
        from pga.db.models import PerpetualTask
        from pga.perpetual import DEFAULTS, Perpetual
        aim = aim_or_404(rt, aim_id)
        t = rt.session.scalar(select(PerpetualTask).where(PerpetualTask.aim_id == aim.id))
        if t is None:
            raise HTTPException(404, "this aim is not a perpetual task")
        eng = Perpetual(rt)
        if body.get("project_id"):                            # the folder it works in (chosen from the motivation's dropdown)
            from pga.projects import ProjectError, Projects
            try:
                proj = Projects(rt.session).get(aim.user_id, uuid.UUID(str(body["project_id"])))
            except (ProjectError, ValueError) as exc:
                raise HTTPException(404, str(exc)) from exc
            if proj.aim_id not in (None, aim.id):
                raise HTTPException(409, "这个文件夹属于另一个抱负")
            proj.aim_id, t.project_id = aim.id, proj.id
        if body.get("status"):
            try:
                eng.set_status(t, str(body["status"]))
            except ValueError as exc:
                raise HTTPException(422, "status is running, paused or stopped") from exc
        if isinstance(body.get("settings"), dict):
            new = {k: v for k, v in body["settings"].items() if k in DEFAULTS}
            if "max_rest_ratio" in new:
                new["max_rest_ratio"] = max(0.0, min(0.1, float(new["max_rest_ratio"])))     # never more than 10%
            if "reserve" in new:
                new["reserve"] = max(0.0, min(0.9, float(new["reserve"])))
            if "autonomy" in new:
                from pga.perpetual import AUTONOMY
                if new["autonomy"] not in AUTONOMY:
                    raise HTTPException(422, f"autonomy is one of {list(AUTONOMY)}")
                t.next_at = utcnow()                      # a new level takes effect at the next step
            if "alloc" in new:                                # your allocation weights: merged, then kept within bounds
                from pga.allocation import clean
                old = (t.settings or {}).get("alloc") or {}
                inc = new["alloc"] if isinstance(new["alloc"], dict) else {}
                new["alloc"] = clean({**old, **inc, "prefs": {**(old.get("prefs") or {}), **(inc.get("prefs") or {})}})
            if "samples" in new:
                new["samples"] = max(1, min(5, int(new["samples"])))
            if "perturb" in new:
                new["perturb"] = max(0.0, min(1.0, float(new["perturb"])))
            if "checkpoint_every" in new:
                new["checkpoint_every"] = max(1, min(50, int(new["checkpoint_every"])))
            t.settings = {**(t.settings or {}), **new}
        rt.session.flush()
        return perpetual_view(rt, aim)

    # ---------------------------------------------------------------- the thought tree (思考树)

    def tree_node_or_404(rt, node_id: uuid.UUID):
        from pga.db.models import ThoughtNode
        n = rt.session.get(ThoughtNode, node_id)
        if n is None:
            raise HTTPException(404, "node not found")
        return n

    @app.get("/v1/aims/{aim_id}/tree")
    def tree_view(aim_id: uuid.UUID, lang: str = "", rt: Runtime = Depends(get_rt)):
        """A motivation's thought tree: its dialogue cut into nodes, with branches, twigs (samples) and buds (ideas).
        `lang=en`: the English pages (translated once, cached)."""
        from pga.i18n import localize_tree
        from pga.tree import ThoughtTree
        return localize_tree(rt, ThoughtTree(rt).out(aim_or_404(rt, aim_id)), lang)

    @app.post("/v1/aims/{aim_id}/tree/curate", status_code=202)
    def tree_curate(aim_id: uuid.UUID, body: dict | None = None, rt: Runtime = Depends(get_rt)):
        """Grow the tree now: the curator places the pending dialogue, in the background."""
        from pga.tree import ThoughtTree
        aim = aim_or_404(rt, aim_id)
        windows = max(1, min(30, int((body or {}).get("windows") or 20)))
        rt.workflow.enqueue("tree.curate", user_id=aim.user_id, payload={"aim": str(aim.id), "windows": windows},
                            dedupe_key=f"tree:{aim.id}", priority=60, created_by=Origin.USER)
        return {"queued": True, "pending": ThoughtTree(rt).pending_count(aim)}

    @app.get("/v1/thought-nodes/{node_id}")
    def tree_node(node_id: uuid.UUID, full: bool = False, lang: str = "", rt: Runtime = Depends(get_rt)):
        """One node: its line of thought, the turns in it (with every sample), and the code meanwhile.
        `full`: every turn, uncut (the tree page); otherwise the latest 80, each cut at 4000 characters."""
        from pga.i18n import localize_node
        from pga.tree import ThoughtTree, node_out
        n = tree_node_or_404(rt, node_id)
        tree = ThoughtTree(rt)
        notes = tree.notes_of(n)
        shown = notes if full else notes[-80:]
        nodes = tree.nodes(tree.root_of(n))
        return {**node_out(n, full=True), "path": [{"id": str(x.id), "title": x.title} for x in tree.path(n)],
                "children": [{"id": str(x.id), "title": x.title, "kind": x.kind} for x in nodes if x.parent_id == n.id],
                "notes": [{"id": str(x.id), "kind": x.kind, "agent": x.agent, "role": x.role, "status": x.status,
                           "at": x.created_at.isoformat(), "text": x.text if full else x.text[:4000], "data": x.data or {}} for x in shown],
                "hidden": len(notes) - len(shown)} if not lang.startswith("en") else localize_node(rt, {
                **node_out(n, full=True), "path": [{"id": str(x.id), "title": x.title} for x in tree.path(n)],
                "children": [{"id": str(x.id), "title": x.title, "kind": x.kind} for x in nodes if x.parent_id == n.id],
                "notes": [{"id": str(x.id), "kind": x.kind, "agent": x.agent, "role": x.role, "status": x.status,
                           "at": x.created_at.isoformat(), "text": x.text if full else x.text[:4000], "data": x.data or {}} for x in shown],
                "hidden": len(notes) - len(shown)}, lang)

    @app.post("/v1/thought-nodes/{node_id}/continue")
    def tree_continue(node_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Continue from this node (or one of its buds): your question and the agent's answer grow a branch of yours."""
        from pga.agents.routing import AgentRouter
        from pga.db.models import Aim
        from pga.tree import ThoughtTree, node_out
        n = tree_node_or_404(rt, node_id)
        text = str(body.get("text") or "").strip()
        if not text:
            raise HTTPException(422, "text is needed")
        tree = ThoughtTree(rt)
        aim = tree.root_of(n)
        u = user_or_404(rt, aim.user_id)
        branch = tree.branch_for(n, text, bud=str(body.get("bud") or "") or None, branch=bool(body.get("branch")))
        refs = [str(x) for x in (body.get("refs") or []) if x][:8]
        start = branch if branch.note_ids else n
        context, tail = tree.context_for(start), tree.tail_for(start, text, refs)
        acc = access_for(u, f"tree:{n.aim_id or 'you'}", body)           # one setting per tree
        try:
            with rt.billing(user_ctx(u)):
                reply = AgentRouter(rt).ask(u, text[:20000], agent=str(body.get("agent") or "auto"), context=context,
                                            category="serious" if str(body.get("agent") or "auto") == "auto" else None,
                                            conversation=f"node:{branch.id}", project=None, tail=tail or None,
                                            access=acc["access"], folder=acc["folder"] or None, mcp=acc["mcp"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        tree.record(branch, aim, text, reply)
        if body.get("focus"):
            from pga.tree import TreeError
            try:
                tree.focus(aim, branch)
            except TreeError:
                pass
        return {"node": node_out(branch), "reply": {k: reply.get(k) for k in ("agent", "text", "error", "model")}}

    @app.get("/v1/thought-nodes/{node_id}/context")
    def tree_node_context(node_id: uuid.UUID, q: str = Query("", max_length=4000), refs: str = Query("", max_length=2000),
                          rt: Runtime = Depends(get_rt)):
        """What an agent would read if you sent `q` from this node now: the opening (the same for every branch started
        here, so it can come from the provider's cache) and what goes after your message. In a running branch of yours
        the agent already has the opening and hears only your message and what follows it."""
        from pga.tree import ThoughtTree
        n = tree_node_or_404(rt, node_id)
        tree = ThoughtTree(rt)
        warm = n.kind == "user" and bool(n.note_ids)
        opening = tree.context_for(n)
        tail = tree.tail_for(n, q, [x for x in refs.split(",") if x][:8]) if q.strip() or refs else ""
        est = lambda t: round(len(re.sub(r"[\u3400-\u9fff]", "", t)) / 4 + len(re.findall(r"[\u3400-\u9fff]", t)) * .8)
        return {"opening": opening, "tail": tail, "opening_tokens": est(opening), "tail_tokens": est(tail), "continues": warm,
                "related": [{"id": str(x.id), "title": x.title} for x in (tree.related(n, q) if q.strip() else [])]}

    def tree_err(exc) -> HTTPException:
        return HTTPException(409, str(exc))

    @app.patch("/v1/thought-nodes/{node_id}")
    def tree_node_update(node_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Rename, rewrite, hide / show or move a node (parent_id null: onto the root)."""
        from pga.tree import ThoughtTree, TreeError, node_out
        n = tree_node_or_404(rt, node_id)
        parent = "keep"
        if "parent_id" in body:
            parent = tree_node_or_404(rt, uuid.UUID(str(body["parent_id"]))) if body["parent_id"] else None
        try:
            return node_out(ThoughtTree(rt).update(n, title=body.get("title"), summary=body.get("summary"),
                                                   key_thoughts=body.get("key_thoughts") if isinstance(body.get("key_thoughts"), list) else None,
                                                   hidden=body.get("hidden") if "hidden" in body else None, parent=parent,
                                                   pos=body["pos"] if "pos" in body and (body["pos"] is None or isinstance(body["pos"], dict)) else "keep"))
        except (TreeError, ValueError, TypeError) as exc:
            raise tree_err(exc) if isinstance(exc, TreeError) else HTTPException(422, str(exc)) from exc

    @app.post("/v1/thought-nodes/{node_id}/links")
    def tree_node_link(node_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Link two nodes (dragged one onto the other)."""
        from pga.tree import ThoughtTree, TreeError, node_out
        try:
            other = tree_node_or_404(rt, uuid.UUID(str(body.get("to"))))
            return node_out(ThoughtTree(rt).link(tree_node_or_404(rt, node_id), other))
        except ValueError as exc:
            raise HTTPException(422, "to: a node id") from exc
        except TreeError as exc:
            raise tree_err(exc) from exc

    @app.delete("/v1/thought-nodes/{node_id}/links/{other_id}", status_code=204)
    def tree_node_unlink(node_id: uuid.UUID, other_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Cut a link (the scissors)."""
        from pga.tree import ThoughtTree
        ThoughtTree(rt).unlink(tree_node_or_404(rt, node_id), tree_node_or_404(rt, other_id))

    @app.post("/v1/thought-nodes/{node_id}/merge")
    def tree_node_merge(node_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Fold a node into its parent (cut too fine)."""
        from pga.tree import ThoughtTree, TreeError, node_out
        try:
            return node_out(ThoughtTree(rt).merge_up(tree_node_or_404(rt, node_id)))
        except TreeError as exc:
            raise tree_err(exc) from exc

    @app.delete("/v1/thought-nodes/{node_id}", status_code=204)
    def tree_node_delete(node_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga.tree import ThoughtTree, TreeError
        try:
            ThoughtTree(rt).delete(tree_node_or_404(rt, node_id))
        except TreeError as exc:
            raise tree_err(exc) from exc

    @app.post("/v1/thought-nodes/{node_id}/branch", status_code=201)
    def tree_node_branch(node_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Open an empty branch from here: a direction to think along, continued later."""
        from pga.tree import ThoughtTree, node_out
        title = str(body.get("title") or "").strip()
        if not title:
            raise HTTPException(422, "a branch needs a direction (title)")
        return node_out(ThoughtTree(rt).new_branch(tree_node_or_404(rt, node_id), title))

    @app.post("/v1/thought-nodes/{node_id}/distill")
    def tree_node_distill(node_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Distill this line of thought (the node and what grew from it) into a dataset other trees can use."""
        from pga.db.models import Aim
        from pga.tree import ThoughtTree
        n = tree_node_or_404(rt, node_id)
        u = user_or_404(rt, n.user_id)
        with rt.billing(user_ctx(u)):
            b, out = ThoughtTree(rt).distill(u, n)
        return {"dataset": body_out(b), "status": out.status, "words": out.words, "note": out.note}

    @app.get("/v1/thought-nodes/{node_id}/markdown", include_in_schema=False)
    def tree_node_markdown(node_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from fastapi.responses import Response
        from pga.tree import ThoughtTree
        n = tree_node_or_404(rt, node_id)
        name = urllib.parse.quote(f"{n.title[:40]}.md")
        return Response(ThoughtTree(rt).markdown(n), media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f"inline; filename*=UTF-8''{name}"})

    @app.post("/v1/thought-nodes/{node_id}/exchange")
    def tree_node_exchange(node_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Two branches talk: an agent reads both lines of thought and writes what each can take from the other."""
        from pga.db.models import Aim
        from pga.tree import ThoughtTree, TreeError, node_out
        n = tree_node_or_404(rt, node_id)
        other = tree_node_or_404(rt, uuid.UUID(str(body.get("with") or "")))
        if other.user_id != n.user_id:
            raise HTTPException(404, "node not found")
        u = user_or_404(rt, n.user_id)
        try:
            with rt.billing(user_ctx(u)):
                x, reply = ThoughtTree(rt).exchange(u, n, other, str(body.get("text") or ""), str(body.get("agent") or "auto"))
        except TreeError as exc:
            raise tree_err(exc) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"node": node_out(x), "reply": {k: reply.get(k) for k in ("agent", "text", "error", "model")}}

    @app.post("/v1/aims/{aim_id}/references", status_code=201)
    def tree_reference(aim_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Let this tree refer to a dataset (from another tree, or a shared one): every round reads its summary."""
        aim = aim_or_404(rt, aim_id)
        try:
            br = BodyService(rt).bridge(aim.user_id, f"aim:{aim.id}", f"k:{body.get('body_id')}", kind="references")
        except BodyError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"id": str(br.id)}

    @app.delete("/v1/aims/{aim_id}/references/{body_id}", status_code=204)
    def tree_unreference(aim_id: uuid.UUID, body_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga.db.models import Bridge
        aim = aim_or_404(rt, aim_id)
        a, b = sorted((f"aim:{aim.id}", f"k:{body_id}"))
        br = rt.session.scalar(select(Bridge).where(Bridge.user_id == aim.user_id, Bridge.a_ref == a, Bridge.b_ref == b))
        if br is not None:
            rt.session.delete(br)

    @app.post("/v1/aims/{aim_id}/tree/rewrite", status_code=202)
    def tree_rewrite(aim_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Rewrite the hard-to-read summaries of this tree (in the background)."""
        aim = aim_or_404(rt, aim_id)
        rt.workflow.enqueue("tree.rewrite", user_id=aim.user_id, payload={"aim": str(aim.id)}, dedupe_key=f"tree-rewrite:{aim.id}",
                            priority=60, created_by=Origin.USER)
        return {"queued": True}

    @app.get("/v1/bodies/{body_id}/markdown", include_in_schema=False)
    def body_markdown(body_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from fastapi.responses import Response
        from pga.db.models import Body
        b = rt.session.get(Body, body_id)
        if b is None:
            raise HTTPException(404, "body not found")
        lv = rt.layers.rows([f"k:{b.id}"]).get(f"k:{b.id}", {})
        text = f"# {b.title}\n\n" + (f"> {lv[1].text}\n\n" if 1 in lv else "") + (f"{lv[2].text}\n\n---\n\n" if 2 in lv else "") + (b.description or "")
        name = urllib.parse.quote(f"{b.title[:40]}.md")
        return Response(text + "\n", media_type="text/markdown; charset=utf-8", headers={"Content-Disposition": f"inline; filename*=UTF-8''{name}"})

    @app.get("/v1/users/{user_id}/forest")
    def forest(user_id: uuid.UUID, lang: str = "", rt: Runtime = Depends(get_rt)):
        """森林: every motivation's tree (its shape, its pressure, whether it runs), the two models, the shared knowledge."""
        from pga.db.models import AimNote, Body, Bridge, PerpetualTask
        from pga.knowledge.datasets import Datasets
        from pga.perpetual import PHASE_ZH
        from pga.tree import ThoughtTree
        u = user_or_404(rt, user_id)
        Datasets(rt).ensure(u)
        tree = ThoughtTree(rt)
        trees = []
        for a in AimService(rt.session).list(u):
            t = rt.session.scalar(select(PerpetualTask).where(PerpetualTask.aim_id == a.id))
            nodes = tree.nodes(a.id)
            p = tree.project(a)
            for_you = int(rt.session.scalar(select(func.count()).select_from(AimNote).where(
                AimNote.aim_id == a.id, AimNote.kind == "question", AimNote.status == "for_you")) or 0)
            trees.append({"id": str(a.id), "text": a.text, "pending": tree.pending_count(a), "for_you": for_you,
                          "project": {"id": str(p.id), "name": p.name} if p else None,
                          "task": None if t is None else {"status": t.status, "phase_zh": PHASE_ZH.get(t.phase, t.phase),
                                                          "auto_idle": t.status == "running" and bool((t.settings or {}).get("_idle_since")),
                                                          "pressure": round(t.pressure, 3), "cycles": t.cycles},
                          "last_growth": max((n.last_at or n.created_at for n in nodes), default=None),
                          "nodes": [{"id": str(n.id), "parent": str(n.parent_id) if n.parent_id else None, "seq": n.seq, "kind": n.kind,
                                     "turns": (n.data or {}).get("turns", 0), "tip": bool((n.data or {}).get("tip")),
                                     "hidden": bool((n.data or {}).get("hidden")), "title": n.title,
                                     "sampled": (n.data or {}).get("sampled", 0), "samples": (n.data or {}).get("samples", 0)}
                                    for n in nodes]})
        users = {}
        for br in rt.session.scalars(select(Bridge).where(Bridge.user_id == u.id, Bridge.kind == "references")):
            for x, y in ((br.a_ref, br.b_ref), (br.b_ref, br.a_ref)):
                if x.startswith("k:") and y.startswith("aim:"):
                    users.setdefault(x[2:], []).append(y[4:])
        shared = []
        for b in rt.session.scalars(select(Body).where(Body.user_id == u.id).order_by(Body.created_at)):
            lv = rt.layers.rows([f"k:{b.id}"]).get(f"k:{b.id}", {})
            shared.append({"id": str(b.id), "title": b.title, "kind": b.kind, "system": b.system, "aim_id": str(b.aim_id) if b.aim_id else None,
                           "gist": lv[1].text if 1 in lv else None, "brief": lv[2].text if 2 in lv else None,
                           "compiled_at": b.compiled_at, "used_by": users.get(str(b.id), []),
                           **({"source": (b.data or {})["source"], "chars": (b.data or {}).get("chars"), "url": (b.data or {}).get("url")}
                              if (b.data or {}).get("source") in ("upload", "web", "note") else {})})
        from pga.tree import YouRoot
        you = YouRoot(u)
        ynodes = tree.nodes(you)
        mine = {"id": "you", "text": "Your conversations" if lang.startswith("en") else "你的对话", "scope": "user", "pending": tree.pending_count(you),
                "last_growth": max((n.last_at or n.created_at for n in ynodes), default=None),
                "nodes": [{"id": str(n.id), "parent": str(n.parent_id) if n.parent_id else None, "seq": n.seq, "kind": n.kind,
                           "turns": (n.data or {}).get("turns", 0), "tip": bool((n.data or {}).get("tip")), "hidden": bool((n.data or {}).get("hidden")),
                           "title": n.title, "sampled": 0, "samples": 0} for n in ynodes]}
        from pga.i18n import localize_forest
        personal = next((b for b in rt.session.scalars(select(Body).where(Body.user_id == u.id, Body.system == "user"))), None)
        dims = (personal.data or {}).get("dims_en" if lang.startswith("en") else "dims") if personal else None
        return localize_forest(rt, {"trees": trees, "you": mine, "knowledge": shared, "personal": dims}, lang)

    # your own conversations, as a tree of their own
    @app.get("/v1/users/{user_id}/tree")
    def tree_you(user_id: uuid.UUID, lang: str = "", rt: Runtime = Depends(get_rt)):
        from pga.i18n import localize_tree
        from pga.tree import ThoughtTree, YouRoot
        out = ThoughtTree(rt).out(YouRoot(user_or_404(rt, user_id)))
        if lang.startswith("en"):
            out["aim"]["text"] = "Your conversations"
        return localize_tree(rt, out, lang)

    @app.post("/v1/users/{user_id}/tree/curate", status_code=202)
    def tree_you_curate(user_id: uuid.UUID, body: dict | None = None, rt: Runtime = Depends(get_rt)):
        from pga.tree import ThoughtTree, YouRoot
        u = user_or_404(rt, user_id)
        windows = max(1, min(30, int((body or {}).get("windows") or 20)))
        rt.workflow.enqueue("tree.curate", user_id=u.id, payload={"you": str(u.id), "windows": windows},
                            dedupe_key=f"tree:you:{u.id}", priority=60, created_by=Origin.USER)
        return {"queued": True, "pending": ThoughtTree(rt).pending_count(YouRoot(u))}

    @app.post("/v1/users/{user_id}/tree/rewrite", status_code=202)
    def tree_you_rewrite(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        rt.workflow.enqueue("tree.rewrite", user_id=u.id, payload={"you": str(u.id)}, dedupe_key=f"tree-rewrite:you:{u.id}",
                            priority=60, created_by=Origin.USER)
        return {"queued": True}

    @app.post("/v1/aims/{aim_id}/tree/refresh")
    def tree_refresh(aim_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Recount every node (behaviour, code, twigs) — no model involved."""
        from pga.tree import ThoughtTree
        return {"nodes": ThoughtTree(rt).refresh(aim_or_404(rt, aim_id))}

    @app.get("/v1/users/{user_id}/usage/split")
    def usage_split(user_id: uuid.UUID, days: int = Query(3, ge=1, le=30), rt: Runtime = Depends(get_rt)):
        """Where the agents' tokens went: your own chats, or PGA's background work (tree, datasets, research), per agent;
        plus model totals and the conversations with the largest recorded input."""
        from datetime import timedelta

        from pga.agents import pool as ap
        from pga.db.models import AgentRun
        from pga.tree import usage_of
        from pga.model_usage import add_model_usage
        user_or_404(rt, user_id)
        since = utcnow() - timedelta(days=days)
        rows = rt.session.execute(select(AgentRun.agent, AgentRun.workflow, AgentRun.data, AgentRun.parent_id).where(
            AgentRun.user_id == user_id, AgentRun.adapter != "pool",
            AgentRun.started_at >= since, AgentRun.parent_id.isnot(None), AgentRun.data["usage"].isnot(None))).all()
        parents = {}
        pids = list({p for *_x, p in rows})
        if pids:
            parents = {r.id: r for r in rt.session.scalars(select(AgentRun).where(AgentRun.id.in_(pids), AgentRun.user_id == user_id))}
        per: dict = {}
        models: dict = {}
        convs: dict = {}
        for agent, wf, data, pid in rows:
            par = parents.get(pid)
            if par is None and wf == "ask":
                continue
            u = usage_of(data) or {}
            side = "yours" if wf == "ask" else "background"
            fallback = (par.data or {}).get("model") if par is not None and par.pattern == "single" and par.agent == agent else None
            add_model_usage(models, agent, data, side, fallback)
            g = per.setdefault(agent, {"yours": {"calls": 0, "input": 0, "output": 0}, "background": {"calls": 0, "input": 0, "output": 0}})
            g[side]["calls"] += 1
            g[side]["input"] += u.get("input", 0)
            g[side]["output"] += u.get("output", 0)
            if side == "yours" and par is not None:
                k = str((par.data or {}).get("conversation") or "")
                c = convs.setdefault(k, {"key": k, "agent": agent, "calls": 0, "input": 0, "title": " ".join((par.prompt or "").split())[:60]})
                c["calls"] += 1
                c["input"] += u.get("input", 0)
        r = ap.load()["routing"]
        return {"days": days, "agents": per, "models": sorted(models.values(), key=lambda m: -(m["yours"]["input"] + m["background"]["input"])),
                "updated_at": utcnow().isoformat(), "heavy": sorted(convs.values(), key=lambda c: -c["input"])[:5],
                "long_tasks": bool(r.get("long_tasks")), "keep_for_me": r.get("keep_for_me") or []}

    @app.put("/v1/agents/background")
    def agents_background(body: dict, rt: Runtime = Depends(get_rt)):
        """Whether PGA's own background work may use agents at all, and which agent kinds it leaves for you."""
        from pga.agents import pool as ap
        cfg = ap.load()
        if "long_tasks" in body:
            cfg["routing"]["long_tasks"] = bool(body["long_tasks"])
        if isinstance(body.get("keep_for_me"), list):
            cfg["routing"]["keep_for_me"] = [str(x)[:40] for x in body["keep_for_me"]][:20]
        try:
            ap.save(cfg)
        except ap.PoolError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"long_tasks": cfg["routing"]["long_tasks"], "keep_for_me": cfg["routing"].get("keep_for_me") or []}

    @app.get("/v1/users/{user_id}/cache")
    def cache_stats(user_id: uuid.UUID, days: int = Query(7, ge=1, le=90), rt: Runtime = Depends(get_rt)):
        """How much of what the agents read came from the providers' prompt caches, per agent, over the last days."""
        from datetime import timedelta

        from pga.db.models import AgentRun
        from pga.tree import cache_totals
        user_or_404(rt, user_id)
        since = utcnow() - timedelta(days=days)
        rows = rt.session.execute(select(AgentRun.agent, AgentRun.data).where(AgentRun.user_id == user_id, AgentRun.started_at >= since,
                                                                                AgentRun.data["usage"].isnot(None))).all()
        per: dict[str, list] = {}
        for agent, data in rows:
            per.setdefault(agent, []).append(data)
        return {"days": days, "all": cache_totals([d for _, d in rows]), "agents": {a: cache_totals(ds) for a, ds in sorted(per.items())}}

    @app.get("/v1/thought-nodes/{node_id}/behavior")
    def tree_node_behavior(node_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """行为树: who did what in this node — each agent, its runs (step, question, outcome), the actions in them."""
        from pga.tree import ThoughtTree
        return ThoughtTree(rt).behavior(tree_node_or_404(rt, node_id))

    @app.put("/v1/thought-nodes/{node_id}/refs")
    def tree_node_refs(node_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """The datasets this node refers to: continuing from it (or anything that grows from it) reads them."""
        from pga.tree import ThoughtTree, node_out
        return node_out(ThoughtTree(rt).set_refs(tree_node_or_404(rt, node_id), [str(x) for x in body.get("refs") or []]))

    @app.post("/v1/bodies/{body_id}/move")
    def body_move(body_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Move a dataset to another node (it becomes that line of thought's knowledge) or to another tree."""
        from pga.db.models import Body
        from pga.tree import ThoughtTree
        b = rt.session.get(Body, body_id)
        if b is None:
            raise HTTPException(404, "body not found")
        if b.system in ("user", "world"):
            raise HTTPException(409, "用户和世界模型属于所有的树，不能移动")
        node = tree_node_or_404(rt, uuid.UUID(str(body["node_id"]))) if body.get("node_id") else None
        aim = aim_or_404(rt, uuid.UUID(str(body["aim_id"]))) if body.get("aim_id") else None
        if node is None and aim is None:
            raise HTTPException(422, "move it to a node or a tree")
        if (node and node.user_id != b.user_id) or (aim and aim.user_id != b.user_id):
            raise HTTPException(404, "not found")
        return body_out(ThoughtTree(rt).move_dataset(b, node=node, aim=aim))

    # everyday short conversations: chats that do not belong to any tree
    @app.get("/v1/users/{user_id}/chats")
    def chats_list(user_id: uuid.UUID, limit: int = Query(80, le=300), archived: bool = False, rt: Runtime = Depends(get_rt)):
        """Your one-off conversations with agents, newest first (a conversation = the chats that share one key)."""
        from pga.db.models import AgentRun
        from pga.tree import _answer
        u = user_or_404(rt, user_id)
        gone = set((u.preferences or {}).get("archived_chats") or [])
        convs: dict[str, dict] = {}
        for r in rt.session.scalars(select(AgentRun).where(AgentRun.user_id == user_id, AgentRun.parent_id.is_(None),
                                                           AgentRun.workflow == "ask").order_by(AgentRun.started_at.desc()).limit(2000)):
            d = r.data or {}
            key = qa_pool.public_key(str(d.get("conversation") or f"run:{r.id}"))
            if key.startswith(("node:", "exchange:", "second:", "regen:", "multi:", "chat:pm-", "chat:mt-")) or d.get("node") or d.get("regen_of"):
                continue
            c = convs.setdefault(key, {"key": key, "agent": d.get("agent") or r.agent, "turns": 0, "last_at": r.started_at.isoformat(),
                                       "title": "", "last": ""})
            c["turns"] += 1
            c["title"] = " ".join((r.prompt or "").split())[:80] or c["title"]          # the first thing you said (oldest wins)
            if not c["last"]:
                c["last"] = " ".join(_answer(r.output).split())[:120]
        for r in rt.session.scalars(select(AgentRun).where(AgentRun.user_id == user_id,
                AgentRun.workflow == "reading").order_by(AgentRun.started_at.desc()).limit(2000)):
            key = f"chat:{r.id}"
            c = convs.setdefault(key, {"key": key, "agent": "reader", "turns": 0,
                                      "last_at": r.started_at.isoformat(), "last": ""})
            c["title"] = (r.data or {}).get("title") or "阅读资料"
            c["reading"] = True
            c["reading_info"] = {"key": key, **{name: (r.data or {}).get(name)
                                              for name in ("parent", "source", "title")}}
        titles = (u.preferences or {}).get("chat_titles") or {}
        from pga.chat_titles import pending as title_pending
        for c in convs.values():
            c["archived"] = c["key"] in gone
            if qa_pool.is_feed(c["key"]):
                c["title"] = qa_pool.FEED_TITLE
                c["title_pending"] = False
            else:
                c["title_pending"] = title_pending(u.id, c["key"])
                if titles.get(c["key"]):
                    c["title"] = titles[c["key"]]
        return [c for c in sorted(convs.values(), key=lambda c: c["last_at"], reverse=True) if archived or not c["archived"]][:limit]

    @app.post("/v1/users/{user_id}/chats/archive")
    def chats_archive(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Archive an everyday chat (it leaves the list; nothing is deleted), or bring it back."""
        from pga import recycle
        u = user_or_404(rt, user_id)
        key = str(body.get("key") or "")[:120]
        if not key:
            raise HTTPException(422, "key is needed")
        if body.get("archived", True):
            recycle.set_archived(u, key, True)
        else:
            from pga import consolidate
            consolidate.restored(rt, u, key)                 # put back after a tidy: it shows on the world tree again
            recycle.set_archived(u, key, False)              # put back after the rules archived it: they leave it alone
        return {"key": key, "archived": key in set(recycle.archived(u))}

    @app.post("/v1/users/{user_id}/chats/seen")
    def chats_seen(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """The stage saw these conversations' latest answers (finished, in front of you): their one-off tasks may go."""
        from pga import recycle
        u = user_or_404(rt, user_id)
        keys = [str(k)[:120] for k in (body.get("keys") or [])[:50] if isinstance(k, str)]
        if keys:
            recycle.seen(u, keys)
        return {"seen": keys}

    @app.post("/v1/users/{user_id}/chats/recycle")
    def chats_recycle(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """对话回收 (pga.recycle): archive the one-off conversations managers dispatched that are done and seen.
        `unread` / `visible`: what the stage shows as not looked at yet / in front of you. `dry`: only say what would go."""
        from pga import recycle
        u = user_or_404(rt, user_id)
        pick = lambda name: [str(k)[:120] for k in (body.get(name) or [])[:400] if isinstance(k, str)]
        xs = recycle.sweep(rt, u, unread=pick("unread"), visible=pick("visible"), dry=bool(body.get("dry")))
        return {"archived": [] if body.get("dry") else xs, "would": xs if body.get("dry") else [], "settings": recycle.cfg(u)}

    @app.post("/v1/users/{user_id}/chats/recycle/undo")
    def chats_recycle_undo(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Put back the last batch the rules archived."""
        from pga import recycle
        return {"restored": recycle.undo(user_or_404(rt, user_id))}

    @app.put("/v1/users/{user_id}/chats/recycle")
    def chats_recycle_settings(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Turn the rules on or off, or change their waits (grace_min, idle_h, backlog_d)."""
        from pga import recycle
        u = user_or_404(rt, user_id)
        c = recycle.cfg(u)
        if "enabled" in body:
            c["enabled"] = bool(body["enabled"])
        for k, lo, hi in (("grace_min", 0, 1440), ("idle_h", 1, 24 * 90), ("backlog_d", 1, 365)):
            if k in body:
                try:
                    c[k] = max(lo, min(hi, int(body[k])))
                except (TypeError, ValueError) as exc:
                    raise HTTPException(422, f"{k} must be a number") from exc
        u.preferences = {**(u.preferences or {}), "recycle": c}
        return c

    @app.get("/v1/users/{user_id}/chats/{key}/qa-count")
    def qa_count(user_id: uuid.UUID, key: str, rt: Runtime = Depends(get_rt)):
        from pga.db.models import AgentRun
        if not qa_pool.worker_prefix(key):
            raise HTTPException(404, "找不到这个对话总集")
        return rt.session.scalar(select(func.count()).select_from(AgentRun).where(
            AgentRun.user_id == user_id, AgentRun.workflow == "ask",
            AgentRun.parent_id.is_(None), func.coalesce(AgentRun.data['regen_of'].as_string(), '') == '', qa_pool.feed_filter(key)))

    @app.get("/v1/users/{user_id}/question-images/{step_id}/{index}")
    def question_image(user_id: uuid.UUID, step_id: uuid.UUID, index: int, rt: Runtime = Depends(get_rt)):
        from pga.db.models import AgentRun
        step = rt.session.get(AgentRun, step_id)
        if not step or step.user_id != user_id:
            raise HTTPException(404, "image not found")
        paths = ((step.data or {}).get("question_input") or {}).get("images", [])
        if not paths and step.parent_id:
            from pga.hub.steps import legacy_question_picture
            question = rt.session.get(AgentRun, step.parent_id)
            if question and question.user_id == user_id and question.workflow == "ask":
                picture = legacy_question_picture(step, question, index)
                if picture:
                    content, mime = picture
                    return Response(content, media_type=mime, headers={"Cache-Control": "private", "X-Content-Type-Options": "nosniff"})
        if not 0 <= index < len(paths):
            raise HTTPException(404, "image not found")
        path = Path(paths[index])
        if (path.parent.name != "uploads" or path.resolve() != path.absolute()
                or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".gif"} or not path.is_file()):
            raise HTTPException(404, "image not found")
        return FileResponse(path, headers={"Cache-Control": "private", "X-Content-Type-Options": "nosniff"})

    @app.get("/v1/users/{user_id}/chat-steps/{run_id}")
    def chat_steps(user_id: uuid.UUID, run_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        from pga.db.models import AgentRun
        user_or_404(rt, user_id)
        run = rt.session.get(AgentRun, run_id)
        if run is None or run.user_id != user_id:
            raise HTTPException(404, 'run not found')
        return run_steps(run) or {"steps": []}

    @app.get("/v1/users/{user_id}/chats/{key:path}")
    def chats_one(user_id: uuid.UUID, key: str, rt: Runtime = Depends(get_rt), limit: int | None = None, before: str | None = None):
        """One short conversation, turn by turn (each answer with its second opinion, if you asked for one); a branch
        also carries the turns it grew from."""
        from pga.chats import ChatError, branch_of, runs_of, page_of_runs
        from pga.tree import _answer
        u = user_or_404(rt, user_id)
        if limit is not None and not 1 <= limit <= 100:
            raise HTTPException(422, 'history limit must be between 1 and 100')
        pagination = None
        try:
            if limit is not None:
                runs, pagination = page_of_runs(rt, user_id, key, limit, before)
            else:
                runs = runs_of(rt, user_id, key, aggregate=True)
        except ChatError as exc:
            raise HTTPException(404, str(exc)) from exc
        from pga.db.models import AgentRun
        from pga.tree import parse_actions, usage_of
        kids: dict = {}
        if runs:
            for k in rt.session.scalars(select(AgentRun).where(AgentRun.parent_id.in_([r.id for r in runs])).order_by(AgentRun.started_at)):
                kids[k.parent_id] = k                                   # the step that answered (the last one)

        def how(r) -> dict:
            k = kids.get(r.id)
            kd = (k.data or {}) if k is not None else {}
            u = usage_of(kd) or {}
            raw_usage = kd.get("usage") or {}
            # Explicit last-call input is a measurement; aggregate usage is not.
            if isinstance(raw_usage, dict) and isinstance(raw_usage.get("last"), dict) and u:
                u["context"] = u["input"]
            win = ((kd.get("usage") or {}).get("modelContextWindow") if isinstance(kd.get("usage"), dict) else None)
            out = {"seconds": round(float(k.duration_s or 0), 1) if k is not None else None, "usage": u or None, "window": win,
                   "via": kd.get("via"), "continued": kd.get("continued"), "model": (r.data or {}).get("model"),
                   "effort": kd.get("effort") or (r.data or {}).get("effort"), "compaction": kd.get("compaction"),
                   "actions": parse_actions(kd.get("trace") or "")[:80]}
            if limit is not None and k is not None:
                out['detail_run'] = str(k.id)
            full = run_steps(k) if k is not None and limit is None else None
            if full:
                out["effort"] = full.get("effort") or out.get("effort")
                out.update(steps=full["steps"], src=full["src"], calls=(full.get("usage") or {}).get("calls"))
                context = (full.get("usage") or {}).get("context")
                if context and "context" not in u:
                    out["usage"] = {**u, "context": context}
            return out
        from pga.chats import current, fold, prompt_with_steering
        turns, alts = fold(runs)
        out = []

        def answer(a) -> dict:
            data = a.data or {}
            return {**{k: data[k] for k in ("composer_effort", "requested_effort") if k in data},
                    "agent": data.get("agent") or a.agent, "text": _answer(a.output) or "", "error": a.error, "run": str(a.id),
                    "at": (a.finished_at or a.started_at).isoformat(), "model": (a.data or {}).get("model"), "how": how(a),
                    "rating": ((a.data or {}).get("rating") or {}).get("value", 0), **({"multi": True} if (a.data or {}).get("multi") else {}),
                    **({"split_alt": True} if (a.data or {}).get("split_alt") else {})}
        from pga.hub.steps import legacy_picture_count
        pool_prefix = qa_pool.worker_prefix(key)
        for r in turns:
            source = {"thread": qa_pool.turn_thread(r.data["conversation"], r.id)} if pool_prefix else {}
            if pool_prefix and r.data.get("manager_task_id"):
                source["manager_task_id"] = r.data["manager_task_id"]
            step = kids.get(r.id)
            images = ((step.data or {}).get("question_input") or {}).get("images") if step else None
            image_count = len(images) if images else legacy_picture_count(step, r)
            out.append({**source, **({"manager_pictures": r.data["manager_pictures"]} if (r.data or {}).get("manager_pictures") else {}),
                        **({"question_images": [f"/v1/users/{user_id}/question-images/{step.id}/{i}"
                                                          for i in range(image_count)]} if image_count else {}),
                        **({"missing_images": True} if not image_count and (r.data or {}).get("images") else {}), "role": "user", "text": prompt_with_steering(r), "at": r.started_at.isoformat(), "run": str(r.id),
                        **({"reader_reference": r.data["reader_reference"], "reader_question": r.data.get("reader_question")} if (r.data or {}).get("reader_reference") else {}),
                        **({"note": True} if (r.data or {}).get("note") else {})})
            if (r.data or {}).get("note"):                       # your own note: no answer to show
                continue
            vs = [r, *alts.get(str(r.id), [])]
            cur = current(r, alts)
            out.append({**source, "role": "agent", **answer(cur), "run": str(r.id), "version": str(cur.id),
                        **({"result_unread": True} if (r.data or {}).get("result_unread") else {}),
                        "versions": [answer(v) for v in vs] if len(vs) > 1 else [],
                        **({"second": r.data["second"]} if (r.data or {}).get("second") else {}),
                        **({"council": {k: r.data["council"].get(k) for k in ("ranking", "review", "merged", "labels")}} if (r.data or {}).get("council") else {})})
        b = branch_of(u, key)
        from pga.chats import branch_context, branch_title
        ctx = branch_context(rt, u, b) if b and not before else []
        from pga.chats import children
        kids = [k for source_key in qa_pool.feed_keys(key) or (key,) for k in children(u, source_key) if not k["key"].startswith("second:")]
        # Older versions forked the worker from a feed action. Keep these existing
        # conversations discoverable at the original question on the execution rail.
        if pool_prefix:
            threads = {t["run"]: t["thread"] for t in out if t["role"] == "user"}
            titles = (u.preferences or {}).get("chat_titles") or {}
            for child, fork in ((u.preferences or {}).get("chat_branches") or {}).items():
                point = fork.get("question_run") or fork.get("upto")
                if point in threads and threads[point] == fork.get("from") and not fork.get("split_lane"):
                    kids.append({"key": child, "upto": point, "title": titles.get(child), "source_thread": fork["from"]})
        if kids:                                                   # their first message, as a name
            firsts = {}
            for k in kids:
                r0 = next(iter(runs_of(rt, user_id, k["key"])), None) if not k["title"] else None
                firsts[k["key"]] = k["title"] or (" ".join((r0.prompt or "").split())[:40] if r0 else "")
            kids = [{**k, "title": firsts[k["key"]]} for k in kids]
        from pga.consolidate import merges_of
        stored_members = next((r.data["consolidated"] for r in turns if (r.data or {}).get("consolidated")), [])
        merges = merges_of(rt, u, key, stored_members)
        from pga.worldtree import WorldTree, chat_node
        wt = WorldTree(rt)
        leaf = wt.leaf_of(u, key)
        bound = chat_node(u, key)
        bnode = wt.get(u, uuid.UUID(bound)) if bound else None
        anchor_n = leaf or bnode
        world = {"leaf": str(leaf.id) if leaf else None, "talks_to": bound,
                 "path": [{"id": str(x.id), "title": x.title, "kind": x.kind} for x in wt.path(anchor_n)] if anchor_n else []}
        from pga.dispatch import of as dispatch_of
        dispatches = [r.data["dispatch"] for r in runs if (r.data or {}).get("dispatch")] or dispatch_of(u, key)
        from pga import chat_titles, reading
        title = qa_pool.FEED_TITLE if qa_pool.is_feed(key) else ((u.preferences or {}).get("chat_titles") or {}).get(key)
        if (not title and getattr(rt.provider, "name", "") != "fake" and chat_titles.eligible(u, key)
                and runs and runs[-1].status == "SUCCEEDED" and not (runs[-1].data or {}).get("stopped") and runs[-1].output):
            chat_titles.schedule(factory(), make_runtime, u.id, key)
        return {"key": key, "turns": out, "pagination": pagination, **({"qa_count": pagination['total'] if pagination else len(runs)} if pool_prefix else {}), "branch": b, "context": ctx, **({"parent_title": branch_title(rt, u, b)} if b else {}), "title": title, "title_pending": chat_titles.pending(u.id, key), "children": kids, "merges": merges, "world": world,
                "reading": reading.public(reading.get(rt, u, key)),
                "dispatch": dispatches,
                "split": ((u.preferences or {}).get("chat_splits") or {}).get(key),
                "options": ((u.preferences or {}).get("chat_options") or {}).get(key),
                "system": ((u.preferences or {}).get("chat_system") or {}).get(key),
                "multi": ((u.preferences or {}).get("chat_multi") or {}).get(key) or []}

    @app.post("/v1/users/{user_id}/chats/regen")
    def chats_regen(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Another version of an answer (the turn keeps all its versions; you flip between them)."""
        from pga.chats import ChatError, regenerate
        u = user_or_404(rt, user_id)
        try:
            with rt.billing(user_ctx(u)):
                return regenerate(rt, u, uuid.UUID(str(body.get("run"))), str(body.get("agent") or "") or None)
        except (ChatError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/v1/users/{user_id}/chats/fold")
    def chats_fold(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Several agents answered one question at once: file the others under the first answer, as versions."""
        from pga.chats import ChatError, fold_in
        try:
            n = fold_in(rt, user_or_404(rt, user_id), uuid.UUID(str(body.get("root"))), [uuid.UUID(str(x)) for x in body.get("runs") or []][:6],
                        str(body.get("key") or "")[:120])
        except (ChatError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"folded": n}

    @app.post("/v1/users/{user_id}/knowledge/web", status_code=201)
    def knowledge_web(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """A web page into the knowledge base: fetched here, its readable text kept, cited like a document."""
        from pga.knowledge.uploads import UploadError, fetch_page
        u = user_or_404(rt, user_id)
        try:
            b = fetch_page(rt, u.id, str(body.get("url") or ""))
        except UploadError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"id": str(b.id), "title": b.title, "chars": b.data["chars"], "passages": b.data["passages"], "url": b.data["url"]}

    @app.get("/v1/users/{user_id}/notes")
    def notes_list(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Your notes, newest first (they are knowledge too: cite one with #)."""
        from pga.db.models import Body
        user_or_404(rt, user_id)
        xs = rt.session.scalars(select(Body).where(Body.user_id == user_id, Body.kind == "note").order_by(Body.compiled_at.desc().nulls_last()))
        return [{"id": str(b.id), "title": b.title, "text": b.description, "at": (b.compiled_at or b.created_at).isoformat(), "chars": len(b.description or ""),
                 **({k: (b.data or {}).get(k) for k in ("date", "project", "plan", "plan_template", "has_agenda")} if (b.data or {}).get("plan") else {})} for b in xs]

    @app.post("/v1/users/{user_id}/plans/draft")
    def plan_draft(user_id: uuid.UUID, body: dict, request: Request, rt: Runtime = Depends(get_rt)):
        from pydantic import ValidationError
        from pga import daily_planner
        from pga.editor import local_request
        local_request(request)
        user = user_or_404(rt, user_id)
        try:
            with rt.billing(user_ctx(user)):
                if "description" in body:
                    return daily_planner.arrange(rt, user, daily_planner.AgendaRequest.model_validate(body))
                return {"markdown": daily_planner.draft(rt, user, daily_planner.DraftRequest.model_validate(body))}
        except ValidationError as exc:
            raise HTTPException(422, "请检查明日安排描述或补充选项。" if "description" in body
                                else "Check task lines, start time, and available minutes") from exc
        except daily_planner.DraftError as exc:
            raise HTTPException(502, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/v1/users/{user_id}/plans/tomorrow", status_code=200)
    def plan_tomorrow(user_id: uuid.UUID, body: dict | None = None, rt: Runtime = Depends(get_rt)):
        """Get or create the user's plan for a date, optionally scoped to a project. Repeated calls return one note."""
        from datetime import date
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        from pga.db.models import Body
        from pga.db.types import Origin
        u = user_or_404(rt, user_id)
        payload = body or {}
        try:
            if "date" in payload:
                plan_date = date.fromisoformat(payload["date"])
                if payload["date"] != plan_date.isoformat():
                    raise ValueError("use calendar date")
            else:
                try:
                    zone = ZoneInfo(u.timezone)
                except (ValueError, ZoneInfoNotFoundError):
                    zone = timezone.utc
                plan_date = utcnow().astimezone(zone).date() + timedelta(days=1)
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, "date must be YYYY-MM-DD") from exc
        project = payload.get("project", "")
        if not isinstance(project, str) or len(project) > 500:
            raise HTTPException(422, "invalid project")
        project = project.strip()
        language = payload.get("lang", "zh")
        if language not in ("zh", "en"):
            raise HTTPException(422, "lang must be zh or en")
        tag = {"plan": True, "date": plan_date.isoformat(), "project": project}
        note_id = uuid.uuid5(uuid.NAMESPACE_URL, f"pga-plan:{u.id}:{plan_date.isoformat()}:{project}")
        if language == "en":
            title = f"{plan_date.isoformat()} Plan" + (f" · {project}" if project else "")
            template = "## Top priority\n- [ ] \n\n## Other tasks\n- [ ] "
        else:
            title = f"{plan_date.isoformat()} 计划" + (f" · {project}" if project else "")
            template = "## 最重要的一项\n- [ ] \n\n## 其他待办\n- [ ] "
        rt.session.execute(pg_insert(Body).values(id=note_id, user_id=u.id, kind="note", title=title, title_en=title,
            description=template, description_en=template, origin=Origin.USER, compiled_at=utcnow(), data={**tag, "plan_template": True, "source": "note", "chars": len(template), "passages": 1}).on_conflict_do_nothing(index_elements=[Body.id]))
        b = rt.session.get(Body, note_id)
        if b is None:
            raise HTTPException(500, "could not create plan")
        return {"id": str(b.id), "title": b.title, "text": b.description, "at": (b.compiled_at or b.created_at).isoformat(),
                "chars": len(b.description or ""), **tag, "lang": language,
                "plan_template": bool(b.data.get("plan_template")), "has_agenda": bool(b.data.get("has_agenda"))}

    @app.post("/v1/users/{user_id}/notes", status_code=201)
    def notes_create(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga.db.models import Body
        from pga.db.types import Origin
        u = user_or_404(rt, user_id)
        text = str(body.get("text") or "")[:400000]
        title = str(body.get("title") or "").strip()[:200] or (text.strip().split("\n", 1)[0].lstrip("# ").strip()[:60] if text.strip() else "") or "未命名计划"
        b = Body(user_id=u.id, kind="note", title=title, title_en=title, description=text, description_en=text, origin=Origin.USER,
                 compiled_at=utcnow(), data={"source": "note", "chars": len(text), "passages": max(1, len(text) // 1200 + 1)})
        rt.session.add(b)
        rt.session.flush()
        return {"id": str(b.id), "title": b.title, "text": b.description, "at": b.compiled_at.isoformat()}

    @app.put("/v1/notes/{note_id}")
    def notes_update(note_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga.db.models import Body
        b = rt.session.get(Body, note_id, with_for_update=True)
        if b is None or b.kind != "note":
            raise HTTPException(404, "no such note")
        saved = {"id": str(b.id), "title": b.title, "text": b.description, "plan_template": bool((b.data or {}).get("plan_template")),
                 "has_agenda": bool((b.data or {}).get("has_agenda")), "at": (b.compiled_at or b.created_at).isoformat()}
        metadata = dict(b.data or {})
        application = body.get("draft_id")
        if application is not None:
            try:
                application = str(uuid.UUID(application))
            except (ValueError, TypeError, AttributeError) as exc:
                raise HTTPException(422, "invalid draft id") from exc
            if not body.get("append") or not body.get("text"):
                raise HTTPException(422, "a draft must append text")
            previous = metadata.get("applied_drafts", [])
            if application in previous:
                return saved
            metadata["applied_drafts"] = [*previous, application][-32:]
            metadata["has_agenda"] = True
        if body.get("expected_at") and body["expected_at"] != saved["at"]:
            if body.get("text") == b.description and body.get("title") == b.title:
                return saved
            raise HTTPException(409, "计划已在另一窗口更新，请保留当前编辑并刷新。")
        if "text" in body:
            t = str(body.get("text") or "")
            if body.get("append") and not (application and metadata.get("plan_template")):
                existing = (b.description or "").rstrip()
                t = existing + "\n\n" + t if existing else t
            if len(t) > 400000:
                raise HTTPException(422, "计划内容超过 400000 字")
            if t != b.description:
                metadata.pop("plan_template", None)
            b.description = b.description_en = t
            b.data = {**metadata, "chars": len(t), "passages": max(1, len(t) // 1200 + 1)}
        if str(body.get("title") or "").strip():
            b.title = b.title_en = str(body["title"]).strip()[:200]
        b.compiled_at = utcnow()
        return {"id": str(b.id), "title": b.title, "text": b.description, "plan_template": bool((b.data or {}).get("plan_template")),
                 "has_agenda": bool((b.data or {}).get("has_agenda")), "at": b.compiled_at.isoformat()}

    @app.post("/v1/users/{user_id}/chats/pick")
    def chats_pick(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Which version of an answer the conversation goes on from."""
        from pga.agents.council import picked
        from pga.chats import ChatError, pick
        try:
            u = user_or_404(rt, user_id)
            pick(rt, u, uuid.UUID(str(body.get("run"))), uuid.UUID(str(body.get("version"))))
            picked(rt, u, uuid.UUID(str(body.get("run"))), uuid.UUID(str(body.get("version"))))   # a vote in the arena
        except (ChatError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"ok": True}

    @app.post("/v1/users/{user_id}/chats/manager-submit")
    def manager_submit(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Persist the manager's task map before starting server-owned workers."""
        import asyncio
        from pga import project_context
        from pga.db.models import AgentRun
        from pga.manager_dispatch import (plan, destination, dispatch_owner, execution_slot, finish_dispatch_task,
                                          step_effort, worker_folder, workspace)
        u = user_or_404(rt, user_id)
        key = str(body.get("conversation") or "")
        text = str(body.get("text") or "").strip()
        project = project_context.category(u, key)
        if not project_context.is_manager(key) or not project:
            raise HTTPException(422, "需要有效的分类管理员对话")
        if not text or len(text) > 16000:
            raise HTTPException(422, "任务需要 1–16000 字")
        model = None
        levels = []
        manager_agent = str(body.get("manager_agent") or "").strip()
        requested_model = body.get("manager_model")
        # Both the manager document and the standard composer can make an explicit choice.
        if not manager_agent and body.get("agent") not in (None, "", "auto") and body.get("model"):
            manager_agent, requested_model = str(body["agent"]), body["model"]
        explicit_choice = requested_model is not None or body.get("manager_manual_model") is True
        manual_agent = manager_agent or "codex"
        embedded = None
        variant_ids = set()
        selection = body.get("effort") or "auto"
        fast_mode = selection == "fast"
        if not explicit_choice and selection in ("minimal", "none"):
            selection = "low"
        if selection == "default":
            selection = "auto"
        if not fast_mode and (manager_agent or requested_model):
            from pga.agents import pool as ap
            if manual_agent not in ap.AgentPool(rt).adapters:
                raise HTTPException(422, "所选 Agent 当前不可用，请重新选择")
        if not fast_mode and explicit_choice:
            catalog = agent_options(manual_agent, rt)
            model_id = requested_model
            model = next((m for m in catalog["models"] if m["id"] == model_id or model_id in m.get("aliases", [])), None)
            if model is None:
                raise HTTPException(422, "所选执行者当前未提供这个模型，请重新选择")
            from pga.llm.antigravity import has_embedded_effort, is_orchestrator
            if catalog.get("via") == "antigravity cli" and is_orchestrator(model_id):
                # Older clients saved an adjustable strength for this fixed model.
                selection = "auto"
            levels = [e["id"] for e in (model or {}).get("efforts") or []]
            if selection != "auto" and levels and selection not in levels:
                raise HTTPException(422, "所选模型不支持这个思考强度")
            if body.get("images") and model and not model.get("images"):
                raise HTTPException(422, "所选模型不支持图片")
            embedded = (model_id.rsplit("-", 1)[1] if catalog.get("via") == "antigravity cli"
                        and has_embedded_effort(model_id) else None)
            if embedded:
                family = model_id.rsplit("-", 1)[0]
                variant_ids = {m["id"] for m in catalog["models"] if m["id"].rsplit("-", 1)[0] == family}
                if selection != "auto" and selection != embedded:
                    resolved = f"{family}-{selection}"
                    if resolved in variant_ids:
                        model_id = resolved
                        model = next((m for m in catalog["models"] if m["id"] == model_id), model)
                        embedded = selection
            if selection != "auto" and not levels and selection != embedded:
                raise HTTPException(422, "所选模型不支持这个思考强度")
        reply_target = None
        if body.get("reply_to"):
            from pga.db.models import AgentRun
            try:
                parent = rt.session.get(AgentRun, uuid.UUID(str(body["reply_to"])))
            except ValueError:
                parent = None
            source = (parent.data or {}).get("conversation") if parent and parent.user_id == u.id else None
            feeds = project_context.manager_feeds(key)
            qa = qa_pool.public_key(body.get("source_feed") or feeds["all"]["key"])
            if qa not in {item["key"] for item in feeds.values()}:
                raise HTTPException(422, "无效的对话汇总")
            if not source or qa_pool.public_key(source) != qa or parent.workflow != "ask" or parent.parent_id:
                raise HTTPException(422, "追问的回答不属于这个分类的对话总集")
            # Alternate answers still belong to the original question's legacy worker.
            root = (parent.data or {}).get("regen_of")
            worker = qa_pool.turn_thread(source, uuid.UUID(root) if root else parent.id)
            reply_target = {"key": worker,
                            "agent": (parent.data or {}).get("agent") or parent.agent}
        if fast_mode:
            from pga.agents.routing import AgentRouter
            from pga.agents import pool as ap
            fast_candidates = AgentRouter(rt).fast_candidates(images=bool(body.get("images")))
            first_fast = fast_candidates[0] if fast_candidates else None
            manual_fast_override = (
                bool(manager_agent or requested_model)
                and not (first_fast and manual_agent == first_fast["agent"]
                         and (not requested_model or requested_model == first_fast.get("model")))
            )
            if manual_fast_override:
                if manual_agent not in ap.AgentPool(rt).adapters:
                    raise HTTPException(422, "所选 Agent 当前不可用，请重新选择")
                if body.get("images") and not agent_options(manual_agent, rt).get("images"):
                    raise HTTPException(422, "所选模型不支持图片")
                planned = {
                    "planner": "fast",
                    "tasks": [{
                        "title": text[:24],
                        "text": text,
                        "kind": "quick",
                        "context": reply_target["key"] if reply_target else "",
                        "group": "",
                        "destination": "qa",
                        "needs_code": False,
                        "effort": "fast",
                        "agent": manual_agent,
                        "model": requested_model or None,
                        "fallback": [],
                        "why": f"快速档位 → {manual_agent}",
                        "_manual_fast": True,
                    }],
                }
            else:
                if not first_fast:
                    raise HTTPException(503, "快速档位当前没有可用的模型，请在「设置 → 模型与 API」检查快速档位配置")
                planned = {
                    "planner": "fast",
                    "tasks": [{
                        "title": text[:24],
                        "text": text,
                        "kind": "quick",
                        "context": reply_target["key"] if reply_target else "",
                        "group": "",
                        "destination": "qa",
                        "needs_code": False,
                        "effort": "fast",
                        "agent": first_fast["agent"],
                        "model": first_fast.get("model") or None,
                        "fallback": [c["agent"] for c in fast_candidates[1:4] if c["agent"] != first_fast["agent"]],
                        "why": f"快速档位 → {first_fast['agent']}",
                    }],
                }
        else:
            planned = asyncio.run(plan(text, rt=rt, user=u, project=project, reply_target=reply_target))
        for task in planned["tasks"]:
            if model is None and not manager_agent and (not task.get("agent") or task["agent"] == "auto"):
                raise HTTPException(503, task.get("why") or "当前没有可分配的 agent，请重试")
        rt.session.flush()
        # Serialize preference writers, while background runs can still reference this user.
        rt.session.refresh(u, with_for_update={"key_share": True})  # PostgreSQL FOR NO KEY UPDATE
        defaults = project_context.manager_defaults(u, project)
        members = project_context.members(u, project, include_archived=True)
        create_conversations = True
        entry = {"id": uuid.uuid4().hex[:16], "text": text,
                 "create_conversations": create_conversations, "effort": selection, "planner": planned.get("planner"), "tasks": []}
        requests = []
        task_workspace = planned["workspace"] if "workspace" in planned else workspace(rt, u, project)
        manager_access = access_for(u, key)
        from functools import cache
        from pga.projects import Projects

        @cache
        def registered():
            return [p for p in Projects(rt.session).list(u.id) if os.path.isdir(p.path)]

        choice = None
        if "workspace_folder" in body:
            choice = _access_clean({"folder": body["workspace_folder"]})["folder"]
        for task in planned["tasks"][:8]:
            context_key = project_context.canonical(task.get('context') or '')
            shown = defaults['all']['key']
            reuse_worker = bool(qa_pool.summary_of(context_key)) and qa_pool.public_key(context_key) == shown
            related = (context_key in members and not qa_pool.worker_prefix(context_key)
                       and not project_context.is_manager(context_key)) or reuse_worker
            bucket = task.get('destination') if task.get('destination') in ('qa', 'execute') else destination(task['text'], task.get('kind', ''))
            task_id = uuid.uuid4().hex
            previous_context = context_key if related else ''
            made = context_key if reuse_worker else qa_pool.worker_prefix(shown) + task_id
            if reply_target:
                acc = access_for(u, made)
            else:
                from pga.manager_dispatch import FREE_CATEGORIES, new_worker_folder
                if not reuse_worker and project not in FREE_CATEGORIES:
                    try:
                        folder = new_worker_folder(u, key, project, task_workspace.get("folder"))
                    except (OSError, ValueError) as exc:
                        raise HTTPException(409, f"无法创建会话目录：{exc}") from exc
                elif reuse_worker and access_for(u, made).get("folder"):
                    folder = access_for(u, made)["folder"]
                else:
                    folder = worker_folder(u, key, previous_context, task_workspace.get("folder", ""), shown,
                                           task, text, bucket, bool(body.get("images")), registered, choice)
                if folder is None:
                    raise HTTPException(409, {"code": "manager_workspace_required", "task": task["text"][:300],
                                              "projects": [{"name": p.name, "path": p.path} for p in registered()]})
                # Store the grant with the dispatch under the same user lock. Parallel workers
                # and preview replies can see their bindings from the first read.
                grant = {**(access_for(u, made) if reuse_worker else manager_access), "folder": folder}
                if not reuse_worker and "new_worker_full_access" in body:
                    if body["new_worker_full_access"] is True:
                        grant["access"] = "full"
                    else:
                        grant.update(access="read", mcp=False)
                acc = access_for(u, made, grant)
            from pga import recycle
            recycle.touched(u, shown)
            automatic = selection == "auto"
            effort = step_effort(task) if automatic else selection
            request = {"conversation": made, "scope": project, "agent": manual_agent if model is not None or (manager_agent and not fast_mode) else task["agent"],
                       **({"history_from": previous_context} if previous_context and not reuse_worker else {}),
                       "text": task["text"],
                       "failover": reply_target is None, "fallback": task.get("fallback", []), "access": acc["access"],
                       "manager_task_id": task_id, "category": task.get("kind"), "needs_code": task.get("needs_code"),
                       "folder": acc.get("folder", ""), "mcp": bool(acc.get("mcp")),
                       ("manager_effort" if automatic else "effort"): effort,
                       **{k: body[k] for k in ("images", "files") if k in body}}
            if model is not None:
                request["fallback"] = []
                request["failover"] = False
                request["manager_manual_model"] = True
                if model.get("id"):
                    request["model"] = model["id"]
                if levels:
                    if automatic and effort not in levels:
                        default = model.get("default_effort")
                        effort = default if default in levels else levels[0] if len(levels) == 1 else None
                    if effort:
                        request["effort"] = effort
                    else:
                        request.pop("manager_effort", None)
                elif embedded:
                    variant = f"{family}-{effort}"
                    if automatic and variant in variant_ids:
                        request["model"] = variant
                    effort = request["effort"] = request["model"].rsplit("-", 1)[1]
                    request.pop("manager_effort", None)
                else:
                    effort = None
                    request.pop("effort", None)
                    request.pop("manager_effort", None)
            elif task.get("_manual_fast"):
                request["fallback"] = []
                request["failover"] = False
                request["manager_manual_model"] = True
                if task.get("model"):
                    request["model"] = task["model"]
            elif fast_mode and task.get("model"):
                request["model"] = task["model"]
            stored_task = {k: v for k, v in task.items() if k != "_manual_fast"}
            entry["tasks"].append({**stored_task, "task_id": task_id, "destination": "all", "model": request.get("model") or task.get("model"), "text": task["text"], "key": shown, "worker": made, "agent": request["agent"],
                                   "from": context_key, "create_conversations": create_conversations,
                                   "effort": effort})
            if not reuse_worker:
                prefs = u.preferences or {}
                assigned = {k: v for k, v in (("agent", request["agent"]), ("model", request.get("model") or task.get("model")),
                                               ("effort", effort)) if v}
                u.preferences = {**prefs, "chat_options": {**(prefs.get("chat_options") or {}), made: assigned}}
            requests.append(request)
        note = chats_note(user_id, {"conversation": key, "text": text}, rt)
        if body.get("images"):
            from pga import memos
            from pga.db.models import AgentRun
            pictures = []
            try:
                for image in body["images"][:6]:
                    paragraph = image.get("paragraph", 0)
                    if type(paragraph) is not int or not 0 <= paragraph < len(re.split(r"\n(?:[^\S\n]*\n)+", text)):
                        raise ValueError("图片段落位置无效")
                    name = memos.save_image(u.id, image.get("data", ""))
                    pictures.append({"paragraph": paragraph, "url": f"/v1/users/{u.id}/memo-images/{name}"})
            except (ValueError, AttributeError, TypeError) as exc:
                for pic in pictures:
                    memos.image_path(u.id, pic["url"].rsplit("/", 1)[-1]).unlink(missing_ok=True)
                raise HTTPException(422, "无法保存附图：" + str(exc)) from exc
            record = rt.session.get(AgentRun, uuid.UUID(note["run"]))
            record.data = {**record.data, "manager_pictures": pictures}
        entry["run"] = note["run"]
        saved = chats_dispatch(user_id, {"key": key, "entry": entry, "run": note["run"]}, rt)
        entry["at"] = saved["dispatch"][0]["at"]
        note_id = uuid.UUID(note["run"])
        record = rt.session.get(AgentRun, note_id)
        record.data = {**record.data, "manager_owner": dispatch_owner(),
                       "manager_pending": [request["manager_task_id"] for request in requests]}
        for request in requests:
            request["_execution_slot"] = execution_slot(user_id, request["conversation"])
        try:
            rt.session.commit()
        except Exception:
            for request in requests:
                request["_execution_slot"][1]()
            raise

        def execute(request):
            previous, release = request.pop("_execution_slot")
            if previous is not None:
                previous.wait()
            session = factory()()
            try:
                agents_ask(user_id, request, make_runtime(session))
                finish_dispatch_task(session, note_id, request["manager_task_id"])
                session.commit()
            except Exception as exc:
                session.rollback()
                logging.getLogger(__name__).exception("Manager task failed: %s", request["conversation"])
                # An exception before the router writes its run must still settle the
                # manager paragraph. Keep it in the task's own durable ledger.
                from pga.db.models import AgentRun
                session.add(AgentRun(user_id=user_id, workflow="ask", pattern="single", step="workflow",
                    agent=request.get("agent") or "auto", adapter="manager", status="FAILED",
                    prompt=request["text"], output="", error=str(exc)[:1000],
                    data={"conversation": request["conversation"], "agent": request.get("agent"),
                          "requested_effort": request.get("effort") or "",
                          "manager_task_id": request.get("manager_task_id", "")},
                    started_at=utcnow(), finished_at=utcnow()))
                finish_dispatch_task(session, note_id, request["manager_task_id"])
                session.commit()
            finally:
                session.close()
                release()

        for request in requests:
            threading.Thread(target=execute, args=(request,), daemon=True, name="manager-task").start()
        return {"ok": True, "entry": entry, "defaults": defaults, "output": "",
                "manager_pictures": pictures if body.get("images") else []}

    @app.post("/v1/users/{user_id}/chats/manager-plan")
    async def manager_plan(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """A manager's paragraph → tasks (lightweight GPT, ~2 s) → agents (your ranking, load and permissions; pga.manager_dispatch)."""
        from pga.manager_dispatch import plan
        u = user_or_404(rt, user_id)
        text = str(body.get("text") or "").strip()
        if not text or len(text) > 16000:
            raise HTTPException(422, "任务需要 1–16000 字")
        cands = body.get("candidates") if isinstance(body.get("candidates"), list) else None
        return await plan(text, str(body.get("context") or ""), rt=rt, user=u, project=str(body.get("project") or "")[:80], candidates=cands)

    @app.post("/v1/users/{user_id}/chats/split")
    def chats_split(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """分工: the points of one message as tasks that different agents can do at the same time."""
        from pga.dispatch import DispatchError, split
        u = user_or_404(rt, user_id)
        try:
            with rt.billing(user_ctx(u)):
                cands = body.get("candidates") if isinstance(body.get("candidates"), list) else None
                return {"tasks": split(rt, u, str(body.get("text") or ""), str(body.get("context") or ""), candidates=cands)}
        except DispatchError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.put("/v1/users/{user_id}/chats/dispatch")
    def chats_dispatch(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Which branches (and agents) the tasks of one message went to, so the conversation can follow them. Kept on
        the message's own run (`run`), not in your preferences: the agents answering at the same moment write those."""
        from pga.db.models import AgentRun
        from pga.dispatch import record
        u = user_or_404(rt, user_id)
        key = str(body.get("key") or "")[:120]
        e = body.get("entry") if isinstance(body.get("entry"), dict) else None
        if not key or not e:
            raise HTTPException(422, "key and entry are needed")
        entry = {"id": str(e.get("id") or uuid.uuid4().hex[:8])[:20], "text": str(e.get("text") or "")[:16000], "at": utcnow().isoformat(),
                 **({"planner": str(e["planner"])[:80]} if e.get("planner") else {}),
                 "create_conversations": bool(e.get("create_conversations", False)), "effort": str(e.get("effort") or "")[:20],
                 "tasks": [{"task_id": str(t.get("task_id") or "")[:40], "destination": str(t.get("destination") or "")[:20], "title": str(t.get("title") or "")[:60], "text": str(t.get("text") or "")[:20000],
                            **({"worker": str(t["worker"])[:120]} if t.get("worker") else {}),
                            **({"model": str(t["model"])[:200]} if t.get("model") else {}),
                            "key": str(t.get("key") or "")[:120], "agent": str(t.get("agent") or "")[:40],
                            "effort": str(t.get("effort") or "")[:20],
                            "create_conversations": bool(t.get("create_conversations", e.get("create_conversations", False))),
                            **({"why": str(t["why"])[:200]} if t.get("why") else {}), **({"from": str(t["from"])[:120]} if t.get("from") else {})}
                           for t in (e.get("tasks") or [])[:8] if isinstance(t, dict)], "merged": str(e.get("merged") or "")[:120],
                 "run": str(body.get("run") or e.get("run") or "")[:40]}
        try:
            r = rt.session.get(AgentRun, uuid.UUID(str(body.get("run") or "")))
        except ValueError:
            r = None
        if r is not None and r.user_id == u.id:
            r.data = {**(r.data or {}), "dispatch": entry}
            return {"dispatch": [entry]}
        return {"dispatch": record(u, key, entry)}

    @app.post("/v1/users/{user_id}/chats/council")
    def chats_council(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """评审与合成: the answers several agents gave to one question, reviewed blind and ranked, then merged into one
        answer (a new version of the turn). After LLM Council (design), Mixture-of-Agents (aggregator) and Chatbot Arena (Elo)."""
        from pga.agents.council import CouncilError, convene
        u = user_or_404(rt, user_id)
        try:
            with rt.billing(user_ctx(u)):
                return convene(rt, u, uuid.UUID(str(body.get("run"))))
        except (CouncilError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/users/{user_id}/arena")
    def arena(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """The agents' Elo from blind reviews and the versions you picked."""
        from pga.agents.council import leaderboard
        return leaderboard(user_or_404(rt, user_id))

    @app.post("/v1/users/{user_id}/chats/rate")
    def chats_rate(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga.chats import ChatError, rate
        try:
            return rate(rt, user_or_404(rt, user_id), uuid.UUID(str(body.get("run"))), int(body.get("rating") or 0), str(body.get("note") or ""))
        except (ChatError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/users/{user_id}/chats-search")
    def chats_search(user_id: uuid.UUID, q: str = Query("", max_length=200), rt: Runtime = Depends(get_rt)):
        from pga.chats import search
        return search(rt, user_or_404(rt, user_id), q)

    @app.get("/v1/users/{user_id}/chat-system")
    def chats_system_get(user_id: uuid.UUID, key: str = Query("", max_length=120), rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        return {"key": key, "text": ((u.preferences or {}).get("chat_system") or {}).get(key, "")}

    @app.put("/v1/users/{user_id}/chat-system")
    def chats_system_put(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Your own instructions for one conversation (a system prompt): every agent in it reads them."""
        u = user_or_404(rt, user_id)
        key, text = str(body.get("key") or "")[:120], str(body.get("text") or "").strip()[:6000]
        if not key:
            raise HTTPException(422, "key is needed")
        cs = dict((u.preferences or {}).get("chat_system") or {})
        if text:
            cs[key] = text
        else:
            cs.pop(key, None)
        u.preferences = {**(u.preferences or {}), "chat_system": dict(list(cs.items())[-1000:])}
        return {"key": key, "text": text}

    @app.post("/v1/users/{user_id}/chats/compare-start")
    def chats_compare_start(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga.chats import start_split, ChatError
        u = user_or_404(rt, user_id)
        key = str(body.get("key") or "")
        if not key or key.startswith("second:"):
            raise HTTPException(422, "a visible conversation is required")
        try:
            return start_split(rt, u, key, body.get("agents") or [], body.get("run"), body.get("options"))
        except (ChatError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.put("/v1/users/{user_id}/chats/compare-side")
    def chats_compare_side(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Change who answers on one side of a split: pga.chats.set_split_side."""
        from pga.chats import set_split_side, ChatError
        u = user_or_404(rt, user_id)
        try:
            return set_split_side(rt, u, str(body.get("key") or ""), str(body.get("lane") or ""), body.get("agent"),
                                  body.get("model") or "", body.get("effort") or "")
        except ChatError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/v1/users/{user_id}/chats/compare-adopt")
    def chats_compare_adopt(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Carry on with one side of a split (采用): pga.chats.adopt_split."""
        from pga.chats import adopt_split, ChatError
        u = user_or_404(rt, user_id)
        try:
            return adopt_split(rt, u, str(body.get("key") or ""), str(body.get("lane") or ""))
        except ChatError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.put("/v1/users/{user_id}/chat-multi")
    def chats_multi_put(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Who answers every message of one conversation at once (e.g. ChatGPT, Claude and DeepSeek; or one agent three
        times). Fewer than two: one answer at a time again."""
        from pga.chats import set_multi
        u = user_or_404(rt, user_id)
        key = str(body.get("key") or "")[:120]
        if not key:
            raise HTTPException(422, "key is needed")
        return {"key": key, "agents": set_multi(u, key, body.get("agents") if isinstance(body.get("agents"), list) else [])}

    @app.post("/v1/users/{user_id}/conversation-snapshots")
    def conversation_snapshot_create(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        from pga.conversation_clipboard import create
        u = user_or_404(rt, user_id)
        try:
            return create(u.id, body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.put("/v1/users/{user_id}/chat-context")
    def chats_context_put(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """What you wired in front of a conversation on the stage (notes, skills, documents, files, other
        conversations): every agent in it reads it, after your own instructions."""
        u = user_or_404(rt, user_id)
        key, text = str(body.get("key") or "")[:120], str(body.get("text") or "").strip()[:40000]
        if not key:
            raise HTTPException(422, "key is needed")
        cx = dict((u.preferences or {}).get("chat_ctx") or {})
        if text:
            cx[key] = text
        else:
            cx.pop(key, None)
        u.preferences = {**(u.preferences or {}), "chat_ctx": dict(list(cx.items())[-500:])}
        return {"key": key, "chars": len(text)}

    @app.get("/v1/users/{user_id}/ratings")
    def ratings(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """How you rated each agent, per kind of question — what auto routing now takes into account."""
        from pga.agents.routing import rating_table
        user_or_404(rt, user_id)
        return rating_table(rt, user_id)

    @app.put("/v1/users/{user_id}/chats/title")
    def chats_title(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Manually name a chat (empty: resume automatic titles)."""
        from pga.chats import set_title
        key = str(body.get("key") or "")[:120]
        if not key:
            raise HTTPException(422, "key is needed")
        u = user_or_404(rt, user_id)
        rt.session.refresh(u, with_for_update=True)
        if qa_pool.is_feed(key):
            set_title(u, key, qa_pool.FEED_TITLE, source="manual")
            rt.session.commit()
            return {"key": key, "title": qa_pool.FEED_TITLE}
        title = str(body.get("title") or "")
        branches = dict((u.preferences or {}).get("chat_branches") or {})
        if key in branches:
            branches[key] = {**branches[key], "manual_title": bool(title.strip())}
            u.preferences = {**(u.preferences or {}), "chat_branches": branches}
        set_title(u, key, title, source="manual")
        rt.session.commit()
        if not title.strip() and getattr(rt.provider, "name", "") != "fake":
            from pga.chat_titles import schedule
            schedule(factory(), make_runtime, u.id, key)
        return {"key": key, "title": str(body.get("title") or "").strip()[:80] or None}

    PROMPTS_MAX = 200

    @app.get("/v1/users/{user_id}/prompts")
    def prompts_get(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Your prompt library: type / in the composer to use one."""
        return (user_or_404(rt, user_id).preferences or {}).get("prompts") or []

    @app.put("/v1/users/{user_id}/prompts")
    def prompts_put(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        u = user_or_404(rt, user_id)
        out = []
        for x in (body.get("prompts") or [])[:PROMPTS_MAX]:
            cmd = re.sub(r"[^\w\-\u3400-\u9fff]", "", str((x or {}).get("command") or ""))[:40]
            if cmd and str(x.get("text") or "").strip():
                out.append({"command": cmd, "title": str(x.get("title") or cmd)[:80], "text": str(x["text"])[:8000]})
        u.preferences = {**(u.preferences or {}), "prompts": out}
        return out

    @app.post("/v1/users/{user_id}/chats/second")
    def chats_second(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """A second opinion on one reply: another agent answers the same question; then both are compared."""
        from pga.chats import ChatError, second_branch, second_opinion
        u = user_or_404(rt, user_id)
        try:
            if body.get("branch"):                                  # the new way: a conversation of its own, asked by the page
                return second_branch(rt, u, uuid.UUID(str(body.get("run"))), str(body.get("agent") or "") or None)
            with rt.billing(user_ctx(u)):
                return second_opinion(rt, u, uuid.UUID(str(body.get("run"))), str(body.get("agent") or "") or None)
        except (ChatError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/v1/users/{user_id}/chats/note", status_code=201)
    def chats_note(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Your own response or next step, written into a conversation without asking any agent. It stays in the
        conversation (agents read it next time) and on its line of the time tree."""
        from pga.db.models import AgentRun
        from pga.timeline import Timeline
        u = user_or_404(rt, user_id)
        text = str(body.get("text") or "").strip()
        key = str(body.get("conversation") or "")[:120] or f"chat:{uuid.uuid4().hex[:10]}"
        if not text:
            raise HTTPException(422, "text is needed")
        now = utcnow()
        r = AgentRun(user_id=u.id, workflow="ask", pattern="single", step="note", agent="you", adapter="note", status="SUCCEEDED",
                     prompt=text[:20000], output="", data={"conversation": key, "note": True, "agent": "you"}, started_at=now, finished_at=now)
        rt.session.add(r)
        if body.get("line"):
            Timeline(rt).move(u, key, str(body["line"])[:120])
        rt.session.flush()
        return {"key": key, "run": str(r.id)}

    @app.post("/v1/users/{user_id}/chats/branch", status_code=201)
    def chats_branch(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """A new chat that grows from one reply of another; it goes on the same line of the time tree."""
        from pga.chats import copy_chat, set_branch, runs_of, fold, inherit_settings
        from pga.timeline import Timeline
        u = user_or_404(rt, user_id)
        parent, upto = str(body.get("from") or ""), str(body.get("upto") or "")
        if not parent or not upto:
            raise HTTPException(422, "from and upto are needed")
        if upto == "all" and not parent.startswith("imp:"):
            turns, _ = fold(runs_of(rt, u.id, parent))
            upto = str(turns[-1].id) if turns else "0"
        elif upto == "all" and parent.startswith("imp:"):
            from pga.chats import imported_turns
            turns, _ = imported_turns(rt, u, parent[4:])
            upto = str(len(turns))
        from pga.chats import branch_context, question_fork, ChatError
        question = None
        source = None
        image_source = None
        try:
            if upto.startswith("question:"):
                snapshot, upto, question, source, image_source = question_fork(rt, u, parent, upto.removeprefix("question:"))
            else:
                snapshot = branch_context(rt, u, {"from": parent, "upto": upto})
        except (ChatError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        # A fork always owns a new identity, even if a caller sends the source key.
        key = f"chat:{uuid.uuid4().hex}"
        b = copy_chat(rt, u, key, parent, upto) if body.get("copy") else set_branch(u, key, parent, upto)   # copy: the whole chat, its name and settings
        b = {**b, "snapshot": snapshot}
        if source is not None:
            b["question_run"] = str(source.id)
        if image_source:
            b["question_images"] = image_source
        branches = dict((u.preferences or {}).get("chat_branches") or {})
        branches[key] = b
        u.preferences = {**(u.preferences or {}), "chat_branches": branches}
        if body.get("title"):                                     # named in the same write
            from pga.chats import set_title
            set_title(u, key, str(body["title"]), source="manual")
        elif question is not None:
            from pga.chats import set_title
            set_title(u, key, " ".join(question.split())[:60])
        elif body.get("title_from_reply") or not body.get("copy"):
            from pga.chats import branch_reply_title, set_title
            title = branch_reply_title(rt, u, parent, upto)
            tag = str(body.get("branch_tag") or "")[:24]
            set_title(u, key, title + (f" · 分支 {tag}" if tag else ""))
        from pga.chats import inherit
        line = inherit(rt, u, key, parent)["line"]                  # the same line, project folder and world-tree topic as what it grew from
        inherit_settings(u, key, parent)
        from pga import project_context
        scope = project_context.scope_of(u, parent)
        if scope:
            project_context.hold(u, key, scope)
        # Keep the source's actual working folder, including automatically allocated or imported workspaces.
        import copy as _copy
        source_access = _copy.deepcopy(access_for(u, parent))
        if not source_access.get("folder"):
            if parent.startswith("imp:"):
                from pga.db.models import AgentConversation
                from pga.hub.connectors import session_home
                try:
                    imported = rt.session.get(AgentConversation, uuid.UUID(parent[4:]))
                except ValueError:
                    imported = None
                linked = rt.session.get(LinkedAgent, imported.linked_agent_id) if imported else None
                if linked and linked.user_id == u.id:
                    _, folder = session_home(linked.connector, imported.external_id)
                    source_access["folder"] = folder or ""
            else:
                source_runs = runs_of(rt, u.id, parent)
                if source_runs:
                    source_run = source_runs[-1]
                    from pga.db.models import AgentRun
                    source_access["folder"] = source_run.workspace or rt.session.scalar(select(AgentRun.workspace).where(
                        AgentRun.parent_id == source_run.id, AgentRun.workspace.is_not(None)).order_by(AgentRun.started_at.desc()).limit(1)) or ""
        access = _copy.deepcopy((u.preferences or {}).get("agent_access") or {})
        access["keys"] = {**(access.get("keys") or {}), key: source_access}
        u.preferences = {**(u.preferences or {}), "agent_access": access}
        options = {}
        if isinstance(body.get("options"), dict):
            options = {k: v[:200] for k, v in body["options"].items() if k in ("agent", "model", "effort") and isinstance(v, str)}
        if source is not None:
            saved = source.data or {}
            agent = saved.get("agent") or source.agent
            if agent and agent != "-":
                options = {"agent": agent, "model": saved.get("requested_model") or saved.get("model") or "",
                           "effort": saved.get("requested_effort") or saved.get("effort") or ""}
        if options:
            all_options = dict((u.preferences or {}).get("chat_options") or {})
            all_options[key] = options
            u.preferences = {**(u.preferences or {}), "chat_options": all_options}
        result = {"key": key, **b, "line": line, "title": ((u.preferences or {}).get("chat_titles") or {}).get(key)}
        if question is not None:
            result["replay"] = {"text": question, "options": options}
            rt.session.commit()  # the new page can fetch the snapshot immediately upon receiving its key
        return result

    @app.post("/v1/users/{user_id}/i18n")
    def i18n_texts(user_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """The English pages: the dialogue on screen, in English (each piece translated once, then kept)."""
        from pga.i18n import translate_many
        user_or_404(rt, user_id)
        texts = [str(t or "")[:6000] for t in (body.get("texts") or [])][:40]
        return {"texts": translate_many(rt, texts, str(body.get("lang") or "en"))}

    @app.post("/v1/aims/{aim_id}/tree/focus")
    def tree_focus(aim_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Tell the team which branch to keep thinking along (or none)."""
        from pga.tree import ThoughtTree, TreeError
        aim = aim_or_404(rt, aim_id)
        node = tree_node_or_404(rt, uuid.UUID(str(body["node_id"]))) if body.get("node_id") else None
        if node is not None and node.aim_id != aim.id:
            raise HTTPException(422, "that node belongs to another motivation")
        try:
            return ThoughtTree(rt).focus(aim, node)
        except TreeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/v1/aims/{aim_id}/allocation")
    def perpetual_allocation(aim_id: uuid.UUID, role: str = "researcher", rt: Runtime = Depends(get_rt)):
        """How this motivation shares its work out: your weights, every agent's parts, score and target share,
        and how the work really went over the last 24 hours."""
        from pga.allocation import Allocation
        from pga.db.models import PerpetualTask
        from pga.perpetual import Perpetual
        from pga.teams import ROLES
        aim = aim_or_404(rt, aim_id)
        t = rt.session.scalar(select(PerpetualTask).where(PerpetualTask.aim_id == aim.id))
        if t is None:
            raise HTTPException(404, "this aim is not a perpetual task")
        if role not in ROLES:
            raise HTTPException(422, f"role is one of {list(ROLES)}")
        al = Allocation(Perpetual(rt))
        step = {"lead": "think", "researcher": "investigate", "critic": "reflect"}.get(role, "investigate")
        return {"settings": al.settings(t), "role": role, "rows": al.table(t, aim, role, step), "actual": al.actual(t),
                "roles": {k: v["label"] for k, v in ROLES.items()}}

    @app.post("/v1/aims/{aim_id}/perpetual/checkpoint")
    def perpetual_checkpoint(aim_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Your decision at a checkpoint: continue (approving proposals), adjust (your words become guidance) or stop."""
        from pga.db.models import AimNote, PerpetualTask
        from pga.perpetual import Perpetual
        aim = aim_or_404(rt, aim_id)
        u = user_or_404(rt, aim.user_id)
        t = rt.session.scalar(select(PerpetualTask).where(PerpetualTask.aim_id == aim.id))
        try:
            n = rt.session.get(AimNote, uuid.UUID(str(body.get("note_id"))))
        except ValueError:
            n = None
        if t is None or n is None or n.aim_id != aim.id:
            raise HTTPException(404, "checkpoint not found")
        text = str(body.get("text") or "").strip()[:4000]
        option = body.get("option")
        try:
            Perpetual(rt).resolve_checkpoint(t, n, str(body.get("decision") or ""), text=text,
                                             text_en=canonical(rt, u, text)[0] if text else "",
                                             approve=[str(c) for c in body.get("approve") or []][:20],
                                             option=int(option) if option is not None else None)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        relayer(rt, u, f"aim:{aim.id}")
        return perpetual_view(rt, aim)

    @app.post("/v1/aims/{aim_id}/perpetual/answer")
    def perpetual_answer(aim_id: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """Answer a question it asked you; the answer becomes your guidance on the aim."""
        from pga.db.models import AimNote, PerpetualTask
        from pga.perpetual import Perpetual
        aim = aim_or_404(rt, aim_id)
        u = user_or_404(rt, aim.user_id)
        t = rt.session.scalar(select(PerpetualTask).where(PerpetualTask.aim_id == aim.id))
        try:
            n = rt.session.get(AimNote, uuid.UUID(str(body.get("note_id"))))
        except ValueError:
            n = None
        if t is None or n is None or n.aim_id != aim.id or n.kind != "question":
            raise HTTPException(404, "question not found")
        text = str(body.get("text") or "").strip()[:4000]
        if not text:
            if body.get("drop"):
                n.status = "dropped"
                rt.session.flush()
                return perpetual_view(rt, aim)
            raise HTTPException(422, "an answer needs some words")
        Perpetual(rt).answer(t, n, text, canonical(rt, u, text)[0])
        relayer(rt, u, f"aim:{aim.id}")
        return perpetual_view(rt, aim)

    _ = FactType  # re-exported for OpenAPI enum docs
    # ---------------------------------------------------------------- the console (工作台)

    def console_err(exc: Exception) -> HTTPException:
        return HTTPException(422 if "抱负" in str(exc) or "action" in str(exc) else 404, str(exc))

    @app.get("/v1/users/{user_id}/console")
    def console_overview(user_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """Motivations with their project folders and what each is doing, every agent, and what is running now."""
        from pga.console import Console
        return Console(rt).overview(user_or_404(rt, user_id))

    @app.get("/v1/users/{user_id}/console/aims/{aim_id}")
    def console_process(user_id: uuid.UUID, aim_id: uuid.UUID, limit: int = Query(60, le=200), rt: Runtime = Depends(get_rt)):
        """One motivation's process: who is working now, and its self-dialogue (questions, answers, reviews, reflections)."""
        from pga.console import Console, ConsoleError
        try:
            return Console(rt).process(user_or_404(rt, user_id), aim_id, limit)
        except ConsoleError as exc:
            raise console_err(exc) from exc

    @app.get("/v1/users/{user_id}/console/runs/{run_id}")
    def console_run(user_id: uuid.UUID, run_id: uuid.UUID, rt: Runtime = Depends(get_rt)):
        """One step in full: the prompt, the answer, and the trace (files it read, commands, its thinking)."""
        from pga.console import Console, ConsoleError
        try:
            return Console(rt).run_detail(user_or_404(rt, user_id), run_id)
        except ConsoleError as exc:
            raise console_err(exc) from exc

    @app.post("/v1/users/{user_id}/projects/{pid}/run")
    def console_project_run(user_id: uuid.UUID, pid: uuid.UUID, body: dict, rt: Runtime = Depends(get_rt)):
        """▶ start / ⏸ pause the work on a project (its motivation's perpetual task, in this folder)."""
        from pga.console import Console, ConsoleError
        from pga.projects import ProjectError
        u = user_or_404(rt, user_id)
        if (u.preferences or {}).get("demo"):
            raise HTTPException(403, "a demo account cannot run perpetual tasks")
        try:
            return Console(rt).project_run(u, pid, str(body.get("action") or ""))
        except (ConsoleError, ProjectError) as exc:
            raise console_err(exc) from exc

    @app.post("/v1/agents/{name}/enabled")
    def console_agent_enabled(name: str, body: dict, rt: Runtime = Depends(get_rt)):
        """Switch an agent off (what it is doing stops; nothing new is sent to it) or back on."""
        from pga.console import Console, ConsoleError
        try:
            return Console(rt).set_agent_enabled(name, bool(body.get("enabled")))
        except ConsoleError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/v1/agents/{name}/stop")
    def console_agent_stop(name: str):
        """Stop everything this agent is doing right now (it stays switched on)."""
        from pga.console import stop_agent
        return {"stopped": stop_agent(name)}

    return app


app = create_app()
