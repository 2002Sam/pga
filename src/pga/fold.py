"""上下文折叠: the older part of a long conversation, folded by topic instead of cut off.

Model handoffs keep recent messages and use the configured summarizer for older content.
When the model is unavailable, local excerpts keep the handoff within its byte budget.
The separate fold_turns helper folds topic segments locally for conversation previews.

The idea follows VCPToolBox's context folding (lioensky/VCPToolBox, CC BY-NC-SA): only the outline of the idea is
borrowed, none of its code.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable

from pga.knowledge.uploads import _grams

RECENT = 6           # exchanges the composer already sends verbatim
OPEN = 2             # segments that may unfold in full
OPEN_MIN = 0.1       # how close to the question a segment must be to unfold
FULL_CHARS = 1800    # per answer, when unfolded
BUDGET = 24000       # characters for the whole block


def _clip(t: str, n: int) -> str:
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    return t if len(t) <= n else t[: n - 1] + "…"


COMMON = {"什么", "怎么", "一下", "一个", "这个", "那个", "可以", "我们", "你的", "我的", "没有", "现在", "是不", "不是", "就是", "还有",
          "the", "and", "for", "you", "this", "that", "what", "how"}


def closeness(question: str, text: str) -> float:
    """Shared words and character pairs (common ones aside), against the size of both; 0 below two shared."""
    q, g = set(_grams(question)) - COMMON, set(_grams(text)) - COMMON
    shared = len(q & g)
    if shared < 2:
        return 0.0
    return shared / math.sqrt(len(g) * len(q))


def fold_turns(turns: list[dict], segs: list[dict], question: str, recent: int = RECENT) -> str:
    """turns: [{role, text}] oldest first; segs: [{from, to, title}] over your questions (1-based). The older turns,
    folded or unfolded by how close each segment is to the question."""
    exchanges: list[tuple[str, str]] = []
    for t in turns:
        if t.get("role") == "user":
            exchanges.append((str(t.get("text") or ""), ""))
        elif exchanges and not exchanges[-1][1]:
            exchanges[-1] = (exchanges[-1][0], str(t.get("text") or ""))
    older = exchanges[:-recent] if recent else exchanges
    if not older:
        return ""
    n = len(older)
    segs = [s for s in (segs or []) if isinstance(s, dict) and int(s.get("from") or 0) <= n] or [{"from": 1, "to": n, "title": ""}]
    parts = []
    for s in segs:
        a, b = max(1, int(s["from"])), min(n, int(s.get("to") or n))
        if b < a:
            continue
        xs = older[a - 1:b]
        text = " ".join([s.get("title") or ""] + [q for q, _ in xs])
        parts.append({"from": a, "to": b, "title": s.get("title") or "", "xs": xs, "score": closeness(question, text)})
    for p in sorted(parts, key=lambda p: -p["score"])[:OPEN]:
        p["open"] = p["score"] >= OPEN_MIN
    out, used = [], 0
    for p in parts:
        head = f"[{p['from']}–{p['to']}] {p['title'] or 'earlier'}"
        if p.get("open"):
            body = "\n".join(f"User: {_clip(q, 1200)}\nAssistant: {_clip(a, FULL_CHARS)}" for q, a in p["xs"])
            block = f"{head} (shown in full: the question comes back to it)\n{body}"
        else:
            qs = " / ".join(_clip(q, 90) for q, _ in p["xs"][:5]) + (f" / … {len(p['xs']) - 5} more" if len(p["xs"]) > 5 else "")
            block = f"{head} (folded) — asked: {qs}; it got to: {_clip(p['xs'][-1][1], 220)}"
        if used + len(block) > BUDGET:
            block = f"{head} (folded)"
        out.append(block)
        used += len(block)
    return ("<earlier_in_this_conversation note=\"the part before the recent turns, by topic: far topics are folded to what was asked "
            "and where it got to, the ones the question comes back to are in full\">\n" + "\n\n".join(out) + "\n</earlier_in_this_conversation>")


def earlier(rt, user, key: str, question: str, recent: int = RECENT) -> str:
    """For an ask in a conversation of PGA's own: its older turns, folded (empty when it is short)."""
    if not key or not key.startswith("chat:"):
        return ""
    from pga.chats import history
    turns = history(rt, user, key)
    if sum(1 for t in turns if t.get("role") == "user") <= recent:
        return ""
    from pga.worldtree import WorldTree
    leaf = WorldTree(rt).leaf_of(user, key)
    segs = (((leaf.data or {}).get("segments") or {}).get("list") or []) if leaf is not None else []
    return fold_turns(turns, segs, question, recent)


