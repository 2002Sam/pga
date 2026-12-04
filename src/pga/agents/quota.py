"""How much each agent has left — one of the two things routing weighs (the other is preference).

Sources (an agent's `quota.source` in agents.yaml):

    deepseek_balance  DeepSeek's balance API (GET /user/balance); remaining = balance / `full` (CNY)
    codex_sessions    the ChatGPT/Codex rate limits Codex writes into ~/.codex/sessions (5-hour and weekly windows,
                      `used_percent` and `resets_at`); ChatGPT, Codex and Hermes (openai-codex) share them
    observed          PGA's own count of this agent's runs in a window (`window_runs` per `window_hours`), and any
                      "usage limit" error seen recently — the agent is treated as exhausted until the window passes

Only the rate-limit fields are read from Codex session files, never the conversations.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
import time
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import func, select

from pga.db.models import AgentRun
from pga.db.types import utcnow
from pga.agents import quota_pacing

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

log = logging.getLogger(__name__)
CODEX_SESSIONS = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
AUTH_ERROR = re.compile(r"(not logged in|authentication required|please run /login|unauthori[sz]ed|invalid api key|401|未登录)", re.I)
LIMIT_ERROR = re.compile(r"(usage limit|rate limit|quota|exceeded your|too many requests|429|limit reached|hit your [\w ]*limit|"
                         r"session limit|weekly limit|额度|用量已)", re.I)
_MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


def limit_resets(error: str, at: datetime) -> datetime | None:
    """When a limit the error names ends: Claude Code says "resets 8:40pm (Asia/Shanghai)" or "resets Oct 17 at 6pm
    (Asia/Shanghai)"; the older form ends in "|<epoch seconds>". None when it does not say."""
    m = re.search(r"\|(\d{10})\b", error or "")
    if m:
        return datetime.fromtimestamp(int(m.group(1)), timezone.utc)
    m = re.search(r"resets\s+(?:([A-Za-z]{3})[a-z]*\s+(\d{1,2})\s+at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\s*(?:\(([^)]+)\))?", error or "", re.I)
    if not m:
        return None
    mon, day, hh, mm, ap, tzname = m.groups()
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(tzname) if tzname else datetime.now().astimezone().tzinfo
    except Exception:  # noqa: BLE001 - an unknown zone: this machine's own
        tz = datetime.now().astimezone().tzinfo
    h = int(hh) % 12 + (12 if ap.lower() == "pm" else 0)
    local = at.astimezone(tz)
    if mon and _MONTHS.get(mon.lower()[:3]):
        t = local.replace(month=_MONTHS[mon.lower()[:3]], day=int(day), hour=h, minute=int(mm or 0), second=0, microsecond=0)
        if t < local - timedelta(days=1):                  # "Jan 2" said in late December
            t = t.replace(year=t.year + 1)
    else:
        t = local.replace(hour=h, minute=int(mm or 0), second=0, microsecond=0)
        if t <= local:
            t += timedelta(days=1)
    return t.astimezone(timezone.utc)
_CACHE: dict[str, tuple[float, "Quota"]] = {}


@dataclass
class Quota:
    remaining: float | None          # 0..1, None = unknown
    detail: str = ""
    source: str = ""
    resets_at: str | None = None
    exhausted: bool = False
    pace: dict | None = None

    def as_dict(self) -> dict:
        return asdict(self)

    def unavailable_reason(self, minimum: float) -> str:
        if self.exhausted or (self.remaining is not None and (self.remaining <= 0 or self.remaining < minimum)):
            detail = self.detail or (f"剩余 {self.remaining:.0%}" if self.remaining is not None else "额度已用尽")
            return f"剩余用量不足（{detail}）"
        return ""


_refresh_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="quota-refresh")
_refresh_lock = Lock()
_refreshing: dict[str, Future] = {}


