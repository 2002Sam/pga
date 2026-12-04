"""备忘: free-standing memos you open from the top-right (＋ 新备忘). Each is a Markdown file kept verbatim; paragraphs are
separated by a blank line (two Enters). A paragraph that is only `![](img/<name>)` is a picture, only `[[ref:<kind>:<key>|<title>]]`
is a link to something in PGA (a conversation, a document). Pictures sit beside the memos in img/. PGA never edits a memo."""
from __future__ import annotations

import base64
import json
import re
import time
import uuid
from pathlib import Path

from pga.agents.pool import ROOT

MEMO_DIR = ROOT.parent / "notes" / "memos"       # ~/Documents/PGA/notes/memos/<user>/<id>.md
MAX_BYTES = 1_000_000
MAX_IMG = 12_000_000
_ID = re.compile(r"^[a-z0-9]{6,20}$")
_IMG = re.compile(r"^[a-z0-9]{6,20}\.(png|jpg|gif|webp)$")
_MIME = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}


class MemoConflict(ValueError):
    """The memo changed in another window since this one loaded it."""


def _dir(user_id: uuid.UUID) -> Path:
    return MEMO_DIR / str(user_id)


def _check(mid: str) -> str:
    if not _ID.match(mid or ""):
        raise ValueError("bad memo id")
    return mid


def _meta(d: Path, mid: str) -> dict:
    try:
        return json.loads((d / f"{mid}.json").read_text())
    except (OSError, ValueError):
        return {}


def _title(text: str) -> str:
    for line in (text or "").splitlines():
        line = re.sub(r"!\[\]\([^)]*\)|\[\[ref:[^|\]]*\|([^\]]*)\]\]", r"\1", line)
        line = re.sub(r"^[ \t]*- \[[ xX]\] ", "", line).strip().lstrip("#").strip()
        if line:
            return line[:60]
    return ""


def listing(user_id: uuid.UUID) -> list[dict]:
    d = _dir(user_id)
    out = []
    for p in d.glob("*.md") if d.exists() else []:
        m = _meta(d, p.stem)
        try:
            text = p.read_text()
        except OSError:
            continue
        out.append({"id": p.stem, "title": m.get("title") or _title(text) or "", "updated": m.get("updated") or "",
                    "ts": p.stat().st_mtime})
    return sorted(out, key=lambda x: -x["ts"])


def create(user_id: uuid.UUID) -> dict:
    mid = uuid.uuid4().hex[:10]
    return write(user_id, mid, "", None, new=True)


def read(user_id: uuid.UUID, mid: str) -> dict:
    d = _dir(user_id)
    p = d / f"{_check(mid)}.md"
    if not p.exists():
        raise FileNotFoundError(mid)
    m = _meta(d, mid)
    return {"id": mid, "text": p.read_text(), "rev": int(m.get("rev") or 0), "updated": m.get("updated") or "", "path": str(p)}


def write(user_id: uuid.UUID, mid: str, text: str, rev: int | None, new: bool = False) -> dict:
    d = _dir(user_id)
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{_check(mid)}.md"
    if not new and not p.exists():
        raise FileNotFoundError(mid)
    m = _meta(d, mid)
    cur = int(m.get("rev") or 0)
    if rev is not None and int(rev) != cur:
        raise MemoConflict("the memo changed in another window; reload it")
    if len(text.encode()) > MAX_BYTES:
        raise ValueError("the memo is over 1 MB")
    tmp = d / f"{mid}.md.tmp"
    tmp.write_text(text)
    tmp.replace(p)
    m.update({"rev": cur + 1, "updated": time.strftime("%Y-%m-%dT%H:%M:%S")})
    (d / f"{mid}.json").write_text(json.dumps(m, ensure_ascii=False))
    return read(user_id, mid)


def delete(user_id: uuid.UUID, mid: str) -> None:
    """Moved to .trash/ rather than erased."""
    d = _dir(user_id)
    t = d / ".trash"
    t.mkdir(parents=True, exist_ok=True)
    for ext in ("md", "json"):
        p = d / f"{_check(mid)}.{ext}"
        if p.exists():
            p.replace(t / f"{int(time.time())}-{p.name}")


