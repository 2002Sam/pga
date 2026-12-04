"""Model providers and API keys, configured the way Hermes Agent does it.

`models.yaml` (next to `.env`) holds the active choice and the provider list:

    model:
      provider: deepseek          # which entry under providers: is active
      default: deepseek-chat      # the model used when a tier has none
      tiers: {1: deepseek-chat, 2: deepseek-chat, 3: deepseek-reasoner}   # cheap / standard / premium
    providers:
      deepseek:
        name: DeepSeek
        type: openai              # openai (chat-completions compatible) | anthropic | claude_cli | fake
        base_url: https://api.deepseek.com
        key_env: DEEPSEEK_API_KEY # the key itself lives in .env, never in this file
        models: {deepseek-chat: {}, deepseek-reasoner: {}}

It is read on every new Runtime, so a change applies to the next request without a restart. Key values are only
ever written to `.env` and never returned by the API (only whether one is set, and its last four characters).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import yaml

from pga.llm import antigravity
from pga.llm.router import (
    AnthropicProvider,
    AntigravityCLIProvider,
    ClaudeCLIProvider,
    FakeProvider,
    GeminiCLIProvider,
    LLMError,
    LLMProvider,
    OpenAICompatibleProvider,
)

ROOT = Path(__file__).resolve().parents[3]                 # …/pga
CONFIG = Path(os.environ.get("PGA_MODELS_FILE") or ROOT / "models.yaml")
ENV_FILE = ROOT / ".env"
HERMES = Path.home() / ".hermes"
TYPES = ("openai", "anthropic", "claude_cli", "gemini_cli", "antigravity_cli", "fake")
HARNESS_TYPES: dict[str, dict[str, Any]] = {
    "antigravity_cli": {"adapter": "antigravity_local", "binary": "agy", "default_agent": "antigravity",
                        "default_key_env": "GEMINI_API_KEY",
                        "install_hint": "curl -fsSL https://antigravity.google/cli/install.sh | bash",
                        "approval_modes": ("default", "auto_edit", "yolo")},
    "gemini_cli": {"adapter": "gemini_local", "binary": "gemini", "default_agent": "gemini",
                   "default_key_env": "GEMINI_API_KEY", "install_hint": "npm install -g @google/gemini-cli",
                   "approval_modes": ("default", "auto_edit", "yolo")},
    "claude_cli": {"adapter": "claude_local", "binary": "claude", "default_agent": "claude",
                   "default_key_env": "CLAUDE_CODE_OAUTH_TOKEN", "install_hint": "npm install -g @anthropic-ai/claude-code",
                   "approval_modes": ("default", "auto_edit", "yolo")},
}
GEMINI_CLI_MODELS = [
    "auto",
    "gemini-3.1-pro-preview",
    "gemini-3.5-flash",
    "gemini-3.1-flash-lite",
    "gemini-2.5-pro",
    "gemini-2.5-flash",
]
KEY_ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")

PRESETS: dict[str, dict[str, Any]] = {
    "antigravity_cli": {
        "name": "Antigravity CLI（Neon / Carbon）", "type": "antigravity_cli", "base_url": "", "key_env": "GEMINI_API_KEY",
        "command": "agy",
        "tiers": {1: "gemini-4-neon-high", 2: "gemini-4-neon-high", 3: "gemini-4-carbon-high"},
        "harness": {
            "enabled": True, "agent_id": "antigravity", "adapter": "antigravity_local",
            "role": "Antigravity CLI · Neon / Carbon", "command": "agy",
            "approval_mode": "auto_edit", "sandbox": False, "mcp": True,
            "capabilities": ["research", "review", "code", "write", "plan", "general"],
            "categories": ["serious", "code", "quick"],
            "timeout_s": 600, "max_turns": 30, "max_concurrent": 3,
        },
    },
    "gemini_cli": {
        "name": "Gemini CLI（官方 Harness）", "type": "gemini_cli", "base_url": "", "key_env": "GEMINI_API_KEY",
        "command": "gemini",
        "tiers": {1: "gemini-2.5-flash", 2: "gemini-2.5-pro", 3: "gemini-2.5-pro"},
        "harness": {
            "enabled": True, "agent_id": "gemini", "adapter": "gemini_local",
            "role": "Gemini CLI · 官方 Harness", "command": "gemini",
            "approval_mode": "auto_edit", "sandbox": False, "mcp": True,
            "capabilities": ["research", "review", "code", "write", "general"],
            "categories": ["serious", "code", "quick"],
            "timeout_s": 600, "max_turns": 30, "max_concurrent": 3,
        },
    },
    "deepseek": {"name": "DeepSeek", "type": "openai", "base_url": "https://api.deepseek.com", "key_env": "DEEPSEEK_API_KEY",
                 "tiers": {1: "deepseek-chat", 2: "deepseek-chat", 3: "deepseek-reasoner"}},
    "anthropic": {"name": "Anthropic API", "type": "anthropic", "base_url": "", "key_env": "ANTHROPIC_API_KEY",
                  "tiers": {1: "claude-haiku-5-5", 2: "claude-sonnet-5-5", 3: "claude-opus-5-5"}},
    "claude_cli": {"name": "Claude 订阅（Claude Code CLI）", "type": "claude_cli", "base_url": "", "key_env": "",
                   "command": "claude", "tiers": {1: "haiku", 2: "sonnet", 3: "opus"},
                   "harness": {"enabled": True, "agent_id": "claude", "adapter": "claude_local",
                               "role": "代码 · Claude Code（订阅）", "command": "claude",
                               "approval_mode": "auto_edit", "sandbox": False, "mcp": True,
                               "capabilities": ["code", "serious", "review", "research", "write", "plan", "general"],
                               "categories": ["code", "serious"], "timeout_s": 3600, "max_turns": 400, "max_concurrent": 4}},
    "openai": {"name": "OpenAI", "type": "openai", "base_url": "https://api.openai.com/v1", "key_env": "OPENAI_API_KEY", "tiers": {}},
    "openrouter": {"name": "OpenRouter", "type": "openai", "base_url": "https://openrouter.ai/api/v1", "key_env": "OPENROUTER_API_KEY", "tiers": {}},
    "moonshot": {"name": "Kimi（Moonshot）", "type": "openai", "base_url": "https://api.moonshot.cn/v1", "key_env": "MOONSHOT_API_KEY", "tiers": {}},
    "qwen": {"name": "通义千问（DashScope）", "type": "openai", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
             "key_env": "DASHSCOPE_API_KEY", "tiers": {}},
    "zhipu": {"name": "智谱 GLM", "type": "openai", "base_url": "https://open.bigmodel.cn/api/paas/v4", "key_env": "ZHIPU_API_KEY", "tiers": {}},
    "ollama": {"name": "Ollama（本机）", "type": "openai", "base_url": "http://localhost:11434/v1", "key_env": "", "tiers": {}},
    "custom": {"name": "自定义（OpenAI 兼容）", "type": "openai", "base_url": "http://localhost:8000/v1", "key_env": "", "tiers": {}},
    "fake": {"name": "离线测试（fake）", "type": "fake", "base_url": "", "key_env": "", "tiers": {1: "fake-1", 2: "fake-2", 3: "fake-3"}},
}


class ModelConfigError(ValueError):
    pass


# ---------------------------------------------------------------- .env keys


def _env_lines() -> list[str]:
    return ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []


def get_key(key_env: str | None) -> str | None:
    if not key_env:
        return None
    for line in _env_lines():
        k, sep, v = line.partition("=")
        if sep and k.strip() == key_env:
            return v.strip().strip('"').strip("'") or None
    return os.environ.get(key_env) or None


def key_hint(key_env: str | None) -> dict:
    v = get_key(key_env)
    return {"key_env": key_env or "", "key_set": bool(v), "key_hint": ("···" + v[-4:]) if v and len(v) > 8 else ("···" if v else "")}


def set_key(key_env: str, value: str) -> None:
    if not KEY_ENV_RE.match(key_env or ""):
        raise ModelConfigError("key_env must look like MY_PROVIDER_API_KEY")
    value = (value or "").strip()
    if "\n" in value or "\r" in value:
        raise ModelConfigError("a key cannot contain line breaks")
    lines, done = _env_lines(), False
    for i, line in enumerate(lines):
        if line.partition("=")[0].strip() == key_env:
            lines[i] = f"{key_env}={value}" if value else ""
            done = True
    if not done and value:
        lines.append(f"{key_env}={value}")
    ENV_FILE.write_text("\n".join(l for l in lines if l is not None) + "\n", encoding="utf-8")
    try:
        os.chmod(ENV_FILE, 0o600)
    except OSError:
        pass
    if value:
        os.environ[key_env] = value
    else:
        os.environ.pop(key_env, None)


# ---------------------------------------------------------------- models.yaml


def _from_policy() -> dict:
    """First run: describe what policy.yaml / PGA_LLM_PROVIDER are doing today, in the Hermes-style shape."""
    from pga.config import get_policy, get_settings
    pol, s = get_policy(), get_settings()
    active = pol.llm.provider
    providers = {}
    for pid in ("deepseek", "anthropic", "claude_cli", "fake"):
        p = PRESETS[pid]
        tiers = {int(k): v for k, v in (pol.llm.provider_tiers.get(pid) or (pol.llm.tiers if pid == "anthropic" else p["tiers"])).items()}
        base = s.deepseek_base_url if pid == "deepseek" else (s.anthropic_base_url or "") if pid == "anthropic" else p["base_url"]
        providers[pid] = {"name": p["name"], "type": p["type"], "base_url": base, "key_env": p["key_env"], "tiers": tiers}
    tiers = providers.get(active, {}).get("tiers") or {}
    return {"model": {"provider": active, "default": tiers.get(2, ""), "tiers": tiers}, "providers": providers}


def load() -> dict:
    if CONFIG.exists():
        data = yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}
    else:
        data = _from_policy()
    data.setdefault("model", {})
    data.setdefault("providers", {})
    for pid, p in data["providers"].items():
        p.setdefault("name", pid)
        p.setdefault("type", "openai")
        p["tiers"] = {int(k): str(v) for k, v in (p.get("tiers") or {}).items() if v}
    data["model"]["tiers"] = {int(k): str(v) for k, v in (data["model"].get("tiers") or {}).items() if v}
    return data


def validate(data: dict) -> dict:
    model, providers = data.get("model") or {}, data.get("providers") or {}
    if not isinstance(providers, dict) or not providers:
        raise ModelConfigError("at least one provider is needed")
    for pid, p in providers.items():
        if not re.match(r"^[a-z0-9][a-z0-9_-]{0,39}$", pid):
            raise ModelConfigError(f"provider id {pid!r}: use lowercase letters, digits, - or _")
        if p.get("type") not in TYPES:
            raise ModelConfigError(f"provider {pid}: type must be one of {TYPES}")
        if p.get("type") == "openai" and not str(p.get("base_url") or "").startswith(("http://", "https://")):
            raise ModelConfigError(f"provider {pid}: base_url must start with http:// or https://")
        if p.get("key_env") and not KEY_ENV_RE.match(p["key_env"]):
            raise ModelConfigError(f"provider {pid}: key_env must look like MY_PROVIDER_API_KEY")
    if model.get("provider") not in providers:
        raise ModelConfigError("model.provider must name one of the providers")
    return data


def _clean_harness(ptype: str, raw: dict | None, command: str = "") -> dict:
    if ptype not in HARNESS_TYPES or not isinstance(raw, dict):
        return {}
    meta = HARNESS_TYPES[ptype]
    agent_id = str(raw.get("agent_id") or meta["default_agent"]).strip().lower()
    if agent_id and not re.match(r"^[a-z0-9][a-z0-9_-]{0,39}$", agent_id):
        raise ModelConfigError(f"harness.agent_id {agent_id!r}: use lowercase letters, digits, - or _")
    mode = str(raw.get("approval_mode") or "auto_edit").strip()
    if mode not in meta["approval_modes"]:
        mode = "auto_edit"
    caps = [str(c).strip() for c in (raw.get("capabilities") or ["research", "review", "code", "general"]) if str(c).strip()]
    cats = [str(c).strip() for c in (raw.get("categories") or []) if str(c).strip()]
    return {
        "enabled": bool(raw.get("enabled", True)),
        "agent_id": agent_id or meta["default_agent"],
        "adapter": str(raw.get("adapter") or meta["adapter"]),
        "role": str(raw.get("role") or "").strip()[:120],
        "command": str(raw.get("command") or command or meta["binary"]).strip(),
        "approval_mode": mode,
        "sandbox": bool(raw.get("sandbox", False)),
        "mcp": bool(raw.get("mcp", True)),
        "capabilities": list(dict.fromkeys(caps))[:16],
        "categories": list(dict.fromkeys(cats))[:8],
        "timeout_s": max(30, min(7200, int(raw.get("timeout_s") or 600))),
        "max_turns": max(1, min(1000, int(raw.get("max_turns") or 30))),
        "max_concurrent": max(1, min(16, int(raw.get("max_concurrent") or 3))),
    }


def save(data: dict) -> dict:
    data = validate(data)
    clean = {"model": {"provider": data["model"]["provider"], "default": str(data["model"].get("default") or ""),
                       "tiers": {int(k): str(v) for k, v in (data["model"].get("tiers") or {}).items() if v}},
             "providers": {pid: {k: v for k, v in {
                 "name": p.get("name") or pid, "type": p["type"], "base_url": p.get("base_url") or "", "key_env": p.get("key_env") or "",
                 "command": str(p.get("command") or "").strip(),
                 "tiers": {int(k): str(v) for k, v in (p.get("tiers") or {}).items() if v},
                 "models": {m: {} for m in (p.get("models") or [])} if isinstance(p.get("models"), list) else (p.get("models") or {}),
                 "harness": _clean_harness(p["type"], p.get("harness"), str(p.get("command") or "")),
                 "discover_models": bool(p.get("discover_models", p["type"] == "openai"))}.items() if v not in ("", None, {})}
                 for pid, p in data["providers"].items()}}
    # the active provider's tiers are what the agent uses
    act = clean["providers"][clean["model"]["provider"]]
    if not clean["model"]["tiers"]:
        clean["model"]["tiers"] = dict(act.get("tiers") or {})
    header = ("# PGA model providers — same shape as Hermes Agent's config.yaml (model: + providers:).\n"
              "# Keys are not stored here: each provider names its key in .env via key_env.\n"
              "# Tiers: 1 = cheap (classification, routine), 2 = standard, 3 = premium (deep research).\n")
    CONFIG.write_text(header + yaml.safe_dump(clean, allow_unicode=True, sort_keys=False), encoding="utf-8")
    clear_cache()
    return load()


# ---------------------------------------------------------------- building the active provider

_cache: dict[str, Any] = {}


def clear_cache() -> None:
    _cache.clear()


def _signature() -> tuple:
    def m(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0
    return (m(CONFIG), m(ENV_FILE))


def build(pid: str, p: dict) -> LLMProvider:
    t = p.get("type")
    key = get_key(p.get("key_env"))
    if t == "fake":
        return FakeProvider()
    if t == "claude_cli":
        binary = str(p.get("command") or (p.get("harness") or {}).get("command") or "").strip() or None
        return ClaudeCLIProvider(binary=binary)
    if t == "gemini_cli":
        binary = str(p.get("command") or (p.get("harness") or {}).get("command") or "").strip() or None
        return GeminiCLIProvider(binary=binary, api_key=key)
    if t == "antigravity_cli":
        binary = str(p.get("command") or (p.get("harness") or {}).get("command") or "").strip() or None
        return AntigravityCLIProvider(binary=binary, api_key=key)
    if t == "anthropic":
        prov = AnthropicProvider(api_key=key, base_url=p.get("base_url") or None)
        prov.name = pid if pid != "anthropic" else "anthropic"
        return prov
    if t == "openai":
        if not key and not p.get("key_env"):
            key = "none"                                       # local servers (Ollama, LM Studio) take any token
        return OpenAICompatibleProvider(pid, key, p.get("base_url") or "")
    raise ModelConfigError(f"unknown provider type {t!r}")


def active() -> tuple[LLMProvider, dict[int, str]] | None:
    """The configured provider and tier→model map, or None when there is no models.yaml (policy decides)."""
    if not CONFIG.exists():
        return None
    sig = _signature()
    if _cache.get("sig") == sig:
        return _cache["value"]
    data = load()
    pid = data["model"]["provider"]
    p = data["providers"][pid]
    tiers = dict(p.get("tiers") or {})
    tiers.update(data["model"].get("tiers") or {})
    default = data["model"].get("default") or tiers.get(2) or next(iter(tiers.values()), "")
    for t in (1, 2, 3):
        tiers.setdefault(t, default)
    value = (build(pid, p), tiers)
    _cache.update(sig=sig, value=value)
    return value


# ---------------------------------------------------------------- standardized harness onboarding pipeline


def _cli_exe(cmd: str) -> str | None:
    from pga.agents.adapters import find_cli_binary
    return find_cli_binary(cmd)


def _cli_version(exe: str) -> str:
    from pga.agents.adapters import cli_env
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=6, env=cli_env(exe))
        text = (out.stdout or "").strip() or (out.stderr or "").strip()
        return text.splitlines()[0][:80] if text else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _gemini_oauth_status() -> tuple[bool, str]:
    """Return (oauth_found, active_account_email) for local Gemini CLI Google login."""
    gemini_dir = Path.home() / ".gemini"
    email = ""
    accounts_file = gemini_dir / "google_accounts.json"
    if accounts_file.exists():
        try:
            data = json.loads(accounts_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("active"), str) and data["active"].strip():
                email = data["active"].strip()
        except (OSError, ValueError):
            pass
    if (gemini_dir / "oauth_creds.json").exists():
        return True, email
    if email:
        return True, email
    settings_file = gemini_dir / "settings.json"
    if settings_file.exists():
        try:
            sdata = json.loads(settings_file.read_text(encoding="utf-8"))
            selected = (((sdata or {}).get("security") or {}).get("auth") or {}).get("selectedType")
            if isinstance(selected, str) and selected.startswith("oauth"):
                return True, email
        except (OSError, ValueError):
            pass
    return False, email


def _ensure_gemini_oauth_settings() -> None:
    """Persist security.auth.selectedType = 'oauth-personal' in ~/.gemini/settings.json."""
    gemini_dir = Path.home() / ".gemini"
    gemini_dir.mkdir(parents=True, exist_ok=True)
    settings_file = gemini_dir / "settings.json"
    data: dict[str, Any] = {}
    if settings_file.exists():
        try:
            loaded = json.loads(settings_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
    sec = data.setdefault("security", {})
    if not isinstance(sec, dict):
        sec = {}
        data["security"] = sec
    auth = sec.setdefault("auth", {})
    if not isinstance(auth, dict):
        auth = {}
        sec["auth"] = auth
    auth["selectedType"] = "oauth-personal"
    settings_file.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _prepare_gemini_settings_for_oauth() -> tuple[bool, str | None]:
    """If ~/.gemini/settings.json already forces a non-OAuth selectedType, temporarily switch it to oauth-personal.
    Returns (changed, previous_value) so the caller can restore on cancel/failure."""
    settings_file = Path.home() / ".gemini" / "settings.json"
    if not settings_file.exists():
        return False, None
    try:
        data = json.loads(settings_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, None
    if not isinstance(data, dict):
        return False, None
    auth = (data.get("security") or {}).get("auth") if isinstance(data.get("security"), dict) else None
    if not isinstance(auth, dict):
        return False, None
    prev = auth.get("selectedType")
    if prev and prev != "oauth-personal":
        auth["selectedType"] = "oauth-personal"
        try:
            settings_file.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            return True, str(prev)
        except OSError:
            return False, None
    return False, None


def _restore_gemini_settings(prev_type: str | None) -> None:
    if not prev_type:
        return
    settings_file = Path.home() / ".gemini" / "settings.json"
    if not settings_file.exists():
        return
    try:
        data = json.loads(settings_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("security"), dict) and isinstance(data["security"].get("auth"), dict):
            data["security"]["auth"]["selectedType"] = prev_type
            settings_file.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except (OSError, ValueError):
        pass


def _antigravity_oauth_status(exe: str | None = None) -> tuple[bool, str]:
    """Return (oauth_found, detail_hint) for local Antigravity CLI (`agy`) Google login."""
    if os.environ.get("AGY_ADC_AUTH", "").lower() == "true":
        return True, "ADC"
    if exe:
        from pga.agents.adapters import cli_env
        try:
            proc = subprocess.run([exe, "models"], capture_output=True, text=True, timeout=6, env=cli_env(exe))
            combined = f"{proc.stdout or ''}\n{proc.stderr or ''}"
            if "please sign in" in combined.lower():
                return False, ""
            if proc.returncode == 0 and (proc.stdout or "").strip():
                return True, ""
        except (OSError, subprocess.SubprocessError):
            pass
    cli_dir = Path.home() / ".gemini" / "antigravity-cli"
    if cli_dir.exists() and any(cli_dir.iterdir()):
        return True, ""
    return False, ""


def probe_harness(pid: str, p: dict, *, quick: bool = False) -> dict:
    """Inspect a CLI/harness provider's readiness across the standardized pipeline:
    1. CLI executable availability & version
    2. Auth readiness (API key in .env or local CLI login)
    3. Sync status in agents.yaml
    """
    ptype = str(p.get("type") or "")
    meta = HARNESS_TYPES.get(ptype)
    if not meta:
        return {"supported": False}
    harness = p.get("harness") if isinstance(p.get("harness"), dict) else {}
    cmd = str(harness.get("command") or p.get("command") or meta["binary"]).strip()
    exe = _cli_exe(cmd)
    version = _cli_version(exe) if exe and not quick else ""
    key_env = str(p.get("key_env") or meta["default_key_env"]).strip()
    key_set = bool(get_key(key_env)) if key_env else False
    oauth_found, auth_account = False, ""
    if ptype == "gemini_cli":
        oauth_found, auth_account = _gemini_oauth_status()
    elif ptype == "antigravity_cli":
        oauth_found, auth_account = _antigravity_oauth_status(None if quick else exe)
    elif ptype == "claude_cli":
        oauth_found = (Path.home() / ".claude").exists()
    auth_ready = key_set or oauth_found
    if key_set:
        auth_detail = "已填写临时密钥" if key_env == "PGA_UNSAVED_TEST_KEY" else f"已配置 {key_env}"
    elif oauth_found:
        auth_detail = f"已通过本机 Google 登录（{auth_account}）" if auth_account else "检测到本机 CLI 登录凭据"
    else:
        auth_detail = f"未检测到 {key_env} 或本机登录（可填密钥或点击按钮打开浏览器登录）"
    agent_id = str(harness.get("agent_id") or meta["default_agent"]).strip().lower()
    agent_synced, agent_categories = False, []
    try:
        from pga.agents import pool as ap
        acfg = ap.load()
        existing = (acfg.get("agents") or {}).get(agent_id)
        if isinstance(existing, dict) and existing.get("adapter") == meta["adapter"]:
            agent_categories = [c for c, v in (acfg.get("routing", {}).get("categories") or {}).items()
                                if agent_id in ((v or {}).get("prefer") or [])]
            is_placeholder = (
                "本机未安装" in str(existing.get("link") or "")
                and not existing.get("model")
                and not existing.get("approval_mode")
                and not agent_categories
            )
            agent_synced = (
                not is_placeholder
                and existing.get("enabled", True) is not False
                and (not existing.get("command") or existing.get("command") == cmd or cmd == meta["binary"])
            )
    except Exception:  # noqa: BLE001 - best-effort status check
        pass
    return {
        "supported": True,
        "type": ptype,
        "adapter": meta["adapter"],
        "command": cmd,
        "cli_found": bool(exe),
        "exe": exe or "",
        "version": version,
        "install_hint": meta["install_hint"],
        "auth_ready": auth_ready,
        "key_set": key_set,
        "oauth_found": oauth_found,
        "auth_account": auth_account,
        "auth_detail": auth_detail,
        "browser_login_supported": True,
        "agent_id": agent_id,
        "agent_synced": agent_synced,
        "agent_categories": agent_categories,
    }


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_URL_RE = re.compile(r"https?://[^\s\x1b'\"<>]+")
HARNESS_LOGIN_TIMEOUT_S = 5 * 60


def _file_mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def _open_system_browser(url: str) -> bool:
    if os.environ.get("PGA_NO_OPEN_BROWSER") == "1" or not url.startswith(("http://", "https://")):
        return False
    launcher = "/usr/bin/open" if sys.platform == "darwin" and os.path.exists("/usr/bin/open") else (shutil.which("xdg-open") or shutil.which("open"))
    if not launcher:
        return False
    try:
        r = subprocess.run([launcher, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class HarnessLogin:
    """Runs an official CLI's browser OAuth flow (Antigravity CLI / Gemini CLI / Claude Code CLI) in the background,
    captures the OAuth URL via a temporary browser-open shim or stdout, optionally opens the system browser,
    and tracks completion (including code/URL submission when required by `agy acp --login`)."""

    def __init__(self, pid: str, p: dict, exe: str, *, open_browser: bool = True, force: bool = False):
        self.id = uuid.uuid4().hex[:12]
        self.provider_id = pid
        self.provider = dict(p)
        self.ptype = str(p.get("type") or "")
        self.exe = exe
        self.status = "starting"           # starting | waiting | done | failed | cancelled
        self.url: str | None = None
        self.opened_browser = False
        self.needs_code = self.ptype == "antigravity_cli"
        self.detail = ""
        self.started = time.monotonic()
        self._allow_open_browser = open_browser and os.environ.get("PGA_NO_OPEN_BROWSER") != "1"
        self._tail: list[str] = []
        self._after = False
        self._tmpdir = Path(tempfile.mkdtemp(prefix="pga-harness-login-"))
        self._url_file = self._tmpdir / "url.txt"
        self._opened_file = self._tmpdir / "opened.txt"
        self._lock = threading.Lock()
        self._settings_changed = False
        self._prev_selected_type: str | None = None
        self._creds_backup: Path | None = None
        self._pre_oauth_mtime = 0.0
        self._pre_accounts_mtime = 0.0

        from pga.agents.adapters import cli_env
        env = cli_env(exe)
        shim_dir = self._create_browser_shims(open_browser=open_browser)
        env["PATH"] = f"{shim_dir}{os.pathsep}{env.get('PATH', '')}"

        argv: list[str]
        stdin_payload: str | None = None
        keep_stdin_open = False
        if self.ptype == "gemini_cli":
            env.pop("GEMINI_API_KEY", None)
            env.pop("NO_BROWSER", None)
            env["GOOGLE_GENAI_USE_GCA"] = "true"
            env.setdefault("GEMINI_CLI_TRUST_WORKSPACE", "true")
            gemini_dir = Path.home() / ".gemini"
            creds_file = gemini_dir / "oauth_creds.json"
            accounts_file = gemini_dir / "google_accounts.json"
            if force and creds_file.exists():
                bak = gemini_dir / f"oauth_creds.json.pga-bak-{self.id}"
                try:
                    shutil.copy2(creds_file, bak)
                    creds_file.unlink()
                    self._creds_backup = bak
                except OSError:
                    self._creds_backup = None
            self._pre_oauth_mtime = _file_mtime(creds_file)
            self._pre_accounts_mtime = _file_mtime(accounts_file)
            self._settings_changed, self._prev_selected_type = _prepare_gemini_settings_for_oauth()
            argv = [exe, "-p", "Reply with OK"]
            stdin_payload = "y\n"
        elif self.ptype == "antigravity_cli":
            argv = [exe, "acp", "--login"]
            keep_stdin_open = True
        elif self.ptype == "claude_cli":
            argv = [exe, "auth", "login"]
        else:
            self._cleanup_tmpdir()
            raise ModelConfigError(f"provider type {self.ptype!r} does not support browser login")

        self.proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE if (stdin_payload is not None or keep_stdin_open) else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            cwd=str(self._tmpdir),
            bufsize=1,
        )
        if stdin_payload is not None and self.proc.stdin is not None:
            try:
                self.proc.stdin.write(stdin_payload)
                self.proc.stdin.flush()
                self.proc.stdin.close()
            except OSError:
                pass
            self.proc.stdin = None

        threading.Thread(target=self._watch_url, daemon=True, name=f"harness-url-{self.id}").start()
        threading.Thread(target=self._read, daemon=True, name=f"harness-login-{self.id}").start()

    def _create_browser_shims(self, *, open_browser: bool) -> Path:
        shim_dir = self._tmpdir / "bin"
        shim_dir.mkdir(parents=True, exist_ok=True)
        allow_real = open_browser and os.environ.get("PGA_NO_OPEN_BROWSER") != "1"
        real_open = "/usr/bin/open" if sys.platform == "darwin" and os.path.exists("/usr/bin/open") else (shutil.which("open") or "")
        real_xdg = shutil.which("xdg-open") or ""

        def write_shim(name: str, real_bin: str) -> None:
            lines = [
                "#!/bin/sh",
                'for arg in "$@"; do',
                '  case "$arg" in',
                "    http://*|https://*)",
                f'      printf "%s" "$arg" > {shlex.quote(str(self._url_file))}',
                "      break",
                "      ;;",
                "  esac",
                "done",
            ]
            if allow_real and real_bin:
                lines.append(f'if {shlex.quote(real_bin)} "$@" >/dev/null 2>&1; then')
                lines.append(f'  printf "1" > {shlex.quote(str(self._opened_file))}')
                lines.append("fi")
            lines.append("exit 0")
            p = shim_dir / name
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            p.chmod(0o755)

        write_shim("open", real_open)
        write_shim("xdg-open", real_xdg)
        return shim_dir

    def _capture_url_from_shim(self) -> None:
        if self.url:
            return
        try:
            if self._url_file.exists():
                raw = self._url_file.read_text(encoding="utf-8", errors="replace").strip()
                if raw.startswith(("http://", "https://")):
                    with self._lock:
                        if not self.url:
                            self.url = raw
                        if self._opened_file.exists():
                            self.opened_browser = True
                        if self.status == "starting":
                            self.status = "waiting"
        except OSError:
            pass

    def _watch_url(self) -> None:
        while self.proc.poll() is None and self.status in ("starting", "waiting"):
            self._capture_url_from_shim()
            if time.monotonic() - self.started > HARNESS_LOGIN_TIMEOUT_S:
                self.cancel("浏览器验证已超时（5 分钟），请重试")
                return
            time.sleep(0.1)
        self._capture_url_from_shim()

    def _gemini_creds_updated(self) -> bool:
        gemini_dir = Path.home() / ".gemini"
        creds_m = _file_mtime(gemini_dir / "oauth_creds.json")
        acct_m = _file_mtime(gemini_dir / "google_accounts.json")
        return (creds_m > 0 and creds_m > self._pre_oauth_mtime) or (acct_m > 0 and acct_m > self._pre_accounts_mtime)

    def _restore_on_abort(self) -> None:
        if self.ptype != "gemini_cli":
            return
        if self._creds_backup and self._creds_backup.exists():
            target = Path.home() / ".gemini" / "oauth_creds.json"
            if not target.exists():
                try:
                    shutil.move(str(self._creds_backup), str(target))
                except OSError:
                    pass
            else:
                try:
                    self._creds_backup.unlink()
                except OSError:
                    pass
        if self._settings_changed:
            _restore_gemini_settings(self._prev_selected_type)

    def _cleanup_tmpdir(self) -> None:
        try:
            shutil.rmtree(self._tmpdir, ignore_errors=True)
        except OSError:
            pass

    def _read(self) -> None:
        try:
            if self.proc.stdout is not None:
                for raw in self.proc.stdout:
                    line = _ANSI_RE.sub("", raw).strip()
                    if not line:
                        continue
                    if not self.url:
                        m = _URL_RE.search(line)
                        if m:
                            found_url = m.group(0).rstrip(".,)")
                            should_open = False
                            with self._lock:
                                if not self.url:
                                    self.url = found_url
                                    should_open = self._allow_open_browser and not self.opened_browser
                                if self.status == "starting":
                                    self.status = "waiting"
                            if should_open and _open_system_browser(found_url):
                                with self._lock:
                                    self.opened_browser = True
                    self._tail = (self._tail + [line[:240]])[-10:]
            rc = self.proc.wait()
            self._capture_url_from_shim()
            with self._lock:
                if self.status == "cancelled":
                    self._restore_on_abort()
                    return
                if self.ptype == "gemini_cli":
                    creds_new = self._gemini_creds_updated()
                    if rc == 0 or creds_new:
                        if self._creds_backup and self._creds_backup.exists():
                            try:
                                self._creds_backup.unlink()
                            except OSError:
                                pass
                        try:
                            _ensure_gemini_oauth_settings()
                        except OSError:
                            pass
                        _, email = _gemini_oauth_status()
                        self.status = "done"
                        self.detail = f"Google 登录验证成功（{email}），本机凭据已就绪" if email else "Google 浏览器登录验证成功，本机凭据已就绪"
                    else:
                        self._restore_on_abort()
                        self.status = "failed"
                        self.detail = (" ".join(self._tail[-3:]) or f"登录进程退出（code {rc}）")[:300]
                else:
                    if rc == 0:
                        self.status = "done"
                        self.detail = ("Antigravity 浏览器登录验证成功，本机凭据已就绪"
                                       if self.ptype == "antigravity_cli"
                                       else "Claude 浏览器登录验证成功，本机凭据已就绪")
                    else:
                        self.status = "failed"
                        self.detail = (" ".join(self._tail[-3:]) or f"登录进程退出（code {rc}）")[:300]
        finally:
            self._cleanup_tmpdir()

    def expire(self) -> None:
        if self.status in ("starting", "waiting") and time.monotonic() - self.started > HARNESS_LOGIN_TIMEOUT_S:
            self.cancel("浏览器验证已超时（5 分钟），请重试")

    def submit_code(self, code: str) -> None:
        cleaned = (code or "").strip()
        if not cleaned:
            raise ModelConfigError("请先粘贴浏览器授权页上的验证码或完整回调链接")
        if "\n" in cleaned or "\r" in cleaned:
            cleaned = cleaned.splitlines()[0].strip()
        if self.status not in ("starting", "waiting") or self.proc.poll() is not None:
            raise ModelConfigError("当前验证会话已结束，请重新点击「打开浏览器做验证」")
        if self.proc.stdin is None:
            raise ModelConfigError("当前登录流程不需要手动提交验证码")
        try:
            self.proc.stdin.write(cleaned + "\n")
            self.proc.stdin.flush()
            self.proc.stdin.close()
            self.proc.stdin = None
        except OSError as exc:
            raise ModelConfigError(f"提交验证码失败：{exc}") from exc
        for _ in range(45):                # wait up to ~6.7s for token exchange to complete
            if self.status in ("done", "failed", "cancelled"):
                break
            time.sleep(0.15)

    def cancel(self, why: str = "已取消浏览器验证") -> None:
        with self._lock:
            if self.status in ("done", "failed", "cancelled"):
                return
            self.status = "cancelled"
            self.detail = why
        if self.proc.stdin is not None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            self.proc.stdin = None
        if self.proc.poll() is None:
            try:
                self.proc.terminate()
            except OSError:
                pass
        self._restore_on_abort()

    def view(self, *, include_probe: bool = False) -> dict:
        self.expire()
        self._capture_url_from_shim()
        out = {
            "id": self.id,
            "provider_id": self.provider_id,
            "type": self.ptype,
            "status": self.status,
            "url": self.url,
            "opened_browser": self.opened_browser,
            "needs_code": self.needs_code,
            "detail": self.detail,
            "seconds": round(time.monotonic() - self.started),
        }
        if include_probe:
            out["probe"] = probe_harness(self.provider_id, self.provider)
        return out


HARNESS_LOGINS: dict[str, HarnessLogin] = {}


def start_harness_login(pid: str, p: dict, *, open_browser: bool = True, force: bool = False) -> HarnessLogin:
    ptype = str(p.get("type") or "")
    meta = HARNESS_TYPES.get(ptype)
    if not meta:
        raise ModelConfigError(f"provider type {ptype!r} does not support browser login")
    harness = p.get("harness") if isinstance(p.get("harness"), dict) else {}
    cmd = str(harness.get("command") or p.get("command") or meta["binary"]).strip()
    exe = _cli_exe(cmd)
    if not exe:
        raise ModelConfigError(f"未在本机找到 {cmd}，请先点击「一键自动安装 CLI」或运行 {meta['install_hint']}")
    for old in list(HARNESS_LOGINS.values()):
        if old.provider_id == pid and old.status in ("starting", "waiting"):
            old.cancel("已启动新的浏览器验证")
    lg = HarnessLogin(pid, p, exe, open_browser=open_browser, force=force)
    HARNESS_LOGINS[lg.id] = lg
    for _ in range(45):                    # wait up to ~6.7s for the OAuth URL (or immediate completion)
        lg._capture_url_from_shim()
        if lg.status != "starting":
            break
        time.sleep(0.15)
    return lg


def get_harness_login(lid: str) -> HarnessLogin | None:
    return HARNESS_LOGINS.get(lid)


def submit_harness_login_code(lid: str, code: str) -> HarnessLogin | None:
    lg = HARNESS_LOGINS.get(lid)
    if lg is not None:
        lg.submit_code(code)
    return lg


def cancel_harness_login(lid: str) -> HarnessLogin | None:
    lg = HARNESS_LOGINS.get(lid)
    if lg is not None:
        lg.cancel()
    return lg


HARNESS_INSTALL_TIMEOUT_S = 5 * 60


class HarnessInstall:
    """Runs the official, allowlisted CLI installation command for a Harness type in the background
    so onboarding is fully one-click automatic from the PGA UI."""

    def __init__(self, pid: str, p: dict, install_cmd: str):
        self.id = uuid.uuid4().hex[:12]
        self.provider_id = pid
        self.provider = dict(p)
        self.ptype = str(p.get("type") or "")
        self.command = install_cmd
        self.status = "running"            # running | done | failed
        self.detail = "正在自动下载并安装官方 CLI…"
        self.started = time.monotonic()
        self._tail: list[str] = []
        self._lock = threading.Lock()
        from pga.agents.adapters import cli_env
        env = cli_env()
        self.proc = subprocess.Popen(
            ["/bin/bash", "-lc", install_cmd],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            bufsize=1,
        )
        threading.Thread(target=self._read, daemon=True, name=f"harness-install-{self.id}").start()

    def _read(self) -> None:
        if self.proc.stdout is not None:
            for raw in self.proc.stdout:
                line = _ANSI_RE.sub("", raw).strip()
                if not line:
                    continue
                with self._lock:
                    self._tail = (self._tail + [line[:240]])[-10:]
                    self.detail = line[:200]
        rc = self.proc.wait()
        with self._lock:
            if rc == 0:
                self.status = "done"
                self.detail = "官方 CLI 安装完成，正在探测环境…"
            else:
                self.status = "failed"
                self.detail = (" ".join(self._tail[-3:]) or f"安装命令退出（code {rc}）")[:300]

    def expire(self) -> None:
        if self.status == "running" and time.monotonic() - self.started > HARNESS_INSTALL_TIMEOUT_S:
            if self.proc.poll() is None:
                try:
                    self.proc.terminate()
                except OSError:
                    pass
            self.status = "failed"
            self.detail = "自动安装超时（5 分钟），请重试或检查网络"

    def view(self, *, include_probe: bool = False) -> dict:
        self.expire()
        with self._lock:
            out = {
                "id": self.id,
                "provider_id": self.provider_id,
                "type": self.ptype,
                "command": self.command,
                "status": self.status,
                "detail": self.detail,
                "tail": list(self._tail[-4:]),
                "seconds": round(time.monotonic() - self.started),
            }
        if include_probe:
            out["probe"] = probe_harness(self.provider_id, self.provider)
        return out


HARNESS_INSTALLS: dict[str, HarnessInstall] = {}


def start_harness_install(pid: str, p: dict) -> HarnessInstall:
    ptype = str(p.get("type") or "")
    meta = HARNESS_TYPES.get(ptype)
    if not meta or not meta.get("install_hint"):
        raise ModelConfigError(f"provider type {ptype!r} does not support automatic CLI install")
    for cur in HARNESS_INSTALLS.values():
        if cur.provider_id == pid and cur.status == "running":
            return cur
    inst = HarnessInstall(pid, p, str(meta["install_hint"]))
    HARNESS_INSTALLS[inst.id] = inst
    return inst


def get_harness_install(iid: str) -> HarnessInstall | None:
    return HARNESS_INSTALLS.get(iid)


def sync_harness_to_pool(pid: str, p: dict) -> dict:
    """Register or update this provider's CLI harness in agents.yaml and routing categories."""
    ptype = str(p.get("type") or "")
    meta = HARNESS_TYPES.get(ptype)
    if not meta:
        raise ModelConfigError(f"provider type {ptype!r} does not have a CLI harness pipeline")
    harness = _clean_harness(ptype, p.get("harness") or {}, str(p.get("command") or ""))
    agent_id = harness["agent_id"]
    from pga.agents import options as agent_options, pool as ap
    acfg = ap.load()
    agents = acfg.setdefault("agents", {})
    prev = dict(agents.get(agent_id) or {})
    tiers = p.get("tiers") or {}
    default_model = str(tiers.get(2) or tiers.get("2") or tiers.get(1) or tiers.get("1") or prev.get("model") or "").strip()
    cmd = harness["command"]
    entry: dict[str, Any] = {
        **prev,
        "adapter": meta["adapter"],
        "enabled": bool(harness["enabled"]),
        "role": harness["role"] or prev.get("role") or p.get("name") or agent_id,
        "capabilities": harness["capabilities"] or prev.get("capabilities") or ["research", "review", "code", "general"],
        "approval_mode": harness["approval_mode"],
        "sandbox": bool(harness["sandbox"]),
        "mcp": bool(harness["mcp"]),
        "timeout_s": harness["timeout_s"],
        "max_turns": harness["max_turns"],
        "max_concurrent": harness["max_concurrent"],
        "traits": prev.get("traits") or {"quality": 4, "speed": 3, "cost": 2},
        "quota": prev.get("quota") or {"source": "observed", "window_hours": 24, "window_runs": 100},
        "link": f"{p.get('name') or agent_id}（{cmd} · 由模型与 API 流水线接入）",
    }
    if cmd and cmd != meta["binary"]:
        entry["command"] = cmd
    else:
        entry.pop("command", None)
    if default_model:
        entry["model"] = default_model
    key_env = str(p.get("key_env") or "").strip()
    if key_env and key_env != meta["default_key_env"]:
        entry["secret_keys"] = {**(prev.get("secret_keys") or {}), meta["default_key_env"]: key_env}
    agents[agent_id] = entry

    wanted_cats = set(harness["categories"])
    cats = (acfg.get("routing") or {}).get("categories") or {}
    for cname, cdata in cats.items():
        if not isinstance(cdata, dict):
            continue
        prefer = list(cdata.get("prefer") or [])
        if cname in wanted_cats:
            if agent_id not in prefer:
                prefer.append(agent_id)
        elif agent_id in prefer and "categories" in (p.get("harness") or {}):
            prefer = [x for x in prefer if x != agent_id]
        cdata["prefer"] = prefer

    try:
        ap.save(acfg)
    except ap.PoolError as exc:
        raise ModelConfigError(str(exc)) from exc
    agent_options._CACHE.pop(agent_id, None)
    return {"agent_id": agent_id, "adapter": meta["adapter"], "enabled": entry["enabled"],
            "model": default_model, "categories": sorted(wanted_cats), "file": str(ap.CONFIG)}