def _cached(key: str, ttl: float, fn, deadline: float | None = None) -> Quota:
    def refresh():
        try:
            q = fn()
        except Exception as exc:  # noqa: BLE001
            log.info("quota %s failed: %s", key, exc)
            q = Quota(None, f"读取失败：{str(exc)[:80]}", key.split(":")[0])
        with _refresh_lock:
            if _refreshing.get(key) is future:
                _CACHE[key] = (time.monotonic(), q)
                del _refreshing[key]
        return q

    with _refresh_lock:
        hit = _CACHE.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        future = _refreshing.get(key)
        if future is None:
            future = _refreshing[key] = _refresh_pool.submit(refresh)
    try:
        return future.result(timeout=None if deadline is None else max(0., deadline - time.monotonic()))
    except TimeoutError:
        # Keep confirmed limits, and leave an unverified agent out of this assignment.
        return hit[1] if hit and hit[1].exhausted else Quota(0., "正在核实可用额度", key.split(":")[0], exhausted=True)


def clear() -> None:
    with _refresh_lock:
        _CACHE.clear()
        _refreshing.clear()


def deepseek_balance(full: float = 50.0, *, deadline=None) -> Quota:
    def look() -> Quota:
        import httpx

        from pga.llm.catalog import get_key
        key = get_key("DEEPSEEK_API_KEY")
        if not key:
            return Quota(None, "没有 DEEPSEEK_API_KEY", "deepseek_balance")
        r = httpx.get("https://api.deepseek.com/user/balance", headers={"Authorization": f"Bearer {key}"}, timeout=10)
        r.raise_for_status()
        d = r.json()
        infos = d.get("balance_infos") or []
        cny = next((i for i in infos if i.get("currency") == "CNY"), infos[0] if infos else {})
        total = float(cny.get("total_balance") or 0)
        sym = "¥" if cny.get("currency", "CNY") == "CNY" else "$"
        rem = max(0.0, min(1.0, total / full)) if full else None
        return Quota(rem, f"余额 {sym}{total:.2f}" + ("" if d.get("is_available", True) else " · 不可用"), "deepseek_balance",
                     exhausted=not d.get("is_available", True) or total <= 0)
    return _cached(f"deepseek_balance:{full}", 300, look, deadline)


@dataclass
class AntigravityQuota(Quota):
    credits: float | None = None
    groups: list | None = None


