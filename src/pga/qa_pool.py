"""Worker identities for a category's conversation feed. Only presentation queries span workers."""
import re
import uuid

from sqlalchemy import and_, or_

from pga.db.models import AgentRun

_SUMMARY = re.compile(r'chat:summary-([0-9a-f]{20})-(all|qa|execute)')
_WORKER = re.compile(r'chat:mt-([0-9a-f]{20})-(all|qa|execute)-([0-9a-f]{32})')
FEED_TITLE = '对话总集'


def is_feed(key: str | None) -> bool:
    return bool(_SUMMARY.fullmatch(key or ''))


def worker_prefix(summary):
    match = _SUMMARY.fullmatch(summary or '')
    return f'chat:mt-{match[1]}-{match[2]}-' if match else None


def summary_of(worker):
    match = _WORKER.fullmatch(worker or '')
    return f'chat:summary-{match[1]}-{match[2]}' if match else None


def public_key(key):
    summary = _SUMMARY.fullmatch(summary_of(key) or key or '')
    return f'chat:summary-{summary[1]}-all' if summary else key


def feed_keys(key):
    """Storage keys of the unified feed, including both historical formats."""
    match = _SUMMARY.fullmatch(key or '')
    if not match:
        return ()
    return tuple(f'chat:summary-{match[1]}-{suffix}' for suffix in ('all', 'qa', 'execute'))


def feed_filter(key):
    conversation = AgentRun.data['conversation'].as_string()
    keys = feed_keys(key)
    if not keys:
        return thread_filter(key)
    return or_(conversation.in_(keys), *(conversation.startswith(worker_prefix(k)) for k in keys))


def turn_thread(conversation, run_id):
    """Each old feed-only task already has a stable worker identity, based on its run."""
    prefix = worker_prefix(conversation)
    return prefix + run_id.hex if prefix else conversation


def thread_filter(key):
    conversation = AgentRun.data['conversation'].as_string()
    match = _WORKER.fullmatch(key or '')
    if not match:
        return conversation == key
    original = uuid.UUID(hex=match[3])
    legacy = and_(conversation == summary_of(key), or_(
        AgentRun.id == original, AgentRun.data['regen_of'].as_string() == str(original)))
    return or_(conversation == key, legacy)
