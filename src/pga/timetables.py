"""时间表 (Timetables): hourly time-blocking sheets (07:00 -> 03:00 next day, 20 hours)
that sit on the stage alongside 备忘 (memos). Tasks from memos can be dragged directly
as blocks onto hourly slots; each timetable is stored as a standalone JSON file."""
from __future__ import annotations

import datetime as _dt
import json
import re
import time
import uuid
from pathlib import Path

from pga.agents.pool import ROOT

TIMETABLE_DIR = ROOT.parent / "notes" / "timetables"  # ~/Documents/PGA/notes/timetables/<user>/<id>.json
START_HOUR = 7    # 07:00
END_HOUR = 27     # 03:00 next day ("晚上3.")
TOTAL_MINUTES = (END_HOUR - START_HOUR) * 60  # 1200 minutes (20 hours)
MAX_BYTES = 500_000
MAX_BLOCKS = 200
COLORS = ("amber", "blue", "green", "violet", "rose", "teal", "slate")
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{2,31}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


class TimetableConflict(ValueError):
    """The timetable changed in another window since this one loaded it."""


def _dir(user_id: uuid.UUID) -> Path:
    return TIMETABLE_DIR / str(user_id)


def _check(tid: str) -> str:
    if not _ID.match(tid or ""):
        raise ValueError("bad timetable id")
    return tid


def _clean_date(raw: str | None) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if not _DATE.match(s):
        raise ValueError("bad date format (expected YYYY-MM-DD)")
    try:
        _dt.date.fromisoformat(s)
    except ValueError as exc:
        raise ValueError("invalid calendar date") from exc
    return s


def default_title(date_str: str | None = None) -> str:
    if date_str and _DATE.match(date_str):
        try:
            d = _dt.date.fromisoformat(date_str)
            return f"{d.month}月{d.day}日 · {_WEEKDAYS_ZH[d.weekday()]}"
        except ValueError:
            pass
    return "时间表"


def _normalize_ref(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "").strip()[:24]
    key = str(raw.get("key") or "").strip()[:300]
    title = str(raw.get("title") or key).strip()[:120]
    if not kind or not key:
        return None
    return {"kind": kind, "key": key, "title": title}


