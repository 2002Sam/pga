"""Dispatch: which agent does a piece of work.

Every request — a question in the agent chat, or a model call inside long-term work — gets a category:

    code     → Claude first   (then Codex, ChatGPT, WorkBuddy, DeepSeek)
    serious  → ChatGPT gpt-astra first (then Claude, Hermes, DeepSeek)
    office   → WorkBuddy first (then ChatGPT, Claude, DeepSeek)
    quick    → DeepSeek first

(the orders live in agents.yaml → routing.categories). Candidates are then scored:

    score = w_pref·preference + w_q·quality + w_s·speed − w_c·cost + w_r·remaining usage

with weights from the mode (性能优先 / 均衡 / 省钱 / 速度优先). Agents that are not installed, disabled, over the
daily cost cap, out of usage (below `min_remaining`) or rate-limited are skipped. The first that answers wins;
on failure the next one is tried.

Long-term work: `delegate()` is plugged into the LLM router. Model calls made inside a run whose kind is listed
under routing.task_kinds go to the routed agent; quick kinds (translation, classification…) stay on PGA's own model.
If the agent fails, or a reply that must be JSON is not, the call falls back to PGA's model — work never stops
because an agent did.
"""

from __future__ import annotations

import logging
import os
import re
import time
import uuid
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pga.fold import compact_history
from pga.history_summary import summarize as summarize_history
from pga.agents import links
from pga.agents import quota as quotas
from pga.agents.base import AUTO, FULL, READ_ONLY, WORKSPACE_WRITE

_RATINGS: dict = {"at": 0.0, "user": None, "rows": {}}


def rating_table(rt, user_id=None) -> dict:
    """Your good / bad marks per agent and kind of question, over the last 90 days: {category: {agent: [good, bad]}}."""
    from sqlalchemy import select as _select

    from pga.db.models import AgentRun
    if _RATINGS["user"] == user_id and time.time() - _RATINGS["at"] < 60:
        return _RATINGS["rows"]
    since = utcnow() - timedelta(days=90)
    q = _select(AgentRun.data).where(AgentRun.parent_id.is_(None), AgentRun.workflow == "ask", AgentRun.started_at >= since,
                                     AgentRun.data["rating"].isnot(None))
    if user_id is not None:
        q = q.where(AgentRun.user_id == user_id)
    rows: dict = {}
    for (d,) in rt.session.execute(q):
        r, cat, agent = (d or {}).get("rating") or {}, (d or {}).get("category") or "general", (d or {}).get("agent")
        if not agent or not r.get("value"):
            continue
        g = rows.setdefault(cat, {}).setdefault(agent, [0, 0])
        g[0 if r["value"] > 0 else 1] += 1
    _RATINGS.update(at=time.time(), user=user_id, rows=rows)
    return rows


ACCESS = {"read": READ_ONLY, "auto": AUTO, "full": FULL}     # the levels you can pick per conversation ("write", the old middle one, now means auto)
from pga.agents.pool import MODES, AgentPool, PoolResult, fast_targets, load

# An answer that is really a failure: what agents print when they are out of usage, logged out or overloaded. Only short
# answers are read this way, so a reply that merely talks about such errors is never thrown away.
_FAILED_ANSWER = re.compile(
    r"(^\s*api error|^\s*error: *(4\d\d|5\d\d|request failed|connection)|usage limit (reached|exceeded)|hit your (usage )?limit|"
    r"rate[ _-]limit(ed| exceeded| reached|_error)|quota exceeded|credit balance is too low|invalid api key|please run /login|"
    r"not logged in|overloaded_error|额度已用完|用量已用完|请求过于频繁)", re.I)


def bad_answer(text: str) -> str | None:
    """Why an answer that came back "ok" should still go to the next agent, or None."""
    t = (text or "").strip()
    if not t:
        return "回答是空的"
    if len(t) < 400 and _FAILED_ANSWER.search(t):
        return "回答是一条错误信息：" + re.sub(r"\s+", " ", t)[:120]
    return None
from pga.db.types import utcnow

if TYPE_CHECKING:
    from pga.db.models import User
    from pga.llm.router import LLMResult
    from pga.runtime import Runtime

log = logging.getLogger(__name__)

RULES = [
    ("code", re.compile(r"```|traceback|stack ?trace|exception|报错|bug|编译|compile|函数|代码|\bcode\b|python|javascript|typescript|\bjava\b|golang|rust\b|"
                        r"\bsql\b|regex|正则|\bgit\b|\bapi\b|接口|重构|refactor|单元测试|unit test|debug|调试|脚本|script|部署|deploy|docker|npm|\bpip\b", re.I)),
    ("office", re.compile(r"excel|表格|\bppt\b|幻灯片|演示文稿|\bword\b|排版|会议纪要|纪要|周报|日报|月报|邮件|e-?mail|简历|合同|报销|日程|排期|汇报|方案书|公文|"
                          r"通知稿|写一封|报表|slides?|spreadsheet|docx|xlsx|pptx|文案|海报", re.I)),
    ("serious", re.compile(r"分析|研究|论证|决策|战略|策略|风险|评估|比较|对比|利弊|取舍|法律|合规|医疗|健康|财务|投资|论文|证据|原理|为什么|深入|系统性|规划|"
                           r"长期|架构|伦理|trade-?off|analy[sz]|research|evaluat|strateg|decision|compare|\bwhy\b", re.I)),
]

ASK_SYSTEM = ("You are answering the user directly in a quick chat inside PGA, their personal multi-agent system. Answer in the "
              "user's language (Chinese if they write Chinese). Be direct and concise. If the request is office work that "
              "produces a document, write the file into the current directory and say its file name.")