# Budget for historical text only. UTF-8 bytes work across CLI and API providers
# without assuming they share a tokenizer. Leave room for labels and separators.
HANDOFF_BYTES = 24 * 1024
_OLDER_BYTES = 6000
_HISTORY_GAP = "\n[…]\n"


def _excerpt(text: str, size: int) -> str:
    """Retain the opening and the conclusion, including formatting such as code."""
    raw = text.encode("utf-8")
    if len(raw) <= size:
        return text
    space = size - len(_HISTORY_GAP.encode())
    head = space // 2
    return raw[:head].decode("utf-8", "ignore") + _HISTORY_GAP + raw[-(space - head):].decode("utf-8", "ignore")


def compact_history(turns: list[dict], question: str, earlier: str = "",
                    *, summarize: Callable[[list[dict]], str] | None = None) -> tuple[str, list[dict]]:
    """Prepare bounded historical excerpts plus role-preserving recent messages.

    The current request (including its attachments) is kept outside this budget.
    Small histories pass through intact. A summarizer can process the older turns
    and any recent messages too long to preserve verbatim. Spend most of the space
    on the latest four messages, less on the preceding eight, and a shared
    allowance on older material. Preserve chronological order after selection.
    """
    rows = [{"role": "user" if t.get("role") == "user" else "assistant", "text": str(t["text"])}
            for t in turns if isinstance(t, dict) and t.get("text")]
    if len(rows) <= 12 and sum(len(r["text"].encode()) + 12 for r in rows) + len(earlier.encode()) + 2 <= HANDOFF_BYTES:
        return earlier, rows

    cut = max(0, len(rows) - 12)
    # Keep a leading answer with its preceding question in the historical block.
    if cut and rows[cut]["role"] == "assistant":
        cut += 1
    recent = rows[cut:]
    older = rows[:cut]
    if summarize:
        records = ([{"role": "Earlier context", "text": earlier}] if earlier else []) + older
        # A single recent reply can exhaust the budget on its own. Let the model
        # read the complete message, including any middle the direct excerpt loses.
        reserved = _recent_excerpts(recent, _OLDER_BYTES)
        records.extend(original for original, clipped in zip(recent, reserved)
                       if original["text"] != clipped["text"])
        if records:
            generated = summarize(records)
            if generated:
                summary = _excerpt("Model-generated conversation summary (historical context):\n" + generated, _OLDER_BYTES)
                return summary, _recent_excerpts(recent, len(summary.encode()))
    summary = _older_excerpts(older, question, earlier) if older else _excerpt(earlier, _OLDER_BYTES)
    return summary, _recent_excerpts(recent, len(summary.encode()))


def _recent_excerpts(recent: list[dict], summary_bytes: int) -> list[dict]:
    available = HANDOFF_BYTES - summary_bytes - 12 * len(recent) - 2
    # Give the latest two normal exchanges five shares per message. Reassign any
    # unused shares to the newest messages first (e.g. one long answer among short replies).
    weights = [5 if i >= len(recent) - 4 else 1 for i in range(len(recent))]
    sizes = [len(row["text"].encode()) for row in recent]
    total_weight = sum(weights)
    shares = [min(size, available * weight // total_weight) for size, weight in zip(sizes, weights)]
    spare = available - sum(shares)
    for i in reversed(range(len(recent))):
        extra = min(spare, sizes[i] - shares[i])
        spare -= extra
        shares[i] += extra
    return [{**row, "text": _excerpt(row["text"], size)} for row, size in zip(recent, shares)]


def _older_excerpts(rows: list[dict], question: str, earlier: str) -> str:
    prefix = _excerpt(earlier, _OLDER_BYTES // 3) + "\n" if earlier else ""
    label = "Earlier conversation excerpts (historical context):\n"
    remaining = _OLDER_BYTES - len((prefix + label).encode())
    groups = []
    for i, row in enumerate(rows):
        if not groups or row["role"] == "user":
            groups.append([])
        age = len(rows) - i
        excerpt = _excerpt(row["text"], 360 if age <= 12 else 170)
        groups[-1].append(f"{row['role'].capitalize()}: {excerpt}")
    excerpts = [_excerpt("\n".join(group), 800) for group in groups]
    # The opening goal and latest developments have priority, then earlier
    # exchanges relevant to this question. Cost includes each line separator.
    query = _excerpt(question, 1200)
    order = sorted(range(len(excerpts)), key=lambda i: (
        i == 0, i >= len(excerpts) - 3, closeness(query, excerpts[i]), i), reverse=True)
    kept = []
    for i in order:
        cost = len(excerpts[i].encode()) + 1
        if cost <= remaining:
            kept.append(i)
            remaining -= cost
    return prefix + label + "\n".join(excerpts[i] for i in sorted(kept))