# ---------------------------------------------------------------- tools for the settings page


def list_gemini_cli_models(
    exe: str | None = None,
    env: dict[str, str] | None = None,
    timeout_s: float = 15.0,
) -> list[dict[str, str]]:
    """Query the installed official Gemini CLI (`gemini --list-models --output-format json`)
    for the real models available to the current Google account / API key."""
    from pga.agents.adapters import cli_env
    resolved = _cli_exe(exe or "gemini")
    if not resolved:
        return []
    run_env = cli_env(resolved, env)
    run_env["NO_BROWSER"] = "true"
    run_env.setdefault("GEMINI_CLI_TRUST_WORKSPACE", "true")
    if not run_env.get("GEMINI_API_KEY") and not run_env.get("GOOGLE_GENAI_USE_VERTEXAI"):
        oauth_found, _ = _gemini_oauth_status()
        if oauth_found:
            run_env.setdefault("GOOGLE_GENAI_USE_GCA", "true")
    try:
        proc = subprocess.run(
            [resolved, "--list-models", "--output-format", "json"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=run_env,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    raw = (proc.stdout or "").strip()
    if not raw:
        return []
    data = None
    try:
        data = json.loads(raw)
    except ValueError:
        s, e = raw.find("["), raw.rfind("]")
        if s != -1 and e > s:
            try:
                data = json.loads(raw[s:e + 1])
            except ValueError:
                data = None
    if not isinstance(data, list):
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("modelId") or item.get("id") or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        display = str(item.get("displayName") or item.get("name") or mid).strip()
        desc = str(item.get("description") or "").strip()
        out.append({"id": mid, "label": display, "description": desc})
    return out


def list_antigravity_cli_models(
    exe: str | None = None,
    env: dict[str, str] | None = None,
    timeout_s: float = 15.0,
) -> list[dict[str, str]]:
    """Query the installed official Antigravity CLI (`agy models`) for models available on the user's plan."""
    from pga.agents.adapters import cli_env
    resolved = _cli_exe(exe or "agy")
    if not resolved:
        return []
    run_env = cli_env(resolved, env)
    try:
        proc = subprocess.run(
            [resolved, "models"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=run_env,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    raw = _ANSI_RE.sub("", proc.stdout or "").strip()
    if not raw:
        return []
    # 1. Try JSON list first
    data = None
    try:
        data = json.loads(raw)
    except ValueError:
        s, e = raw.find("["), raw.rfind("]")
        if s != -1 and e > s:
            try:
                data = json.loads(raw[s:e + 1])
            except ValueError:
                data = None
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    if isinstance(data, list):
        for item in data:
            if isinstance(item, str):
                mid = item.strip()
                if mid and mid not in seen:
                    seen.add(mid)
                    out.append({"id": mid, "label": mid, "description": ""})
            elif isinstance(item, dict):
                mid = str(item.get("modelId") or item.get("id") or item.get("model") or "").strip()
                if mid and mid not in seen:
                    seen.add(mid)
                    lbl = str(item.get("displayName") or item.get("name") or mid).strip()
                    out.append({"id": mid, "label": lbl, "description": str(item.get("description") or "").strip()})
        return out
    # 2. Fall back to parsing text lines (e.g. "gemini-4-carbon  Gemini 4 Carbon" or "* gemini-4-neon")
    model_id_re = re.compile(r"\b((?:gemini|claude|gpt|gemma|o[134])[-a-z0-9._]*)\b", re.I)
    for line in raw.splitlines():
        m = model_id_re.search(line)
        if not m:
            continue
        mid = m.group(1).strip()
        if mid and mid not in seen:
            seen.add(mid)
            label = line[m.end():].strip() or mid
            out.append({"id": mid, "label": label, "description": ""})
    return out


def discover(p: dict, timeout_s: float = 15) -> list[str]:
    if p.get("type") == "claude_cli":
        return ["haiku", "sonnet", "opus"]
    if p.get("type") == "antigravity_cli":
        cmd = str((p.get("harness") or {}).get("command") or p.get("command") or "agy").strip()
        key = get_key(p.get("key_env"))
        env = dict(os.environ)
        if key:
            env["GEMINI_API_KEY"] = key
        live = list_antigravity_cli_models(cmd, env=env, timeout_s=timeout_s)
        ids = [m["id"] for m in live]
        return ids or list(antigravity.FALLBACK_MODELS)
    if p.get("type") == "gemini_cli":
        cmd = str((p.get("harness") or {}).get("command") or p.get("command") or "gemini").strip()
        key = get_key(p.get("key_env"))
        env = dict(os.environ)
        if key:
            env["GEMINI_API_KEY"] = key
        live = list_gemini_cli_models(cmd, env=env, timeout_s=timeout_s)
        if live:
            ids = [m["id"] for m in live]
            for fallback_id in GEMINI_CLI_MODELS:
                if fallback_id not in ids and fallback_id in ("gemini-2.5-pro", "gemini-2.5-flash"):
                    ids.append(fallback_id)
            return ids
        return list(GEMINI_CLI_MODELS)
    if p.get("type") == "fake":
        return ["fake-1", "fake-2", "fake-3"]
    import httpx
    key = get_key(p.get("key_env"))
    if p.get("type") == "anthropic":
        r = httpx.get((p.get("base_url") or "https://api.anthropic.com").rstrip("/") + "/v1/models", timeout=timeout_s,
                      headers={"x-api-key": key or "", "anthropic-version": "2023-06-01"})
    else:
        r = httpx.get((p.get("base_url") or "").rstrip("/") + "/models", timeout=timeout_s,
                      headers={"Authorization": f"Bearer {key}"} if key else {})
    if r.status_code >= 400:
        raise LLMError(f"HTTP {r.status_code}: {r.text[:200]}")
    data = r.json()
    items = data.get("data") if isinstance(data, dict) else data
    return sorted({str(m.get("id")) for m in (items or []) if isinstance(m, dict) and m.get("id")})[:300]


def test(pid: str, p: dict, model: str) -> dict:
    t0 = time.monotonic()
    try:
        prov = build(pid, p)
        r = prov.complete(model=model, system="Reply with the single word OK.", messages=[{"role": "user", "content": "ping"}],
                          max_tokens=8, temperature=None)
        return {"ok": True, "ms": round((time.monotonic() - t0) * 1000), "reply": (r.text or "")[:80], "model": r.model}
    except Exception as exc:  # noqa: BLE001 - report any failure to the user
        return {"ok": False, "ms": round((time.monotonic() - t0) * 1000), "error": str(exc)[:300]}


def hermes() -> dict | None:
    """Hermes Agent's model setup (no key values): what an import would bring in."""
    f = HERMES / "config.yaml"
    if not f.exists():
        return None
    try:
        d = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return None
    env_keys = set()
    if (HERMES / ".env").exists():
        for line in (HERMES / ".env").read_text(encoding="utf-8", errors="replace").splitlines():
            k, sep, v = line.partition("=")
            if sep and v.strip():
                env_keys.add(k.strip())
    model = d.get("model") or {}
    providers = {}
    for pid, p in (d.get("providers") or {}).items():
        if isinstance(p, dict) and p.get("base_url"):
            providers[re.sub(r"[^a-z0-9_-]", "-", str(pid).lower())[:40]] = {
                "name": p.get("name") or pid, "type": "openai", "base_url": p["base_url"], "key_env": p.get("key_env") or "",
                "models": list((p.get("models") or {}).keys()) or ([p["model"]] if p.get("model") else []),
                "tiers": {1: p.get("model"), 2: p.get("model"), 3: p.get("model")} if p.get("model") else {},
                "key_in_hermes": bool(p.get("key_env") and p.get("key_env") in env_keys)}
    return {"model": {"provider": model.get("provider"), "default": model.get("default"), "base_url": model.get("base_url"),
                      "api_mode": model.get("api_mode")}, "providers": providers,
            "keys_in_hermes": sorted(k for k in env_keys if k.endswith(("_API_KEY", "_KEY", "_TOKEN")))}


def import_hermes(copy_keys: bool = False) -> dict:
    h = hermes()
    if h is None:
        raise ModelConfigError("no Hermes Agent config found at ~/.hermes/config.yaml")
    data = load()
    for pid, p in h["providers"].items():
        p = {k: v for k, v in p.items() if k != "key_in_hermes"}
        if p.get("key_env") and not KEY_ENV_RE.match(p["key_env"]):
            p["key_env"] = ""
        data["providers"][pid] = p
        if copy_keys and p.get("key_env"):
            for line in (HERMES / ".env").read_text(encoding="utf-8", errors="replace").splitlines():
                k, sep, v = line.partition("=")
                if sep and k.strip() == p["key_env"] and v.strip():
                    set_key(p["key_env"], v.strip())
    return save(data)