def _save_images(images: list[dict] | None, ws: str) -> list[str]:
    """Pictures you attached (data URLs) → files in the conversation's folder, so every kind of agent can get them."""
    import base64
    import re as _re
    out = []
    for i, im in enumerate((images or [])[:6]):
        m = _re.match(r"data:(image/(png|jpeg|jpg|gif|webp));base64,(.+)", str(im.get("data") or ""), _re.S)
        if not m:
            continue
        raw = base64.b64decode(m.group(3), validate=False)
        if len(raw) > 8_000_000:
            continue
        d = Path(ws) / "uploads"
        d.mkdir(parents=True, exist_ok=True)
        stem = _re.sub(r"[^A-Za-z0-9_.-]", "_", str(im.get("name") or f"image-{i + 1}"))[:40].rsplit(".", 1)[0] or f"image-{i + 1}"
        p = d / f"{uuid.uuid4().hex}-{i + 1}-{stem}.{'jpg' if m.group(2) in ('jpeg', 'jpg') else m.group(2)}"
        p.write_bytes(raw)
        out.append(str(p))
    return out


def _project_note(project, adapter_type: str, permissions=None) -> str:
    if adapter_type == "llm":
        return (f"\n\nThe user is asking about their project \"{project.name}\" ({project.path}). You cannot open its files; "
                "answer from what they tell you and say what you would need to see."
                + (f" The project serves their long-range aim: {project.aim.text_en}" if getattr(project, "aim", None) else ""))
    full = permissions != READ_ONLY if permissions is not None else bool(project.full_access)
    return (f"\n\nYou are working in the user's project \"{project.name}\" at {project.path} (your working directory). "
            + ("You may run commands and edit files there. Work carefully, keep changes focused, and say exactly what you changed "
               "and how you checked it." if full else
               "You may read its files but not change them; if a change is needed, describe it precisely.")
            + (f"\nThe user's notes about this project: {project.notes}" if project.notes else "")
            + (f"\nThis folder serves the user's long-range aim: {project.aim.text_en}" if getattr(project, "aim", None) else ""))


def _reader_lang(user: "User | None") -> str:
    if user is None:
        return "zh-CN"
    pref = (user.preferences or {}).get("output_language")
    return pref if pref and pref != "mirror_input" else (user.locale or "zh-CN")


def _live_translator(rt: "Runtime", lang: str):
    """A plain, fast translation call for the live paragraphs (PGA's own model, tier 1; no database, safe in a thread)."""
    prov, model = rt.router.provider, rt.router.model_for(1)
    name = "Simplified Chinese" if lang.lower().startswith("zh") else lang
    system = (f"Translate the user's text into {name}. Keep Markdown structure, code blocks, inline code, URLs, file paths, "
              "commands and names unchanged. Output only the translation.")

    def tr(piece: str) -> str:
        return prov.complete(model=model, system=system, messages=[{"role": "user", "content": piece}],
                             max_tokens=min(4000, len(piece) * 2 + 200), temperature=None).text
    return tr


def _save_files(files: list[dict] | None, ws: str) -> list[str]:
    """Documents you attached (data URLs, ≤20 MB each) → files in the conversation's folder."""
    import base64
    import re as _re
    out = []
    for i, f in enumerate((files or [])[:6]):
        m = _re.match(r"data:[^;,]*(;[^,]*)?;base64,(.+)", str(f.get("data") or ""), _re.S)
        if not m:
            continue
        raw = base64.b64decode(m.group(2), validate=False)
        if len(raw) > 20_000_000:
            continue
        d = Path(ws) / "uploads"
        d.mkdir(parents=True, exist_ok=True)
        name = _re.sub(r"[^\w.\-]", "_", str(f.get("name") or f"file-{i + 1}"))[:80] or f"file-{i + 1}"
        p = d / f"{int(time.time())}-{i + 1}-{name}"
        p.write_bytes(raw)
        out.append(str(p))
    return out


def classify(text: str) -> tuple[str, str]:
    """(category, why) by rules; no model call, so it costs nothing and never waits."""
    hits = {cat: len(rx.findall(text or "")) for cat, rx in RULES}
    for cat in ("code", "office"):                       # specific kinds of work win over "serious"
        if hits[cat] and hits[cat] >= hits["serious"]:
            return cat, f"看起来是{'代码' if cat == 'code' else '办公'}问题"
    if hits["serious"]:
        return "serious", "需要分析或判断"
    if len((text or "").strip()) <= 80:
        return "quick", "简短的日常问题"
    return "serious", "较长、没有明显类型，按严肃问题处理"


def signals(text: str) -> int:
    """How many words in the text say what kind of work it is (0: a follow-up such as "再短一点" or "继续")."""
    return sum(len(rx.findall(text or "")) for _, rx in RULES)


def manager_order(names: list[str]) -> list[str]:
    """Prefer the worker that serves the manager model."""
    preferred = "codex"
    if preferred in names:
        return [preferred, *(name for name in names if name != preferred)]
    return names


