"""Resolve conversation access before taking an independent branch snapshot."""
from copy import deepcopy

DEFAULT = {"access": "auto", "folder": "", "mcp": False, "imports": []}
OLD_LEVELS = {"write": "auto"}


def access_key(user, key: str) -> str:
    prefs = user.preferences or {}
    for parent, split in (prefs.get("chat_splits") or {}).items():
        if any(lane.get("key") == key for lane in split.get("lanes", [])):
            key = parent
            break
    # Imported chats are displayed/configured as c:<id>, but branched as imp:<id>.
    keys = (prefs.get("agent_access") or {}).get("keys") or {}
    if key.startswith("imp:") and key not in keys:
        key = "c:" + key[4:]
    return key[:120]


def effective_access(user, key: str) -> dict:
    from pga.project_context import is_manager
    from pga.qa_pool import summary_of

    prefs = (user.preferences or {}).get("agent_access") or {}
    key = access_key(user, key)
    keys = prefs.get("keys") or {}
    # A worker inherits its feed's defaults until it has its own settings.
    # Presentation groups workers together; their working folders remain independent.
    got = deepcopy({**DEFAULT, **(prefs.get("default") or {}),
                    **({"access": "full"} if is_manager(key) else {}),
                    **(keys.get(summary_of(key)) or {}), **(keys.get(key) or {})})
    got["access"] = OLD_LEVELS.get(got["access"], got["access"])
    return got
