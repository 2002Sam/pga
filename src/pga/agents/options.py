"""What you can choose when you talk to an agent: its models, its reasoning effort, and whether it takes images.

Read from each agent itself where it can say: Codex's app server lists its models with their efforts and input
kinds (`model/list`); Claude Code and CodeBuddy report their session model capabilities; DeepSeek Harness advertises ACP options.
API workers use the active provider's catalog. Cached for ten minutes.
"""

from __future__ import annotations

import json
import select
import subprocess
import time
import threading
import os
import tempfile
import tomllib
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pga.llm import antigravity

if TYPE_CHECKING:
    from pga.agents.base import Adapter

_CACHE: dict[str, tuple[float, dict, dict]] = {}
_LOCKS: dict[str, threading.Lock] = {}
TTL = 600
CLAUDE_MODELS = [("fable", "Claude Fable（最新最强）"), ("opus", "Claude Opus"), ("sonnet", "Claude Sonnet"), ("haiku", "Claude Haiku（快）")]
GEMINI_MODELS = [
    ("auto", "Auto（Gemini CLI 自动选模）"),
    ("gemini-3.1-pro-preview", "Gemini 3.1 Pro Preview"),
    ("gemini-3.5-flash", "Gemini 3.5 Flash"),
    ("gemini-3.1-flash-lite", "Gemini 3.1 Flash-Lite"),
    ("gemini-2.5-pro", "Gemini 2.5 Pro"),
    ("gemini-2.5-flash", "Gemini 2.5 Flash"),
]
EFFORT_ZH = {"fast": "快速", "on": "开启", "off": "关闭", "none": "关闭", "minimal": "极低", "low": "低", "medium": "中", "high": "高", "xhigh": "很高", "max": "最高", "ultra": "极限"}