class AgentRouter:
    def __init__(self, rt: "Runtime", pool: AgentPool | None = None):
        self.rt = rt
        self.pool = pool or AgentPool(rt)
        self.cfg = self.pool.cfg["routing"]
        self.quota_deadline: float | None = None

    # -------------------------------------------------------------- choosing

    def last_turn(self, user, conversation: str) -> dict | None:
        """Who answered this conversation last, and what kind of question it was (from the latest chat run)."""
        from sqlalchemy import select

        from pga.db.models import AgentRun
        conv = str(conversation)[:80]
        agent = AgentRun.data["agent"].as_string()
        row = self.rt.session.execute(select(
            agent,
            AgentRun.data["category"].as_string(),
            AgentRun.data["requested_model"].as_string(),
            AgentRun.data["model"].as_string(),
        ).where(
            AgentRun.user_id == user.id, AgentRun.workflow == "ask", AgentRun.adapter == "pool",
            AgentRun.status == "SUCCEEDED", AgentRun.data["conversation"].as_string() == conv,
            agent.in_(self.pool.adapters)).order_by(AgentRun.started_at.desc()).limit(1)).first()
        return {"agent": row[0], "category": row[1], "model": row[2] or row[3]} if row else None

    def quota(self, name: str) -> quotas.Quota:
        """Each agent's quota is looked up once per router (one request): ranking asks for it again per category."""
        memo = self.__dict__.setdefault("_quota_memo", {})
        if name not in memo:
            ad = self.pool.adapters.get(name)
            memo[name] = quotas.for_agent(self.rt.session, name, self.pool.cfg["agents"].get(name, {}), ad.type if ad else "",
                                          deadline=self.quota_deadline)
        return memo[name]

    def category_of_task(self, kind: str) -> str | None:
        for cat, kinds in (self.cfg.get("task_kinds") or {}).items():
            if kind in (kinds or []):
                return cat
        return None

    def rank(self, category: str, now: datetime | None = None, user_id=None, *, manager_codex: bool = False) -> list[dict]:
        cats = self.cfg.get("categories") or {}
        prefer = list((cats.get(category) or {}).get("prefer") or [])
        extra = [n for n, a in self.pool.cfg["agents"].items() if category in (a.get("capabilities") or []) and n not in prefer]
        w_pref, w_q, w_s, w_c, w_r = MODES.get(self.cfg.get("mode", "performance"), MODES["performance"])
        spent = self.pool.spent_today(now)
        try:
            liked = rating_table(self.rt, user_id).get(category, {})
        except Exception:  # noqa: BLE001 - ratings only nudge the order
            liked = {}
        try:                                                  # the arena: blind reviews and the versions you picked (agents/council.py)
            from pga.agents.council import elo_bonus
            from pga.db.models import User as _U
            arena = elo_bonus(self.rt.session.get(_U, user_id) if user_id else None)
        except Exception:  # noqa: BLE001
            arena = {}
        out = []
        for i, name in enumerate(["codex", "antigravity"] if manager_codex else prefer + extra):
            if name not in self.pool.adapters:
                continue
            a = self.pool.cfg["agents"][name]
            t = a.get("traits") or {}
            q = self.quota(name)
            pref = (len(prefer) - i) / len(prefer) if name in prefer else 0.0
            rem = q.remaining if q.remaining is not None else 0.7
            good, bad = liked.get(name, [0, 0])
            fb = 1.5 * (good - bad) / (good + bad + 2)        # your marks on its answers to this kind of question
            score = (w_pref * pref + w_q * (t.get("quality", 3) / 5) + w_s * (t.get("speed", 3) / 5)
                     - w_c * (t.get("cost", 3) / 5) + w_r * rem + fb + 0.5 * arena.get(name, 0.0))
            ok, why_not = self.pool.usable(name, spent)
            if ok and (reason := q.unavailable_reason(float(self.cfg.get("min_remaining", 0.1)))):
                ok, why_not = False, reason
            out.append({"agent": name, "role": a.get("role", ""), "usable": ok, "why_not": why_not, "score": round(score, 3),
                        "preference": prefer.index(name) + 1 if name in prefer else None, "remaining": q.remaining,
                        "quota": q.as_dict(), "has_account_quota": self.pool.adapters[name].type == "antigravity_local", "traits": t, "rated": [good, bad]})
        out.sort(key=lambda x: (not x["usable"], -x["score"]))
        label = (cats.get(category) or {}).get("label", category)
        for x in out:
            x["why"] = (f"{label} → {x['agent']}" + (f"（偏好第 {x['preference']}" if x["preference"] else "（能力匹配")
                        + (f"，剩余 {x['remaining'] * 100:.0f}%" if x["remaining"] is not None else "")
                        + (f"，你的评价 +{x['rated'][0]}/-{x['rated'][1]}" if any(x["rated"]) else "") + "）")
        return out

    def route(self, category: str) -> list[str]:
        return [x["agent"] for x in self.rank(category) if x["usable"]]

    def fast_candidates(self, now: datetime | None = None, *, images: bool = False) -> list[dict]:
        """Ordered fast-response targets for the 'fast' (快速) tier.

        Honors user-configured `routing.fast.targets` (enabled items in exact order),
        then falls back to usable agents in the `quick` category if needed.
        """
        from pga.agents.options import options as agent_options
        spent = self.pool.spent_today(now)
        min_rem = float(self.cfg.get("min_remaining", 0.1))
        out: list[dict] = []
        seen: set[tuple[str, str]] = set()

        def usable_fast(name: str) -> bool:
            if name not in self.pool.adapters:
                return False
            ok, _ = self.pool.usable(name, spent)
            if not ok:
                return False
            if self.quota(name).unavailable_reason(min_rem):
                return False
            if images:
                ad = self.pool.adapters[name]
                if not agent_options(name, ad, self.pool.cfg["agents"][name], self.rt).get("images"):
                    return False
            return True

        for target in fast_targets(self.pool.cfg):
            if not target.get("enabled", True):
                continue
            name = target["agent"]
            model = target.get("model") or ""
            effort = target.get("effort") or ""
            if effort == "fast":
                effort = ""
            if (name, model) in seen or not usable_fast(name):
                continue
            seen.add((name, model))
            out.append({"agent": name, "model": model, "effort": effort})
        if not out:
            for row in self.rank("quick", now):
                name = row["agent"]
                if not row.get("usable") or (name, "") in seen:
                    continue
                if images:
                    ad = self.pool.adapters[name]
                    if not agent_options(name, ad, self.pool.cfg["agents"][name], self.rt).get("images"):
                        continue
                seen.add((name, ""))
                out.append({"agent": name, "model": "", "effort": ""})
        return out[:4]

    # -------------------------------------------------------------- the agent chat

    def _resume_context(self, user, conversation: str, name: str, conv: str, text: str) -> dict:
        """Catch up a native session from durable chat records, not the UI's short tail.

        The checkpoint lives on the successful run in the same DB transaction as
        its answer. Unknown/legacy sessions replay history once rather than guess.
        """
        sid = links.thread_for(name, conv) or links.session_for(name, conv)
        if not sid or user is None:
            return {}
        from pga.chats import history, runs_of
        rows = runs_of(self.rt, user.id, str(conversation)[:80])
        checkpoint = next((str(r.id) for r in reversed(rows)
                           if r.status == "SUCCEEDED" and (r.data or {}).get("agent") == name
                           and (r.data or {}).get("native_session") == sid), None)
        turns = history(self.rt, user, str(conversation)[:80])
        if checkpoint:
            positions = [i for i, t in enumerate(turns) if t.get("run") == checkpoint]
            if positions:
                turns = turns[positions[-1] + 1:]
        if turns:
            summary, turns = compact_history(turns, text, summarize=partial(summarize_history, self.rt, user.id, conversation))
            missed = "\n".join(f"{'User' if t.get('role') == 'user' else 'Assistant'}: {t.get('text') or ''}" for t in turns)
            text = ("Chat updates since this session last answered (historical context):\n"
                    + (summary + "\n" if summary else "") + missed + "\n\nNow the user says:\n" + text)
        return {"session": sid, "text": text}

    def ask(self, user: "User | None", text: str, agent: str = "auto", history: list[dict] | None = None,
            now: datetime | None = None, category: str | None = None, conversation: str | None = None,
            context: str | None = None, model: str | None = None, effort: str | None = None,
            images: list[dict] | None = None, files: list[dict] | None = None, translate: bool = False,
            project=None, tail: str | None = None, access: str | None = None, folder: str | None = None,
            read_dirs: list[str] | None = None, mcp: bool = False, web: bool = False, earlier: str | None = None,
            failover: bool = False, fallback: list[str] | None = None, manager_task_id: str = "", replay_run=None, needs_code: bool | None = None,
            manager_effort: str | None = None, auto_recommend: bool = False, manager_manual_model: bool = False, preview_request_id: str = "") -> dict:
        """`conversation` keeps one thread/session per agent. Resumed sessions receive missing
        chat turns before the new message; fresh sessions receive the recent history.

        `model` / `effort` are what you picked for a named agent (its own default otherwise); `images` are pictures
        you attached ({name, data: data URL}) — only agents that take images are asked. `files` are documents (PDF, Word,
        Excel, PowerPoint, text, code): read here and given to the agent as text (an agent that opens files gets the path too).

        `failover` (a manager's task): a named agent that fails — an error, or an answer that is only an error message
        (`bad_answer`) — hands the task on: first to `fallback` (the manager's own next choices), then down your ranking
        for the task's kind, like a router's fallback chain (LiteLLM's `fallbacks`, OpenRouter's `models` list)."""
        from pga.agents.options import options as agent_options
        from pga import project_context, qa_pool
        composer_effort = effort or ""
        startup_deadline = time.monotonic() + 30.0
        target = re.fullmatch(r"chat:device-([0-9a-f]{32})-codex", conversation or "")
        remote = None
        if user is not None and conversation:
            from pga.agents.access import effective_access
            remote = effective_access(user, conversation).get("remote_workspace")
        workspace_peer = remote["peer"] if remote else target[1] if target else None
        if workspace_peer:
            if agent not in ("codex", "auto") or getattr(self.pool.adapters.get("codex"), "type", "") != "codex_local":
                raise ValueError("设备工作区需要发起端的 Codex CLI")
            if files or images or project or replay_run or manager_task_id:
                raise ValueError("请在设备工作区直接发送文字任务")
            agent, failover, auto_recommend = "codex", False, False
            folder, mcp = None, False
            if effort == "fast":
                effort = None
        managed = bool(manager_task_id or qa_pool.summary_of(conversation)
                       or (user is not None and project_context.scope_of(user, conversation)))
        ordinary_chat = bool(conversation and not (manager_task_id or failover or project_context.is_manager(conversation)
                                                   or qa_pool.summary_of(conversation)))
        if effort == "default":
            effort = None
        fast_mode = effort == "fast"
        # Capture the user's choice before automatic routing fills in a baseline.
        manual_effort = bool(effort) and not manager_effort and not fast_mode
        if category and category not in (self.cfg.get("categories") or {}):
            raise ValueError(f"unknown category {category!r}")
        cat, cwhy = ("quick", "快速档位") if fast_mode else ((category, "你在这一类里提问") if category else classify(text))
        if failover and needs_code is None:
            if fast_mode:
                needs_code = False
            else:
                from pga.manager_dispatch import needs_code as infer_needs_code
                needs_code = infer_needs_code({"text": text, "kind": cat})
        auto_recommend = auto_recommend and agent == "auto" and not failover and not fast_mode
        if auto_recommend:
            from pga.manager_dispatch import step_effort
            manager_effort = effort or step_effort({"text": text, "kind": cat})
        prefer_codex = bool(failover and needs_code and not fast_mode)
        if prefer_codex:
            cat = "code"
        sticky_agent = None
        sticky_model = None
        ranked = []
        fast_specs: list[dict] = []
        if fast_mode:
            fast_specs = self.fast_candidates(now, images=bool(images))
            matches_default = (
                not agent
                or agent == "auto"
                or (bool(fast_specs) and agent == fast_specs[0]["agent"] and (not model or model == fast_specs[0].get("model")))
            )
            if matches_default:
                order = [spec["agent"] for spec in fast_specs]
                why = (f"快速档位 → {order[0]}" + (f"（失败时依次换 {'、'.join(order[1:])}）" if len(order) > 1 else "")
                       if order else "快速档位没有可用的模型")
            else:
                if agent not in self.pool.adapters:
                    raise ValueError(f"unknown agent {agent!r}")
                ad = self.pool.adapters[agent]
                catalog = agent_options(agent, ad, self.pool.cfg["agents"][agent], self.rt)
                if images and not catalog.get("images"):
                    raise ValueError(f"{agent} 不能看图片：换一个能看图的 agent（ChatGPT、Claude、WorkBuddy），或去掉图片")
                configured = next(
                    (t for t in fast_targets(self.pool.cfg)
                     if t["agent"] == agent and (not model or not t.get("model") or t.get("model") == model)),
                    None,
                )
                resolved_effort = (configured.get("effort") or "") if configured else ""
                if resolved_effort == "fast":
                    resolved_effort = ""
                if not resolved_effort:
                    chosen_model = model or catalog.get("default_model") or ""
                    model_info = next((m for m in catalog.get("models") or [] if m.get("id") == chosen_model), None)
                    supported = [e.get("id") for e in (model_info or {}).get("efforts") or []]
                    resolved_effort = next((lvl for lvl in ("none", "off", "minimal", "low") if lvl in supported), "")
                fast_specs = [{"agent": agent, "model": model or "", "effort": resolved_effort}]
                order = [agent]
                why = f"快速档位 · 你指定了 {agent}"
            model = None
            effort = None
        elif agent and agent != "auto":
            if agent not in self.pool.adapters:
                raise ValueError(f"unknown agent {agent!r}")
            order, why = [agent], f"你指定了 {agent}"
            if images and not agent_options(agent, self.pool.adapters[agent], self.pool.cfg["agents"][agent], self.rt)["images"]:
                raise ValueError(f"{agent} 不能看图片：换一个能看图的 agent（ChatGPT、Claude、WorkBuddy），或去掉图片")
            if failover and not manager_manual_model:             # the manager's pick first, then its next choices, then your ranking
                ranked = self.rank(cat, now, user.id if user is not None else None, manager_codex=agent == "codex" or (managed and agent == "antigravity"))
                usable = [x["agent"] for x in ranked if x["usable"]]
                tools = project is not None or folder or web or access in ("write", "full")
                nxt = [n for n in [*(fallback or []), *usable] if n in self.pool.adapters and n != agent and n in usable
                       and not (tools and self.pool.adapters[n].type == "llm")
                       and not (images and not agent_options(n, self.pool.adapters[n], self.pool.cfg["agents"][n], self.rt)["images"])]
                order = [agent, *manager_order(list(dict.fromkeys(nxt)))][:4]
                why = f"管理员指定了 {agent}" + (f"（失败时依次换 {'、'.join(order[1:])}）" if len(order) > 1 else "")
        else:
            ranked = self.rank(cat, now, user.id if user is not None else None, manager_codex=managed or failover or auto_recommend)
            order = [x["agent"] for x in ranked if x["usable"]]
            if project is not None or folder or web or access in ("write", "full"):   # files or the web: agents with tools
                order = [n for n in order if self.pool.adapters[n].type != "llm"]
            if images:                                    # pictures: only agents that can see them
                order = [n for n in order if agent_options(n, self.pool.adapters[n], self.pool.cfg["agents"][n], self.rt)["images"]]
            if failover or managed:
                order = manager_order(order)
            order = order[:3]
            why = (next(x["why"] for x in ranked if x["agent"] == order[0]) if order else "没有可用的 agent") + f" · {cwhy}" + (" · 带图片" if images else "")
            prev = self.last_turn(user, conversation) if conversation and user is not None and not category and not failover else None
            if prev:     # once a conversation has a model/agent, keep it unless the user manually specifies another
                name = prev["agent"]
                ad = self.pool.adapters[name]
                tools = project is not None or folder or web or access in ("write", "full")
                usable = {x["agent"] for x in ranked if x["usable"]}
                if name not in usable and prev.get("category") in (self.cfg.get("categories") or {}):   # ranked for what it answered before
                    usable |= {x["agent"] for x in self.rank(prev["category"], now, user.id) if x["usable"]}
                if name not in usable and self.pool.usable(name, self.pool.spent_today(now))[0]:
                    q = self.quota(name)
                    if not q.unavailable_reason(float(self.cfg.get("min_remaining", 0.1))):
                        usable.add(name)
                ok = (name in usable and not (tools and ad.type == "llm")
                      and not (images and not agent_options(name, ad, self.pool.cfg["agents"][name], self.rt)["images"]))
                if ok:
                    order = [name, *[n for n in order if n != name]][:3]
                    why = f"接着这段对话上一轮的 {name}" + (f" · {cwhy}" if signals(text) else "")
                    sticky_agent = name
                    sticky_model = prev.get("model") or None
                    if not signals(text) and prev.get("category") in (self.cfg.get("categories") or {}):
                        cat = prev["category"]                  # "再短一点" is still the kind of question it follows
            model = None                                 # a model belongs to one agent
            if not failover and not manual_effort:
                effort = None                            # automatic agent selection retains explicit effort
        lang = _reader_lang(user)
        asked = text                                       # what you typed (kept for the record and the screen)
        if translate and user is not None:                 # 翻译: the agent hears English, you read your own language
            try:
                text = self.rt.gateway.to_canonical(text, user.id)[0] or text
            except Exception:  # noqa: BLE001 - untranslated is better than nothing
                pass
        if history is None and user is not None and str(conversation or "").startswith("chat:"):
            from pga.chats import history as chat_history
            history = chat_history(self.rt, user, conversation)
        conv = f"{user.id if user else 'anon'}:{str(conversation)[:80]}" if conversation else None
        said_tail = f"\n\n{tail}" if tail else ""             # for this message only: after the question, so the opening stays cached
        seed = links.seed_for(conv) if conv else None       # a past conversation that could not be resumed: its summary or text
        if seed:
            earlier = f"{seed}\n\n{earlier}" if earlier else seed
        summarize = partial(summarize_history, self.rt, user.id if user else None, conversation)
        original_step = None
        if replay_run is not None:
            from sqlalchemy import select
            from pga.db.models import AgentRun
            original_step = self.rt.session.scalar(select(AgentRun).where(
                AgentRun.parent_id == replay_run.id, AgentRun.agent == agent).order_by(AgentRun.started_at.desc()).limit(1))
            if ((replay_run.data or {}).get("images") or (replay_run.data or {}).get("attachments")) and not (
                    original_step and (original_step.data or {}).get("question_input")):
                raise ValueError("这条旧提问没有保存可重放的附件，请重新附上后发送")
        run_id, t0, steps, rejected = uuid.uuid4(), utcnow(), [], {}
        result_text, used, docs, attached = "", None, files, []
        files = []
        dispatch_reports = []
        # Choosing a reasoning level does not opt out of the manager's model policy.
        automatic = (managed or auto_recommend) and not manager_manual_model and not fast_mode
        if ordinary_chat and agent != "auto" and model:
            automatic = False
        target_effort = effort or manager_effort or "medium"
        if managed and target_effort in ("none", "minimal"):
            target_effort = "low"
        for idx, name in enumerate(order):
            if failover and time.monotonic() >= startup_deadline:
                rejected[name] = "管理员派发超过 30 秒，启动失败"
                break
            ad = self.pool.adapters[name]
            if fast_mode:
                spec = fast_specs[idx]
                model = spec.get("model") or (self.rt.router.model_for(1) if ad.type == "llm" else None)
                effort = spec.get("effort") or None
            if not fast_mode and manager_task_id and folder and needs_code and ad.type == "llm":
                if manager_manual_model:
                    raise ValueError(f"{name} 无法读取本地源码。请选择能访问项目文件的执行模型。")
                rejected[name] = "无法读取本地源码"
                continue
            if automatic:
                from pga.agents.options import manager_choice
                choices = agent_options(name, ad, self.pool.cfg["agents"][name], self.rt)
                choice = manager_choice(choices, target_effort, images=bool(images), strict=manual_effort,
                                        preferred=sticky_model if name == sticky_agent else None)
                if choice is None:
                    rejected[name] = "没有匹配任务输入和推理强度的模型"
                    continue
                model, effort = choice
            elif sticky_agent and name == sticky_agent and sticky_model:
                model = sticky_model
                effort = target_effort if manual_effort else effort
            perms = WORKSPACE_WRITE if cat == "office" and ad.type == "codebuddy_local" else READ_ONLY
            if access in ACCESS:                          # what you set for this conversation (the button by the composer)
                perms = ACCESS[access]
            home = links.cwd_for(name, conv) if conv and not folder and project is None else None
            ws = folder or home or (project.path if project is not None else None)
            if not ws:
                ws = self.pool.conversation_workspace(name, conv) if conv else self.pool._workspace(run_id, "ask", name)
            if project is not None:                       # the work happens in your project, whichever agent does it
                perms = ACCESS[access] if access in ACCESS else (FULL if project.full_access else READ_ONLY)
            before = time.time()
            pics = _save_images(images, ws)
            said = text
            if docs:                                      # documents: their text goes with the question
                from pga.agents.files import attachments_block
                paths = _save_files(docs, ws)
                block, attached = attachments_block(paths)
                said = f"{text}\n\n{block}"
            meta = {"category": cat, "workflow": "chat",
                    **({"preview_request_id": preview_request_id} if preview_request_id else {}),
                    **({"workspace_peer": workspace_peer} if workspace_peer else {}),
                    **({"workspace_path": remote["path"]} if remote else {}),
                    "manager_activity": {"manager_task_id": manager_task_id, "id": str(run_id), "user_id": str(user.id) if user else "", "key": str(conversation or "")[:80], "text": asked, "at": t0.isoformat(), "requested_effort": "fast" if fast_mode else (effort or "")},
                    "new_text": said + said_tail, **({"conversation": conv} if conv else {}), **({"mcp": bool(mcp)} if access or mcp else {}), **({"model": model} if model else {}),
                    **({"read_dirs": [d for d in read_dirs if isinstance(d, str) and os.path.isdir(d)]} if read_dirs else {}),
                    **({"translate": _live_translator(self.rt, lang)} if translate else {}),
                    **({"project": {"id": str(project.id), "name": project.name, "path": project.path}} if project is not None else {}),
                    **({"effort": effort} if effort else {}), **({"images": pics} if pics else {})}
            if ordinary_chat or automatic or manager_manual_model or (sticky_agent and name == sticky_agent and sticky_model):
                meta["lock_model"] = True
            if manual_effort:
                meta["lock_effort"] = True
            if failover:
                meta.update(manager_failover=True, manager_start_deadline=startup_deadline, dispatch_reports=dispatch_reports)
            session_conv = conv
            if ordinary_chat:
                from pga.llm import antigravity
                selected = model or self.pool.cfg["agents"][name].get("model") or ""
                if not selected and ad.type in ("codex_local", "gemini_local", "antigravity_local", "hermes_local", "dsh_acp", "claude_local", "codebuddy_local"):
                    selected = agent_options(name, ad, self.pool.cfg["agents"][name], self.rt).get("default_model") or ""
                if ad.type == "antigravity_local":
                    base, _, level = selected.rpartition("-")
                    if level in antigravity.LEGACY_MODELS.get(base, ()):
                        selected = base
                session_conv = links.model_conversation(name, conv, selected)
                meta["native_chat_key"] = session_conv
            if remote:
                import hashlib
                location = hashlib.sha256((workspace_peer + remote["path"]).encode()).hexdigest()[:20]
                session_conv += ":remote:" + location
                meta["native_chat_key"] = session_conv
            source_data = (original_step.data or {}) if original_step and original_step.agent == name else {}
            saved = source_data.get("question_input")
            if conv and not saved:
                meta["resume_context"] = self._resume_context(user, conversation, name, session_conv, said + said_tail)
            if not saved:
                # A native session already has its history. Only its missing turns
                # need the model. Keep a cheap full fallback for a lost session.
                summary, hist = compact_history(history or [], text, earlier or "",
                                                summarize=None if meta.get("resume_context") else summarize)
                meta["history"] = hist
                if summary:
                    meta["earlier"] = summary
            own = str(self.pool.cfg["agents"][name].get("instructions") or "").strip()   # what you told this agent on its profile
            system = ASK_SYSTEM + (f"\n\n<your_standing_instructions_for_this_agent>\n{own}\n</your_standing_instructions_for_this_agent>" if own else "") + (
                f"\n\n{context}" if context else "") + (_project_note(project, ad.type, perms) if project is not None else "") + (
                "\n\nThe user's message was translated into English for you. Reply in English; it is translated back." if translate else "")
            # Keep only model inputs. Never copy mutable session IDs, permissions, or live task state into a fork.
            if saved:
                system = saved["system"]
                for field in ("new_text", "history", "earlier", "images"):
                    if field in saved:
                        meta[field] = saved[field]
                    else:
                        meta.pop(field, None)
                pics = meta.get("images", [])
                if any(not Path(path).is_file() for path in pics):
                    raise ValueError("原提问的图片已移走，请重新附上后发送")
                attached = replay_run.data.get("attachments", [])
            convo = "".join(f"{'User' if h.get('role') == 'user' else 'Assistant'}: {h['text']}\n" for h in meta.get("history", []))
            prompt_now = (f"Earlier in this chat:\n{convo}\nNow the user says:\n" if convo else "") + meta["new_text"]
            if meta.get("earlier"):
                prompt_now = f"{meta['earlier']}\n\n{prompt_now}"
            if source_data.get("thread"):
                meta["fork_before"] = {"thread": source_data["thread"], "turn": source_data.get("turn_id")}
                if not source_data.get("turn_id"):
                    meta["fork_before"].update(question=replay_run.prompt, prompt=original_step.prompt, answer=original_step.output)
            # Every entry point (tree, regeneration, manager, ordinary chat) may
            # hold preference writes. Never hold their transaction while a tool
            # waits for the user's approval in a separate request.
            self.rt.session.commit()
            step = self.pool._call(name, self.pool._task(name, prompt_now, system=system, kind=cat, workspace=ws, permissions=perms,
                                                         timeout_s=None, want_json=False, meta=meta), "run")
            if user is not None and conversation:
                step.result.data["question_input"] = {"system": system, **{
                    k: meta[k] for k in ("new_text", "history", "earlier", "images") if k in meta}}
            steps.append(step)
            if step.result.status == "STOPPED":            # you stopped it: no other agent takes over
                result_text, used = step.result.text, name if step.result.ok else None
                break
            bad = bad_answer(step.result.text) if step.result.ok and (failover or (len(order) > 1 and name != order[-1])) else None   # a manager's task: never "done" on an error message
            if bad:                                       # "ok", but only an error message: the next agent takes the task
                rejected[name] = bad
                step.result.ok, step.result.status, step.result.error = False, "FAILED", bad
            if failover and not step.result.ok:
                index = order.index(name)
                dispatch_reports.append({"agent": name, "error": step.result.error or step.result.status,
                                         "to": order[index + 1] if index + 1 < len(order) else None})
            if step.result.ok:
                result_text, used = step.result.text, name
                if workspace_peer:
                    files = []  # Tool results name files on the execution device.
                elif project is not None or folder or home:    # a real folder: only what changed there, not a full walk
                    from pga.projects import changed_files
                    files = changed_files(project.path if project is not None else folder or home, before - 1)
                else:
                    files = [str(p) for p in Path(ws).rglob("*") if p.is_file() and not p.name.startswith(".") and "uploads" not in p.parts
                             and p.stat().st_mtime >= before - 1][:20]              # what this answer wrote
                break
        original = None
        if translate and result_text and user is not None:  # the settled answer, translated whole (the live one was by paragraph)
            try:
                original, result_text = result_text, self.rt.gateway.render(result_text, lang, user.id).text or result_text
            except Exception:  # noqa: BLE001
                original = None
        recorded_effort = "fast" if fast_mode else ((steps[-1].result.data or {}).get("effort") or effort if used else None)
        recorded_requested = "fast" if fast_mode else effort
        if not used:
            rejected.update((s.result.agent, s.result.error or s.result.status) for s in steps)
            if not order:
                rejected.update((row["agent"], row["why_not"]) for row in ranked if row.get("why_not"))
        errors = "; ".join(f"{name}: {reason}" for name, reason in rejected.items())
        res = PoolResult(bool(used), result_text, "ask", "single",
                         {"agent": used, "category": cat, "why": why, "files": files, "tried": order,
                          "model": steps[-1].result.model if used else None, "effort": recorded_effort,
                          **({"composer_effort": composer_effort} if ordinary_chat else {}),
                          **({"requested_model": model} if model else {}), **({"requested_effort": recorded_requested} if recorded_requested else {}),
                          "images": len(pics) if steps else 0, "attachments": attached,
                          "dispatch_reports": dispatch_reports, "manager_task_id": manager_task_id,
                          "start_check": next((s.result.data.get("start_check") for s in reversed(steps) if s.result.data.get("start_check")), None),
                          **({"project": {"id": str(project.id), "name": project.name, "full": bool(project.full_access)}} if project is not None else {}),
                          **({"translated": True, "original": original[:50000], "sent": text[:20000]} if original else {}),
                          "stopped": bool(steps and steps[-1].result.status == "STOPPED"),
                          **({"conversation": str(conversation)[:80]} if conversation else {})}, steps,
                         error=None if used else errors[:800] or "当前没有可用的执行者")
        res.run_id = run_id
        if seed and res.ok:                                # read once: from now on the conversation's own session holds it
            links._put("seeds", conv, None)
        if res.ok and steps and steps[-1].result.session_id and not res.data.get("stopped"):
            res.data["native_session"] = steps[-1].result.session_id
        steering = [x for step in steps for x in (step.result.data or {}).get("steering", [])]
        if steering:
            res.data["steering"] = steering
        if res.ok and conversation and not str(conversation).startswith("chat:pm-") and not res.data["stopped"]:
            res.data["result_unread"] = True
        self.pool._record(res, asked, user, None, None, t0)
        last = steps[-1].result if steps else None
        return {"ok": res.ok, "agent": used, "category": cat, "why": why, "text": result_text, "error": res.error,
                "dispatch_reports": dispatch_reports, "files": files, "tried": [{"agent": s.result.agent, "status": s.result.status, "error": s.result.error} for s in steps],
                "duration_s": round((utcnow() - t0).total_seconds(), 1), "cost_usd": last.cost_usd if last else None,
                "run_id": str(run_id), "model": res.data.get("model"), "effort": res.data.get("effort"),
                "stopped": res.data.get("stopped"), "attachments": attached,
                "original": original, "sent": text if translate and text != asked else None, "project": res.data.get("project")}

    # -------------------------------------------------------------- long-term work

    def delegate(self, kind: str, tier: int, system: str, messages: list[dict[str, str]], max_tokens: int) -> "LLMResult | None":
        if not (self.cfg.get("enabled") and self.cfg.get("long_tasks")):
            return None
        cat = self.category_of_task(kind)
        if cat is None or cat == "quick":
            return None
        want_json = "json" in (system or "").lower() or "json" in (messages[-1].get("content", "") if messages else "").lower()[-400:]
        prompt = "\n\n".join(([f"<instructions>\n{system}\n</instructions>"] if system else [])
                             + [m["content"] if len(messages) == 1 else f"[{m['role']}]\n{m['content']}" for m in messages])
        from pga.agent.common import ModelOutputError, parse_json
        from pga.llm.router import LLMResult
        run_id, t0, steps, tried = uuid.uuid4(), utcnow(), [], 0
        order = self.route(cat)
        member = self._team_member(kind)
        if member and member in self.pool.adapters and self.pool.usable(member, self.pool.spent_today())[0]:
            order = [member] + [n for n in order if n != member]       # the aim's own teammate for this kind of work
        keep = set(self.cfg.get("keep_for_me") or [])
        order = [n for n in order if self.pool.adapters[n].type not in keep and n not in keep]   # your subscriptions stay yours
        for name in order:
            ad = self.pool.adapters[name]
            if ad.type == "llm":                     # PGA's own model is next in line: let the router call it directly
                break
            if tried >= 2:
                break
            tried += 1
            step = self.pool._call(name, self.pool._task(name, prompt, system="", kind=cat, workspace=self.pool._workspace(run_id, f"task-{kind}", name),
                                                         permissions=READ_ONLY, timeout_s=None, want_json=want_json,
                                                         meta={"category": cat, "task_kind": kind, "workflow": "long-term"}), "run")
            steps.append(step)
            ok = step.result.ok and step.result.text.strip()
            if ok and want_json:
                try:
                    parse_json(step.result.text)
                except ModelOutputError:
                    step.result.ok, step.result.status, step.result.error = False, "FAILED", "reply was not the JSON the task needs"
                    ok = False
            if ok:
                self._log(run_id, kind, cat, steps, True, step.result.text, t0)
                return LLMResult(text=step.result.text, input_tokens=0, output_tokens=0, model=f"{name}:{step.result.model or 'agent'}",
                                 provider=name, tier=tier)
        if steps:
            self._log(run_id, kind, cat, steps, False, "", t0)
        return None

    def _team_member(self, kind: str) -> str | None:
        from pga.llm.router import CURRENT_RESP
        from pga.teams import TASK_ROLE, TeamService
        rid, role = CURRENT_RESP.get(), TASK_ROLE.get(kind)
        if not rid or not role:
            return None
        from pga.db.models import Aim, Responsibility
        r = self.rt.session.get(Responsibility, rid)
        aim = self.rt.session.get(Aim, r.aim_id) if r is not None and r.aim_id else None
        if aim is None:
            return None
        try:
            return TeamService(self.rt).member(aim, role)
        except Exception:  # noqa: BLE001 - the team is a preference, routing still works without it
            return None

    def _log(self, run_id: uuid.UUID, kind: str, cat: str, steps: list, ok: bool, text: str, t0: datetime) -> None:
        res = PoolResult(ok, text, f"task:{kind}"[:40], "single", {"category": cat, "agent": steps[-1].result.agent if ok else None}, steps,
                         error=None if ok else "; ".join(f"{s.result.agent}: {s.result.error}" for s in steps)[:800] + " → PGA 自己的模型接手")
        res.run_id = run_id
        self.pool._record(res, f"[{kind}] (long-term work)", None, None, None, t0)


def make_delegate(rt: "Runtime"):
    """The hook the Runtime installs on its LLM router. Cheap when routing is off or the kind stays on our model."""
    def delegate(kind: str, tier: int, system: str, messages: list[dict[str, str]], max_tokens: int) -> Any:
        cfg = load()["routing"]
        if not (cfg.get("enabled") and cfg.get("long_tasks")):
            return None
        if not any(kind in (v or []) for c, v in (cfg.get("task_kinds") or {}).items() if c != "quick"):
            return None
        return AgentRouter(rt).delegate(kind, tier, system, messages, max_tokens)
    return delegate