def _normalize_block(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("each block must be an object")
    bid = re.sub(r"[^a-zA-Z0-9_-]", "", str(raw.get("id") or ""))[:32] or uuid.uuid4().hex[:10]
    title = str(raw.get("title") or "").replace("\r", " ").replace("\n", " ").strip()[:200]
    try:
        start_min = int(raw.get("start_min", 0))
    except (TypeError, ValueError) as exc:
        raise ValueError("start_min must be an integer") from exc
    start_min = max(0, min(TOTAL_MINUTES - 15, start_min))
    try:
        duration_min = int(raw.get("duration_min", 60))
    except (TypeError, ValueError) as exc:
        raise ValueError("duration_min must be an integer") from exc
    duration_min = max(15, min(TOTAL_MINUTES - start_min, duration_min))
    color = str(raw.get("color") or "amber").strip().lower()
    if color not in COLORS:
        color = "amber"
    refs_in = raw.get("refs")
    refs = []
    if isinstance(refs_in, list):
        for item in refs_in[:10]:
            cleaned = _normalize_ref(item)
            if cleaned:
                refs.append(cleaned)
    out = {
        "id": bid,
        "title": title,
        "start_min": start_min,
        "duration_min": duration_min,
        "color": color,
        "done": bool(raw.get("done", False)),
    }
    memo_id = str(raw.get("memo_id") or "").strip()[:32]
    memo_line_sig = str(raw.get("memo_line_sig") or "").strip()[:64]
    note = str(raw.get("note") or "").strip()[:1000]
    if memo_id:
        out["memo_id"] = memo_id
    if memo_line_sig:
        out["memo_line_sig"] = memo_line_sig
    if refs:
        out["refs"] = refs
    if note:
        out["note"] = note
    return out


def _normalize_blocks(blocks) -> list[dict]:
    if not isinstance(blocks, list):
        raise ValueError("blocks must be a list")
    if len(blocks) > MAX_BLOCKS:
        raise ValueError(f"too many blocks (max {MAX_BLOCKS})")
    seen: set[str] = set()
    out: list[dict] = []
    for raw in blocks:
        b = _normalize_block(raw)
        if b["id"] in seen:
            b["id"] = uuid.uuid4().hex[:10]
        seen.add(b["id"])
        out.append(b)
    out.sort(key=lambda x: (x["start_min"], -x["duration_min"], x["id"]))
    return out


def _read_raw(p: Path) -> dict:
    try:
        data = json.loads(p.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def listing(user_id: uuid.UUID) -> list[dict]:
    d = _dir(user_id)
    out = []
    for p in d.glob("*.json") if d.exists() else []:
        data = _read_raw(p)
        if not data:
            continue
        blocks = data.get("blocks") if isinstance(data.get("blocks"), list) else []
        done_count = sum(1 for b in blocks if isinstance(b, dict) and b.get("done"))
        total_min = sum(int(b.get("duration_min") or 0) for b in blocks if isinstance(b, dict))
        date_str = str(data.get("date") or "")
        out.append({
            "id": p.stem,
            "title": str(data.get("title") or default_title(date_str) or p.stem)[:80],
            "date": date_str,
            "block_count": len(blocks),
            "done_count": done_count,
            "total_minutes": total_min,
            "updated": str(data.get("updated") or ""),
            "ts": p.stat().st_mtime,
        })
    return sorted(out, key=lambda x: (x["date"] or "", x["ts"]), reverse=True)


def read(user_id: uuid.UUID, tid: str) -> dict:
    d = _dir(user_id)
    p = d / f"{_check(tid)}.json"
    if not p.exists():
        raise FileNotFoundError(tid)
    data = _read_raw(p)
    date_str = str(data.get("date") or "")
    blocks = data.get("blocks") if isinstance(data.get("blocks"), list) else []
    return {
        "id": tid,
        "title": str(data.get("title") or default_title(date_str)),
        "date": date_str,
        "start_hour": START_HOUR,
        "end_hour": END_HOUR,
        "blocks": blocks,
        "rev": int(data.get("rev") or 0),
        "updated": str(data.get("updated") or ""),
        "path": str(p),
    }


def create(
    user_id: uuid.UUID,
    *,
    tid: str | None = None,
    title: str | None = None,
    date_str: str | None = None,
    ensure: bool = False,
) -> dict:
    clean_date = _clean_date(date_str)
    if tid:
        clean_id = _check(tid)
    elif clean_date and ensure:
        clean_id = _check(clean_date)
    else:
        clean_id = f"tt-{uuid.uuid4().hex[:8]}"
    p = _dir(user_id) / f"{clean_id}.json"
    if p.exists():
        if ensure:
            return read(user_id, clean_id)
        raise TimetableConflict("timetable already exists")
    final_title = str(title or "").strip()[:80] or default_title(clean_date)
    return write(
        user_id,
        clean_id,
        title=final_title,
        date_str=clean_date,
        blocks=[],
        rev=None,
        new=True,
    )


def write(
    user_id: uuid.UUID,
    tid: str,
    *,
    title: str | None = None,
    date_str: str | None = None,
    blocks: list[dict] | None = None,
    rev: int | None = None,
    new: bool = False,
) -> dict:
    d = _dir(user_id)
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{_check(tid)}.json"
    if not new and not p.exists():
        raise FileNotFoundError(tid)
    cur_data = _read_raw(p) if p.exists() else {}
    cur_rev = int(cur_data.get("rev") or 0)
    if rev is not None and int(rev) != cur_rev:
        raise TimetableConflict("the timetable changed in another window; reload it")

    next_date = _clean_date(date_str) if date_str is not None else str(cur_data.get("date") or "")
    next_title = (
        str(title).strip()[:80]
        if title is not None
        else str(cur_data.get("title") or default_title(next_date))
    ) or default_title(next_date)
    next_blocks = (
        _normalize_blocks(blocks)
        if blocks is not None
        else (cur_data.get("blocks") if isinstance(cur_data.get("blocks"), list) else [])
    )
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
    payload = {
        "id": tid,
        "title": next_title,
        "date": next_date,
        "start_hour": START_HOUR,
        "end_hour": END_HOUR,
        "blocks": next_blocks,
        "rev": cur_rev + 1,
        "created": str(cur_data.get("created") or now_iso),
        "updated": now_iso,
    }
    raw_text = json.dumps(payload, ensure_ascii=False, indent=2)
    if len(raw_text.encode()) > MAX_BYTES:
        raise ValueError("the timetable is over 500 KB")
    tmp = d / f"{tid}.json.tmp"
    tmp.write_text(raw_text)
    tmp.replace(p)
    return read(user_id, tid)


def delete(user_id: uuid.UUID, tid: str) -> None:
    """Moved to .trash/ rather than erased."""
    d = _dir(user_id)
    p = d / f"{_check(tid)}.json"
    if p.exists():
        t = d / ".trash"
        t.mkdir(parents=True, exist_ok=True)
        p.replace(t / f"{int(time.time())}-{p.name}")