def save_image(user_id: uuid.UUID, data_url: str) -> str:
    m = re.match(r"^data:(image/[a-z+.-]+);base64,(.*)$", data_url or "", re.S)
    if not m or m.group(1) not in _MIME:
        raise ValueError("only png, jpeg, gif and webp pictures")
    raw = base64.b64decode(m.group(2), validate=False)
    if len(raw) > MAX_IMG:
        raise ValueError("the picture is over 12 MB")
    d = _dir(user_id) / "img"
    d.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex[:12]}.{_MIME[m.group(1)]}"
    (d / name).write_bytes(raw)
    return name


def image_path(user_id: uuid.UUID, name: str) -> Path:
    if not _IMG.match(name or ""):
        raise FileNotFoundError(name)
    p = _dir(user_id) / "img" / name
    if not p.exists():
        raise FileNotFoundError(name)
    return p


# ------------------------------------------------ L1 lexical retrieval for memo @ suggestions
_ZH_PARTICLES = re.compile(r"[的了和与在是将把被给向到于之及其并或等]+")
_SUGGEST_STOP = frozenset({
    "什么", "怎么", "如何", "一下", "这个", "那个", "帮我", "尝试",
    "查看", "看目", "目前", "今天", "需要", "事情", "进行", "处理", "关于",
    "the", "and", "for", "with", "that", "this", "from", "into",
})


def _clean_query(raw: str) -> str:
    s = re.sub(r"\[\[ref:[^|\]]*\|([^\]]*)\]\]", r" \1 ", str(raw or ""))
    s = re.sub(r"^[ \t]*- \[[ xX]\]\s*", "", s)
    s = re.sub(r"^[ \t]*\d+[.、)\s]+", "", s)
    return re.sub(r"\s+", " ", s).strip()[:300]


def _suggest_tokens(query: str) -> tuple[set[str], set[str]]:
    low = query.lower()
    en = {w for w in re.findall(r"[a-z0-9_.-]{2,}", low)}
    zh_chunks = []
    for run in re.findall(r"[\u4e00-\u9fff]+", query):
        for seg in _ZH_PARTICLES.split(run):
            if len(seg) >= 2:
                zh_chunks.append(seg)
    zh_bi = {w[i:i + 2] for w in zh_chunks for i in range(len(w) - 1)}
    phrases = {w.lower() for w in zh_chunks if 2 <= len(w) <= 6} | {w for w in en if len(w) >= 3}
    raw_terms = en | zh_bi
    filtered = raw_terms - _SUGGEST_STOP
    terms = filtered if filtered else raw_terms
    return terms, phrases - _SUGGEST_STOP


def _snippet(text: str, needles: list[str], limit: int = 72) -> str:
    flat = re.sub(r"\s+", " ", str(text or "")).strip()
    if not flat:
        return ""
    low = flat.lower()
    pos = -1
    for n in needles:
        if not n:
            continue
        i = low.find(n.lower())
        if i >= 0 and (pos < 0 or i < pos):
            pos = i
    if pos < 0:
        return flat[:limit] + ("…" if len(flat) > limit else "")
    start = max(0, pos - 18)
    end = min(len(flat), start + limit)
    return ("…" if start > 0 else "") + flat[start:end].strip() + ("…" if end < len(flat) else "")


def _score_pair(title: str, body: str, terms: set[str], phrases: set[str], clean_low: str) -> tuple[float, bool]:
    t_low = (title or "").lower()
    b_low = (body or "").lower()
    t_hits = {t for t in terms if t in t_low}
    b_hits = {t for t in terms if t in b_low}
    all_hits = t_hits | b_hits
    exact_t = bool(clean_low) and len(clean_low) >= 2 and clean_low in t_low
    exact_b = bool(clean_low) and len(clean_low) >= 2 and clean_low in b_low
    if not all_hits and not exact_t and not exact_b:
        return 0.0, False
    n = max(1, len(terms))
    score = (len(all_hits) / n) + 1.35 * (len(t_hits) / n)
    if any(p in t_low for p in phrases):
        score += 0.55
    if any(p in b_low for p in phrases):
        score += 0.25
    if exact_t:
        score += 0.85
    elif exact_b:
        score += 0.35
    return score, bool(t_hits or exact_t)


def _recency_boost(dt) -> float:
    if dt is None:
        return 0.0
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    days = max(0.0, (now - dt).total_seconds() / 86400.0)
    return 0.32 / (1.0 + days / 4.0)


