"""Manage the account's conversation categories independently of filesystem projects."""
from sqlalchemy import select

from pga import projectsort, recycle
from pga.db.models import AgentConversation, AgentRun, LinkedAgent


def membership(session, user, st):
    prefs = user.preferences or {}
    groups = {**prefs.get("scoped_chats", {}), **st["of"]}
    for cid, folder in session.execute(select(AgentConversation.id, AgentConversation.project)
            .join(LinkedAgent).where(LinkedAgent.user_id == user.id)):
        key = f"c:{cid}"
        groups.setdefault(key, projectsort.project_of(st, key, folder or ""))
    return {k: st.get("merged", {}).get(v, v) for k, v in groups.items()}


def clean_empty(session, user):
    st = projectsort.state(user)
    if st.get("empty_cleanup"):
        return
    used = set(membership(session, user, st).values())
    managers = (user.preferences or {}).get("project_managers", {})
    if managers:
        conversation = AgentRun.data["conversation"].as_string()
        active = session.scalars(select(conversation).where(
            AgentRun.user_id == user.id, conversation.in_(managers)).distinct())
        used.update(managers[k] for k in active)
    used.update(st.get("archived_groups", {}))
    for field in ("list", "mine"):
        st[field] = [name for name in st[field] if name in used]
    st["empty_cleanup"] = True
    projectsort.save(user, st)


def apply(session, user, action, name, key):
    st = projectsort.state(user)
    if not isinstance(action, str) or any(v is not None and not isinstance(v, str) for v in (name, key)):
        raise ValueError("无效的管理操作")
    if action not in {"archive", "restore", "delete"} or bool(name) == bool(key):
        raise ValueError("请选择分区或对话")
    archived_groups = dict(st.get("archived_groups", {}))
    if name:
        if name not in st["list"] or name == projectsort.EVERYDAY:
            raise ValueError("请选择自定义分区")
        keys = {k for k, v in membership(session, user, st).items() if v == name}
        if action == "archive":
            if name in archived_groups:
                return
            keys -= set(recycle.archived(user))
            archived_groups[name] = sorted(keys)
        elif action == "restore":
            keys = set(archived_groups.pop(name, []))
        else:
            archived_groups.pop(name, None)
            keys.update(k for k, v in (user.preferences or {}).get("project_managers", {}).items() if v == name)
            for field in ("mine", "list"):
                st[field] = [v for v in st[field] if v != name]
            st["merged"] = {k: v for k, v in st.get("merged", {}).items() if name not in (k, v)}
            st["about"].pop(name, None)
    else:
        keys = {key}
    if action == "delete":
        if any(not k.startswith(("chat:", "c:", "run:")) for k in keys):
            raise ValueError("此分区含有独立树节点，请先移出树节点")
        if keys & recycle._busy(user):
            raise ValueError("请等对话结束后再删除")
        for run in session.scalars(select(AgentRun).where(AgentRun.user_id == user.id,
                AgentRun.workflow.in_(["ask", "reading"]))):
            conv = (run.data or {}).get("conversation") or f"run:{run.id}"
            if conv in keys or (run.workflow == "reading" and f"chat:{run.id}" in keys):
                session.delete(run)
        for row, agent in session.execute(select(AgentConversation, LinkedAgent).join(LinkedAgent)
                .where(LinkedAgent.user_id == user.id)):
            if f"c:{row.id}" in keys:
                cfg = dict(agent.config or {})
                agent.config = {**cfg, "deleted_external_ids": [*cfg.get("deleted_external_ids", []), row.external_id]}
                agent.summary_stale = True
                session.delete(row)
        for field in ("of", "manual", "drafts"):
            st[field] = {k: v for k, v in st.get(field, {}).items() if k not in keys}
        prefs = dict(user.preferences or {})
        prefs["deleted_chat_keys"] = sorted(set(prefs.get("deleted_chat_keys", [])) | keys)
        for field in ("scoped_chats", "project_managers", "chat_titles", "chat_dispatch"):
            prefs[field] = {k: v for k, v in prefs.get(field, {}).items() if k not in keys}
        if name:
            prefs["project_shared"] = {k: v for k, v in prefs.get("project_shared", {}).items() if k != name}
        user.preferences = prefs
    for k in keys:
        recycle.set_archived(user, k, action == "archive")
    st["archived_groups"] = archived_groups
    projectsort.save(user, st)
    if action == "delete" and key:
        session.flush()
        st.pop("empty_cleanup", None)
        projectsort.save(user, st)
        clean_empty(session, user)