def antigravity_account(name, adapter) -> Quota:
    """Read the signed-in CLI account without submitting a model prompt."""
    exe = adapter.exe()
    source = "antigravity_account"
    if not exe:
        return Quota(None, "找不到 Antigravity CLI", source)
    env = adapter.env()

    def command(which, cwd):
        try:
            run = subprocess.run(
                [exe, "--settings", '{"disableSlashCommands":false}', "-p", "/" + which,
                 "--output-format", "json", "--print-timeout", "10s"],
                cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
            cmd = json.loads(run.stdout).get("command", {})
            if run.returncode == 0 and cmd.get("name") == which and isinstance(cmd.get("data"), dict):
                return cmd["data"]
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
            pass
        return {}

    def look():
        with tempfile.TemporaryDirectory(prefix="pga-agy-quota-") as cwd:
            usage = command("usage", cwd)
            credits = command("credits", cwd).get("remaining_credits")
        if type(credits) not in (int, float) or credits < 0:
            credits = None
        groups = []
        for group in usage.get("groups") or []:
            if not isinstance(group, dict) or not isinstance(group.get("name"), str):
                continue
            buckets = []
            for bucket in group.get("buckets") or []:
                if not isinstance(bucket, dict):
                    continue
                fraction = bucket.get("remaining_fraction")
                if type(fraction) not in (int, float) or not 0 <= fraction <= 1:
                    continue
                reset = bucket.get("reset_time")
                buckets.append({"window": bucket.get("window") or bucket.get("name"), "remaining": fraction,
                                "resets_at": reset if reset and not str(reset).startswith("1970-01-01") else None})
            if buckets:
                groups.append({"name": group["name"], "buckets": buckets})
        detail = "Antigravity CLI" if groups or credits is not None else "无法读取账户额度，请检查 agy /usage 和 /credits"
        return AntigravityQuota(None, detail, source, credits=credits, groups=groups)

    account = hashlib.sha256(json.dumps(env, sort_keys=True).encode()).hexdigest()
    return _cached(f"{source}:{name}:{exe}:{account}", 60, look)


def session_root(env: dict) -> Path:
    return Path(env["CODEX_HOME"]).expanduser() / "sessions" if env.get("CODEX_HOME") else CODEX_SESSIONS


def codex_sessions(root: Path | None = None, *, deadline=None) -> Quota:
    root = root or CODEX_SESSIONS

    def look() -> Quota:
        files = sorted(root.glob("*/*/*/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:6]
        best, when = None, None
        now = utcnow()
        for f in files:
            modified = datetime.fromtimestamp(f.stat().st_mtime, timezone.utc)
            if best and (now - modified).total_seconds() > 2 * quota_pacing.HOUR:
                break
            with f.open("rb") as fh:
                for raw in fh:
                    if b'"rate_limits"' not in raw:
                        continue
                    try:
                        event = json.loads(raw)
                    except ValueError:  # a CLI append may still be in flight
                        continue
                    if not isinstance(event, dict):
                        continue
                    payload = event.get("payload")
                    limits = event.get("rate_limits") or (payload.get("rate_limits") if isinstance(payload, dict) else None)
                    if not isinstance(limits, dict) or not any(isinstance(limits.get(k), dict) for k in ("primary", "secondary")):
                        continue
                    try:
                        at = datetime.fromisoformat(event.get("timestamp") or "")
                    except (TypeError, ValueError):
                        at = None
                    if at and at.tzinfo and 0 <= (now - at).total_seconds() <= 2 * quota_pacing.HOUR:
                        quota_pacing.observe(root, limits, at.timestamp())
                    stamp = at if at and at.tzinfo else modified
                    if when is None or stamp >= when:
                        best, when = limits, stamp
        if not best:
            return Quota(None, "还没有 Codex 额度记录（用一次 ChatGPT/Codex 后出现）", "codex_sessions")
        parts, used, reset = [], 0.0, None
        for name, label in (("primary", "主窗口"), ("secondary", "次窗口")):
            w = best.get(name)
            if not isinstance(w, dict) or w.get("used_percent") is None:
                continue
            u = float(w["used_percent"])
            mins = w.get("window_minutes") or 0
            span = "每周" if mins >= 7 * 24 * 60 else f"{round(mins / 60)} 小时" if mins else label
            ra = datetime.fromtimestamp(w["resets_at"], timezone.utc) if w.get("resets_at") else None
            if ra and ra < utcnow():
                u = 0.0                                              # that window has already reset
            parts.append(f"{span}已用 {u:.0f}%")
            if u >= used:
                used, reset = u, ra
        stale = f" · 截至 {when.astimezone().strftime('%m-%d %H:%M')}" if when and utcnow() - when > timedelta(hours=6) else ""
        return Quota(max(0.0, 1 - used / 100), " · ".join(parts) + stale, "codex_sessions",
                     resets_at=reset.isoformat() if reset else None, exhausted=used >= 100)
    return _cached(f"codex_sessions:{root}", 120, look, deadline)


def observed(session: "Session", agent: str, window_hours: float = 5, window_runs: int = 40, now: datetime | None = None) -> Quota:
    now = now or utcnow()
    since = now - timedelta(hours=window_hours)
    n = session.scalar(select(func.count()).select_from(AgentRun).where(
        AgentRun.agent == agent, AgentRun.started_at >= since, AgentRun.status.in_(["SUCCEEDED", "FAILED", "TIMEOUT"]),
        AgentRun.adapter != "pool")) or 0
    # the latest limit error in the last week; it holds until the time it names (or the window), unless a run got through since
    fails = session.execute(select(AgentRun.error, AgentRun.started_at).where(AgentRun.agent == agent, AgentRun.started_at >= now - timedelta(days=8),
                                                   AgentRun.status == "FAILED", AgentRun.error.is_not(None))
                            .order_by(AgentRun.started_at.desc()).limit(20))
    hit = next((r for r in fails if LIMIT_ERROR.search(r.error or "")), None)
    if hit is not None:
        until = limit_resets(hit.error or "", hit.started_at) or hit.started_at + timedelta(hours=window_hours)
        later = session.scalar(select(func.count()).select_from(AgentRun).where(
            AgentRun.agent == agent, AgentRun.started_at > hit.started_at, AgentRun.status == "SUCCEEDED", AgentRun.adapter != "pool")) or 0
        if now < until and not later:
            return Quota(0.0, f"触到用量上限（{hit.started_at.astimezone().strftime('%m-%d %H:%M')}），{until.astimezone().strftime('%m-%d %H:%M')} 重置",
                         "observed", until.isoformat(), exhausted=True)
    rem = max(0.0, 1 - n / window_runs) if window_runs else None
    return Quota(rem, f"{window_hours:g} 小时内用了 {n} / {window_runs} 次", "observed")


def needs_login(session: "Session", agent: str, now: datetime | None = None, cleared: datetime | None = None) -> Quota | None:
    """The agent's latest run (within 6 h) failed for want of a login or token: skip it until a run succeeds — or
    until a link check (`cleared`) found it signed in again."""
    now = now or utcnow()
    since = max(now - timedelta(hours=6), cleared) if cleared else now - timedelta(hours=6)
    latest = session.execute(select(AgentRun.status, AgentRun.error, AgentRun.started_at).where(AgentRun.agent == agent, AgentRun.adapter != "pool",
                                                   AgentRun.started_at >= since)
                            .order_by(AgentRun.started_at.desc()).limit(1)).first()
    if latest and latest.status == "FAILED" and AUTH_ERROR.search(latest.error or ""):
        return Quota(0.0, "需要登录或令牌：" + (latest.error or "")[:60], "login",
                     (latest.started_at + timedelta(hours=6)).isoformat(), exhausted=True)
    return None


def codex_account_quota(name: str, cfg: dict, *, deadline=None) -> Quota:
    from pga.agents import links
    env = cfg.get("env") or {}
    root = session_root(env)
    live = links.live_quota(name) if env.get("CODEX_HOME") else links.shared_quota("codex_live")
    if live:
        q = Quota(live.get("remaining"), live.get("detail", ""), "codex_live", live.get("resets_at"), bool(live.get("exhausted")))
        if live.get("windows"):
            quota_pacing.observe(root, live["windows"], datetime.fromisoformat(live["at"]).timestamp())
        elif not quota_pacing.forecast(root, utcnow().timestamp()):
            codex_sessions(root, deadline=deadline)  # older persisted link records lack window data
    else:
        q = codex_sessions(root, deadline=deadline)
    pace = quota_pacing.forecast(root, utcnow().timestamp())
    if not pace:
        return q
    detail = (f" · {pace['window_minutes'] / 60:g} 小时窗口，日均可用 {pace['daily_budget']:.1f} 个百分点，"
              f"当前每天消耗 {pace['daily_rate']:.1f} 个百分点")
    return replace(q, detail=q.detail + detail, pace=pace)


def for_agent(session: "Session", name: str, cfg: dict, adapter_type: str, *, deadline=None) -> Quota:
    from pga.agents import links
    if adapter_type != "llm":
        blocked = needs_login(session, name, cleared=links.ok_at(name))
        if blocked:
            return blocked
    q = cfg.get("quota") or {}
    src = q.get("source") or ("observed" if adapter_type != "llm" else "none")
    if src == "deepseek_balance":
        return deepseek_balance(float(q.get("full", 50)), deadline=deadline)
    if src == "codex_sessions":
        return codex_account_quota(name, cfg, deadline=deadline)
    if src == "observed":
        return observed(session, name, float(q.get("window_hours", 5)), int(q.get("window_runs", 40)))
    return Quota(None, "", src)