def suggest(rt, user, query: str, open_keys: list[str] | None = None, limit: int = 6) -> dict:
    """Fast L1 lexical retrieval across conversations, category managers, and knowledge docs for memo @ mentions."""
    from sqlalchemy import or_, select

    from pga import projectsort
    from pga.chats import HIDDEN
    from pga.db.models import AgentConversation, AgentRun, Body, LinkedAgent
    from pga.tree import _answer

    clean = _clean_query(query)
    if len(clean) < 2:
        return {"query": clean, "items": []}
    terms, phrases = _suggest_tokens(clean)
    if not terms:
        return {"query": clean, "items": []}
    clean_low = clean.lower()
    needles = sorted(phrases, key=len, reverse=True) + sorted(terms, key=len, reverse=True)
    open_set = {str(k) for k in (open_keys or []) if k}
    limit = max(1, min(12, int(limit or 6)))

    prefs = user.preferences or {}
    titles = prefs.get("chat_titles") or {}
    st = projectsort.state(user)
    merged = st.get("merged") or {}
    proj_of = st.get("of") or {}

    def project_for(key: str) -> str:
        p = proj_of.get(key) or ""
        return merged.get(p, p) if p else ""

    # Prepare SQL LIKE pre-filter patterns (including \uXXXX JSON-escaped Chinese).
    sql_terms = sorted(terms, key=lambda x: (-len(x), x))[:12]
    sql_terms += [json.dumps(t, ensure_ascii=True)[1:-1] for t in sql_terms if not t.isascii()]
    patterns = ["%" + t.replace("\\", "\\\\").replace("_", "\\_") + "%" for t in sql_terms]

    # Title-matched conversation keys from preferences (catches title-only hits immediately).
    title_matched_keys = [
        k for k, t in titles.items()
        if isinstance(t, str) and not k.startswith(HIDDEN + ("regen:", "chat:pm-"))
        and any(term in t.lower() for term in terms)
    ][:60]

    conv_best: dict[str, dict] = {}
    skip_prefix = HIDDEN + ("regen:", "chat:pm-")

    # 1a. Native conversations (AgentRun)
    run_filters = [or_(AgentRun.prompt.ilike(p, escape="\\"), AgentRun.output.ilike(p, escape="\\")) for p in patterns]
    if title_matched_keys:
        run_filters.append(AgentRun.data["conversation"].as_string().in_(title_matched_keys))
    if run_filters:
        q_runs = (
            select(AgentRun)
            .where(
                AgentRun.user_id == user.id,
                AgentRun.parent_id.is_(None),
                AgentRun.workflow == "ask",
                AgentRun.status == "SUCCEEDED",
                or_(*run_filters),
            )
            .order_by(AgentRun.started_at.desc())
            .limit(180)
        )
        for r in rt.session.scalars(q_runs):
            d = r.data or {}
            if d.get("regen_of") or d.get("note") or d.get("node"):
                continue
            key = str(d.get("conversation") or f"run:{r.id}")
            if key.startswith(skip_prefix):
                continue
            title = titles.get(key) or " ".join((r.prompt or "").split())[:60] or key
            body = f"{r.prompt or ''}\n{_answer(r.output) or ''}"
            base, title_hit = _score_pair(title, body, terms, phrases, clean_low)
            if base <= 0:
                continue
            score = base + _recency_boost(r.started_at) + (0.24 if key in open_set else 0.0)
            prev = conv_best.get(key)
            if prev is None or score > prev["score"]:
                snip = _snippet(body, needles) if not title_hit or any(t in body.lower() for t in terms) else ""
                conv_best[key] = {
                    "kind": "conv",
                    "key": key,
                    "title": title[:80],
                    "project": project_for(key),
                    "snippet": snip,
                    "reason": "标题匹配" if title_hit else "对话内容命中",
                    "score": score,
                    "open": key in open_set,
                }

    # 1b. Imported conversations (AgentConversation)
    imp_filters = [or_(AgentConversation.title.ilike(p, escape="\\"), AgentConversation.excerpt.ilike(p, escape="\\")) for p in patterns]
    imp_ids = []
    for k in title_matched_keys:
        if k.startswith("c:"):
            try:
                imp_ids.append(uuid.UUID(k[2:]))
            except ValueError:
                pass
    if imp_ids:
        imp_filters.append(AgentConversation.id.in_(imp_ids))
    if imp_filters:
        q_imp = (
            select(AgentConversation, LinkedAgent)
            .join(LinkedAgent, AgentConversation.linked_agent_id == LinkedAgent.id)
            .where(LinkedAgent.user_id == user.id, or_(*imp_filters))
            .order_by(AgentConversation.updated_at.desc().nulls_last())
            .limit(60)
        )
        for c, _a in rt.session.execute(q_imp):
            key = f"c:{c.id}"
            title = titles.get(key) or re.sub(r"^\[[^\]]*\]\s*", "", c.title or "")[:80] or key
            body = c.excerpt or ""
            base, title_hit = _score_pair(title, body, terms, phrases, clean_low)
            if base <= 0:
                continue
            score = base + _recency_boost(c.updated_at or c.started_at or c.created_at) + (0.24 if key in open_set else 0.0)
            prev = conv_best.get(key)
            if prev is None or score > prev["score"]:
                conv_best[key] = {
                    "kind": "conv",
                    "key": key,
                    "title": title,
                    "project": project_for(key),
                    "snippet": _snippet(body, needles),
                    "reason": "标题匹配" if title_hit else "对话内容命中",
                    "score": score,
                    "open": key in open_set,
                }

    # Aggregate conversation scores by project to help surface the right Category Manager.
    proj_hits: dict[str, list[float]] = {}
    for item in conv_best.values():
        p = item.get("project")
        if p and p != projectsort.EVERYDAY:
            proj_hits.setdefault(p, []).append(item["score"])

    # 2. Category Managers
    candidates: list[dict] = list(conv_best.values())
    shared = prefs.get("project_shared") or {}
    about = st.get("about") or {}
    seen_projs: set[str] = set()
    for p in list(st.get("list") or []):
        p = merged.get(p, p)
        if not p or p in seen_projs or p == projectsort.EVERYDAY:
            continue
        seen_projs.add(p)
        cfg = shared.get(p) or {}
        aliases = " ".join(projectsort.ALIASES.get(p, []))
        mgr_body = "\n".join(filter(None, [
            about.get(p, ""), aliases,
            cfg.get("instructions", ""), cfg.get("resources", ""), cfg.get("memory", ""),
        ]))
        base, title_hit = _score_pair(p, mgr_body, terms, phrases, clean_low)
        c_scores = proj_hits.get(p) or []
        agg = (0.42 * max(c_scores) + min(0.32, 0.09 * len(c_scores))) if c_scores else 0.0
        total = base + agg + (0.2 if f"mgr:{p}" in open_set else 0.0)
        if total < 0.35:
            continue
        if base > 0 and not title_hit:
            snip = _snippet(mgr_body, needles)
            reason = "项目资料命中"
        elif c_scores:
            snip = f"分类下 {len(c_scores)} 段相关对话"
            reason = "分类管理员"
        else:
            snip = _snippet(about.get(p, ""), needles)
            reason = "分类匹配"
        candidates.append({
            "kind": "mgr",
            "key": p,
            "project": p,
            "title": f"{p} · 管理员",
            "snippet": snip,
            "reason": reason,
            "score": total,
            "open": f"mgr:{p}" in open_set,
        })

    # 3. Knowledge base documents (Body kind == "database")
    q_docs = (
        select(Body)
        .where(Body.user_id == user.id, Body.kind == "database")
        .order_by(Body.compiled_at.desc().nulls_last())
        .limit(80)
    )
    for b in rt.session.scalars(q_docs):
        title = b.title or ""
        body = (b.description or "")[:40000]
        base, title_hit = _score_pair(title, body, terms, phrases, clean_low)
        if base < 0.35:
            continue
        score = base + _recency_boost(b.compiled_at)
        candidates.append({
            "kind": "doc",
            "key": str(b.id),
            "title": title[:80],
            "project": "",
            "snippet": _snippet(body, needles),
            "reason": "知识库文档",
            "score": score,
            "open": False,
        })

    candidates.sort(key=lambda x: x["score"], reverse=True)
    out = [{**x, "score": round(x["score"], 3)} for x in candidates[:limit]]
    return {"query": clean, "items": out}