def _session_models(ad) -> list[dict]:
    """Read SDK initialization metadata without sending a user turn."""
    exe = ad.exe()
    if not exe:
        return []
    request = {"type": "control_request", "request_id": "pga-models", "request": {"subtype": "get_available_models" if ad.type == "codebuddy_local" else "initialize"}}
    with tempfile.TemporaryDirectory(prefix="pga-options-") as cwd:
        try:
            proc = subprocess.Popen([exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"],
                                    cwd=cwd, env=ad.env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            return []
        try:
            proc.stdin.write(json.dumps(request).encode() + b"\n")
            proc.stdin.flush()
            end, pending = time.monotonic() + 8, b""
            while (remaining := end - time.monotonic()) > 0 and select.select([proc.stdout], [], [], remaining)[0]:
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    break
                pending += chunk
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if event.get("request_id") == "pga-models" or (event.get("response") or {}).get("request_id") == "pga-models":
                        metadata = (event.get("response") or {}).get("response") or {}
                        return metadata.get("rawModels") or metadata.get("models") or []
        except (OSError, ValueError):
            pass
        finally:
            proc.kill()
            proc.communicate()
    return []


def codex_defaults(env: dict | None = None) -> tuple[str | None, str | None]:
    home = Path((env or {}).get("CODEX_HOME") or os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    try:
        with (home / "config.toml").open("rb") as stream:
            config = tomllib.load(stream)
    except (OSError, tomllib.TOMLDecodeError):
        return None, None
    return config.get("model"), config.get("model_reasoning_effort")


def options(name: str, ad: "Adapter", cfg: dict, rt: Any = None) -> dict:
    # An API worker follows the current provider. Changing its endpoint or tier
    # map must invalidate the catalog even if the agent configuration is identical.
    cache_cfg = cfg
    if ad.type == "llm" and rt:
        provider = rt.router.provider
        cache_cfg = {"agent": cfg, "provider": provider.name, "endpoint": getattr(provider, "hostname", ""),
                     "tiers": rt.router.policy.tiers}
    with _LOCKS.setdefault(name, threading.Lock()):
        hit = _CACHE.get(name)
        if hit and time.monotonic() - hit[0] < (TTL if hit[1]["models"] else 15) and hit[2] == cache_cfg:
            return hit[1]
        out = _look(name, ad, cfg, rt)
        for m in out["models"]:
            m["efforts"] = [{"id": e, "label": EFFORT_ZH.get(e, e)} for e in m.get("efforts") or []]
        _CACHE[name] = (time.monotonic(), out, deepcopy(cache_cfg))
        return out


def manager_choice(catalog: dict, effort: str, *, images: bool = False, strict: bool = False,
                   preferred: str | None = None) -> tuple[str | None, str | None] | None:
    """Choose a compatible advertised model. An empty text catalog can use adapter defaults."""
    models = catalog.get("models") or []
    if not models:
        if images or strict:
            return None
        return catalog.get("default_model"), None

    default = catalog.get("default_model")
    candidates = []
    for model in models:
        mid = model.get("id")
        if "id" not in model or (images and not model.get("images")):
            continue
        levels = [level["id"] for level in model.get("efforts") or []]
        embedded = catalog.get("via") == "antigravity cli" and antigravity.has_embedded_effort(mid or "")
        exact = effort in levels or (embedded and mid.rpartition("-")[2] == effort)
        if strict and not exact:
            continue
        chosen = effort if exact else None
        if chosen is None and model.get("default_effort") in levels:
            chosen = model["default_effort"]
        priority = (bool(preferred) and mid == preferred, exact, mid == default)
        candidates.append((priority, (mid or None, chosen)))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def _look(name: str, ad: "Adapter", cfg: dict, rt: Any) -> dict:
    t = ad.type
    if t == "codex_local":
        dm, de = codex_defaults(cfg.get("env"))
        models = []
        reported_default = None
        try:
            from pga.agents.links import CodexServer
            rpc = CodexServer.get(ad).rpc
            records = []
            params = {}
            seen = set()
            while True:
                page = rpc.request("model/list", params, 30)
                records.extend(page.get("data") or [])
                cursor = page.get("nextCursor")
                if not cursor or cursor in seen:
                    break
                seen.add(cursor)
                params = {"cursor": cursor}
            for m in records:
                if m.get("hidden"):
                    continue
                if m.get("isDefault"):
                    reported_default = m["id"]
                models.append({"id": m["id"], "label": m.get("displayName") or m["id"],
                               "efforts": [e["reasoningEffort"] for e in m.get("supportedReasoningEfforts") or []],
                               "default_effort": m.get("defaultReasoningEffort"), "images": "image" in (m.get("inputModalities") or ["text"])})
        except Exception:  # noqa: BLE001 - without the list you can still talk; it uses the default
            pass
        default = cfg.get("model") or dm or reported_default or next((m["id"] for m in models), None)
        return {"models": models, "default_model": default, "default_effort": cfg.get("reasoning") or de,
                "images": any(m["images"] for m in models) if models else True, "via": "app-server"}
    if t in ("claude_local", "codebuddy_local"):
        # The manager dispatches workspace turns through the local CLI.
        models = {}
        for item in _session_models(ad):
            if item.get("disabled"):
                continue
            mid = item.get("value") or item.get("id")
            if not mid or mid == "default":
                continue
            efforts = item.get("supportedEffortLevels") or []
            if t == "codebuddy_local":
                reasoning = item.get("reasoning") or {}
                # Only publish levels confirmed for this model. A channel default is
                # usable even when the bridge does not enumerate its other levels.
                efforts = reasoning.get("supportedEfforts") or ([reasoning["effort"]] if reasoning.get("effort") else [])
            if item.get("supportsEffort") is False or item.get("supportsReasoning") is False:
                efforts = []
            label = item.get("displayName") or item.get("name") or mid
            models[mid] = {"id": mid, "label": label, "efforts": efforts, "images": item.get("supportsImages", True),
                           "default_effort": (item.get("reasoning") or {}).get("effort")}
            if t == "claude_local":
                models[mid]["api_model"] = item.get("resolvedModel")
                models[mid]["aliases"] = [v for v in (item.get("resolvedModel"), "fable" if label == "Fable" else None)
                                          if v and v != mid]
        if t == "codebuddy_local" and ad.exe():
            from pga.agents import acp_options
            # ACP exposes each model's allowed thought levels. Print mode accepts
            # the six numeric strength names via --effort; enabled means default.
            argv = [ad.exe(), "--serve", "--acp", "--host", "127.0.0.1", "--port", "0"]
            offered, _ = acp_options.discover_models(argv, ad.env(), "thought_level")
            for row in offered:
                mid = row["id"]
                model = models.setdefault(mid, row)
                model["efforts"] = [level for level in row["efforts"] if level in ("minimal", "low", "medium", "high", "xhigh", "max")]
                if row["default_effort"] in model["efforts"]:
                    model["default_effort"] = row["default_effort"]
        if not models and t == "claude_local":
            for mid, label in CLAUDE_MODELS:
                models[mid] = {"id": mid, "label": label, "efforts": [], "images": True}
        return {"models": list(models.values()), "default_model": cfg.get("model"), "default_effort": cfg.get("effort"),
                "images": any(m["images"] for m in models.values()), "via": "claude code" if t == "claude_local" else "codebuddy"}
    if t == "hermes_local":
        from pga.agents.hermes import EFFORTS, selection
        chosen = selection(cfg)
        model = chosen["model"]
        return {"models": [{"id": model, "label": model or "Hermes 默认模型", "efforts": list(EFFORTS), "images": False}],
                "default_model": model or None, "default_effort": chosen["effort"] or None,
                "images": False, "via": "hermes"}
    if t == "gemini_local":
        known: dict[str, str] = {}
        ordered: list[str] = []

        def _pretty_gemini_label(mid: str, raw_label: str = "", desc: str = "") -> str:
            if mid == "auto":
                if ":" in desc:
                    routed = desc.split(":", 1)[1].strip()
                    if routed:
                        return f"Auto（自动路由：{routed}）"
                return "Auto（Gemini CLI 自动选模）"
            if raw_label and raw_label != mid:
                return raw_label
            curated = dict(GEMINI_MODELS)
            if mid in curated:
                return curated[mid]
            parts = []
            for tok in mid.split("-"):
                if tok.lower() == "gemini":
                    parts.append("Gemini")
                elif tok.lower() == "gemma":
                    parts.append("Gemma")
                elif tok.lower() in ("pro", "flash", "lite", "preview", "ultra", "neon", "carbon", "customtools"):
                    parts.append(tok.capitalize())
                else:
                    parts.append(tok)
            return " ".join(parts)

        live_models: list[dict[str, str]] = []
        try:
            from pga.llm import catalog
            exe = ad.exe()
            if exe:
                live_models = catalog.list_gemini_cli_models(exe, env=ad.env())
        except Exception:  # noqa: BLE001 - fall back to curated list
            live_models = []

        if live_models:
            for item in live_models:
                mid = item["id"]
                if mid not in known:
                    ordered.append(mid)
                    known[mid] = _pretty_gemini_label(mid, item.get("label", ""), item.get("description", ""))
        else:
            for mid, lbl in GEMINI_MODELS:
                ordered.append(mid)
                known[mid] = lbl

        default = str(cfg.get("model") or "").strip() or (ordered[0] if ordered else "auto")
        if default and default not in known:
            ordered.insert(0, default)
            known[default] = _pretty_gemini_label(default)
        try:
            from pga.llm import catalog
            for p in (catalog.load().get("providers") or {}).values():
                if p.get("type") == "gemini_cli":
                    for v in (p.get("tiers") or {}).values():
                        sv = str(v or "").strip()
                        if sv and sv not in known:
                            ordered.append(sv)
                            known[sv] = _pretty_gemini_label(sv)
        except Exception:  # noqa: BLE001 - fall back to curated Gemini CLI models
            pass
        return {"models": [{"id": i, "label": known[i], "efforts": [], "images": True} for i in ordered],
                "default_model": default, "default_effort": None, "images": True, "via": "gemini cli"}
    if t == "antigravity_local":
        known: dict[str, str] = {}
        ordered: list[str] = []

        def _pretty_agy_label(mid: str, raw_label: str = "") -> str:
            if raw_label and raw_label != mid:
                return raw_label
            parts = []
            for tok in mid.split("-"):
                lo = tok.lower()
                if lo in ("gemini", "gemma", "claude", "gpt", "pro", "flash", "lite", "preview", "ultra", "neon", "carbon", "opus", "sonnet", "haiku"):
                    parts.append("GPT" if lo == "gpt" else lo.capitalize())
                else:
                    parts.append(tok)
            return " ".join(parts)

        live_models: list[dict[str, str]] = []
        try:
            from pga.llm import catalog
            exe = ad.exe()
            if exe:
                live_models = catalog.list_antigravity_cli_models(exe, env=ad.env())
        except Exception:  # noqa: BLE001 - fall back to curated list
            live_models = []

        for item in live_models:
            mid = item["id"]
            if mid not in known:
                ordered.append(mid)
                known[mid] = _pretty_agy_label(mid, item.get("label", ""))


        default = antigravity.model_id(str(cfg.get("model") or "").strip(), cfg.get("effort")) or next(iter(ordered), "")
        if live_models and default not in known:
            default = ordered[0]
        if default and default not in known:
            ordered.insert(0, default)
            known[default] = _pretty_agy_label(default)
        try:
            from pga.llm import catalog
            for p in (catalog.load().get("providers") or {}).values():
                if p.get("type") == "antigravity_cli":
                    for v in (p.get("tiers") or {}).values():
                        sv = antigravity.model_id(str(v or "").strip())
                        if sv and sv not in known and not live_models:
                            ordered.append(sv)
                            known[sv] = _pretty_agy_label(sv)
        except Exception:  # noqa: BLE001
            pass
        return {"models": [{"id": i, "label": known[i], "efforts": antigravity.EFFORTS if antigravity.supports_effort_flag(i) else [], "images": True} for i in ordered],
                "default_model": default, "default_effort": (cfg.get("effort") or "high") if antigravity.supports_effort_flag(default) else None, "images": True, "via": "antigravity cli"}
    if t == "dsh_acp":
        models, default = ad.model_options()
        return {"models": models, "default_model": cfg.get("model") or default, "default_effort": cfg.get("effort"),
                "images": False, "via": "acp"}
    if t == "llm" and rt is not None:
        provider = rt.router.provider
        tiers = getattr(rt.router.policy, "tiers", {}) or {}
        ids = list(dict.fromkeys(str(v) for v in (tiers.values() if isinstance(tiers, dict) else [])))
        if not ids:
            ids = [rt.router.model_for(int(cfg.get("tier", 2)))]
        from pga.llm.router import OpenAICompatibleProvider, AnthropicProvider
        if isinstance(provider, (OpenAICompatibleProvider, AnthropicProvider)):
            models = provider.model_options(ids)
        else:
            models = [{"id": i, "label": i, "efforts": [], "images": False} for i in ids]
        return {"models": models, "default_model": rt.router.model_for(int(cfg.get("tier", 2))), "default_effort": None,
                "images": False, "via": "api"}
    return {"models": [], "default_model": cfg.get("model"), "default_effort": None, "images": False, "via": t}
