/* One history sidebar for the canvas and the standalone conversation view. */
const conversationSidebar = {
  rows: null, pending: null, updated: 0, failed: false,
  projects: new Map(), savedPages: null, stageOpen: false, narrow: matchMedia("(max-width: 760px)"),

  async refresh() {
    if (!S.uid) return;
    if (this.pending) { await this.pending.catch(() => {}); return; }
    if (!PG.ready && !this.savedPages) {
      api(pgUrl()).then(pages => { this.savedPages = pages; if (this.visible()) this.draw(); }).catch(() => {});
    }
    this.pending = api(`/v1/users/${S.uid}/conversation-history`);
    this.failed = false;
    try {
      const items = await this.pending;
      this.rows = new Map(items.map(item => [item.item, item]));
      this.updated = Date.now();
    } catch {
      this.failed = true;
    } finally {
      this.pending = null;
      if (this.visible()) this.draw();
    }
  },

  visible() {
    return !EMBED && (S.view === "stage" ? this.stageOpen : S.view === "chats" && !S.mini);
  },

  currentKey() {
    return S.view === "stage" ? ST.nodes.find(n => n.id === ST.focus)?.key : _hereKey();
  },

  select(key) {
    const list = $("#historyRows");
    if (!list) return;
    list.querySelectorAll('[aria-current="true"]').forEach(b => b.removeAttribute("aria-current"));
    if (key) list.querySelectorAll(`[data-history-key="${CSS.escape(key)}"]`).forEach(b => b.setAttribute("aria-current", "true"));
  },

  draw() {
    const list = $("#historyRows");
    if (!list || !this.visible()) return;
    const labels = stMarks();
    stLoadPositionMarks();
    const flags = new Map(Object.values(ST.positionMarks).filter(m => m.key && !m.resource).map(m => [pjCanonical(m.key), m]));
    const pinned = new Set();
    for (const page of (PG.ready ? PG.list : this.savedPages || [])) {
      if (PG.ready && PG.cur === page.id) continue;
      for (const chat of page.chats || []) if (chat.screen_pinned) pinned.add(pjCanonical(chat.key));
    }
    const itemsByKey = new Map(this.rows);
    for (const item of recentItems()) {
      const saved = itemsByKey.get(item.item);
      if (!saved || !saved.last || (item.last && item.last >= saved.last))
        itemsByKey.set(item.item, {...saved, ...item, project:item.project || saved?.project});
    }
    const addChat = (key, title) => {
      if (!itemsByKey.has(key)) itemsByKey.set(key, {item:key, title, kind:key.startsWith("c:") ? "import" : "chat", ref:{conversation:key.slice(2)}});
    };
    for (const n of ST.nodes) if (n.screenPin && stMarkChat(n) && n.key) {
      pinned.add(pjCanonical(n.key)); addChat(n.key, stNodeTitle(n));
    }
    for (const [key, mark] of flags) addChat(key, mark.title);
    for (const key of S.tl?.hidden || []) itemsByKey.delete(key);
    for (const chat of S.allChats || []) if (chat.archived) itemsByKey.delete(chat.key);
    for (const k of [...(PJ.catalog?.deleted_keys || []), ...(PJ.catalog?.archived_keys || [])]) {
      itemsByKey.delete(k);
      if (k.startsWith("c:")) itemsByKey.delete("imp:" + k.slice(2));
    }
    const items = [...itemsByKey.values()].sort((a, b) => String(b.last || "").localeCompare(String(a.last || "")));
    const query = $("#historySearch").value.trim().toLowerCase();
    const projectOf = x => PJ.catalog?.of?.[pjCanonical(x.item)] || pjName(x);
    const titleOf = x => x.title || L("新对话", "New chat");
    const row = (x, flag = "") => {
      const title = esc(titleOf(x));
      return `<button type="button" class="history-row" data-history-key="${esc(x.item)}" title="${title}"${flag ? ` data-history-flag="${esc(flag)}"` : ""}>${flag ? `<span class="history-flag">⚑ ${esc(flag)}</span>` : ""}${title}</button>${/^(chat:|run:|c:|imp:)/.test(x.item) ? `<button class="txt" data-history-actions="${esc(pjCanonical(x.item))}" data-chat-title="${title}" aria-label="${L("管理对话","Manage conversation")}">⋯</button>` : ""}`;
    };
    const section = (name, body) => `<section class="history-group"><h3>${name}</h3>${body || `<small>${L("暂无", "None yet")}</small>`}</section>`;
    let html;
    if (query) {
      const matches = items.filter(x => [titleOf(x), projectOf(x), labels[x.item]?.mark].some(s => s?.toLowerCase().includes(query)));
      html = matches.map(x => row(x)).join("") || `<div class="rgrp">${L("没有匹配的会话", "No matching chats")}</div>`;
    } else {
      const projects = new Map(), fixed = [], marked = [], recent = [];
      const named = name => !!name;
      for (const x of items) {
        const key = pjCanonical(x.item), name = projectOf(x), label = labels[key] || labels[x.item];
        if (named(name)) {
          if (!projects.has(name)) projects.set(name, []);
          projects.get(name).push(x);
        }
        const pin = pinned.has(key) || label?.pin, flag = flags.get(key);
        if (pin) fixed.push(row(x));
        if (flag || label?.mark) marked.push(row(x, flag?.digit || ""));
        if (name === PJN && !pin && !flag && !label?.mark) recent.push(row(x));
      }
      for (const name of PJ.catalog?.names || []) if (named(name) && !projects.has(name)) projects.set(name, []);
      let folders = "";
      for (const [name, chats] of projects) {
        const count = this.projects.get(name) || 0, attr = esc(name);
        folders += `<div class="history-project-row"><button type="button" class="history-project" data-history-project="${attr}" aria-expanded="${!!count}"><svg width="17" height="17" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="M2 5a1 1 0 0 1 1-1h5l2 2h7a1 1 0 0 1 1 1v1H6l-3 8-1-11Zm1 11h13l3-8"/></svg><span>${attr}</span><i aria-hidden="true">${count ? "⌄" : "›"}</i></button><button type="button" class="txt" data-pjmgr="${attr}" title="${esc(L('打开分类管理员', 'Open category manager'))}" aria-label="${attr} · ${L('管理员', 'Manager')}">◎</button></div>`;
        if (count) folders += `<div class="history-project-chats">${chats.slice(0, count).map(x => row(x)).join("") || `<small>${L("暂无会话", "No chats yet")}</small>`}${chats.length > count ? `<button type="button" class="history-more" data-history-more="${attr}">${L("显示更多", "Show more")}</button>` : ""}</div>`;
      }
      html = section(L("项目", "Projects"), folders) + section(L("固定对话", "Pinned"), fixed.join("")) +
        section(L("Flag 对话", "Flagged"), marked.join("")) + section(L("最近会话", "Recent chats"), recent.join(""));
    }
    if (this.failed) html += `<button type="button" class="txt" data-history-retry>${L("重新加载完整历史", "Retry loading full history")}</button>`;
    if (html !== list.historyHTML) {
      const focused = list.contains(document.activeElement) ? document.activeElement.dataset.historyKey : null;
      const top = list.scrollTop;
      list.innerHTML = list.historyHTML = html;
      list.scrollTop = top;
      if (focused) list.querySelector(`[data-history-key="${CSS.escape(focused)}"]`)?.focus({preventScroll:true});
    }
    this.select(this.currentKey());
  },

  render(host) {
    if (!this.visible()) return;
    if (!host.querySelector("#historyRows")) {
      host.innerHTML = `<div class="history-head"><h2>${L("所有会话", "All chats")}</h2>
        <button type="button" class="ghost sm" data-pjpicker>${L("管理分区","Manage categories")}</button><button type="button" id="newChat" class="ghost sm">${L("新对话", "New chat")}</button>
        <button type="button" data-history-close aria-label="${L("收起侧边栏", "Close sidebar")}" title="${L("收起侧边栏", "Close sidebar")}">‹</button></div>
        <input type="search" id="historySearch" aria-label="${L("搜索会话", "Search chats")}" placeholder="${L("搜索会话", "Search chats")}">
        <nav id="historyRows" aria-label="${L("会话历史", "Chat history")}"></nav>`;
      $("#historySearch").oninput = () => {
        $("#historyRows").scrollTop = 0; this.draw();
      };
    }
    if (!this.failed && Date.now() - this.updated > 60000) void this.refresh();
    this.draw();
  },

  toggle(open = !this.stageOpen) {
    this.stageOpen = open;
    $(".app").classList.toggle("history-open", open);
    for (const b of document.querySelectorAll('#stlbar, [data-stw="global"]')) b.setAttribute("aria-expanded", String(open));
    if (open) { this.failed = false; this.render($("#clist")); $("#historySearch").focus({preventScroll:true}); }
    else $("#stlbar")?.focus({preventScroll:true});
  },

  standalone() {
    const node = ST.nodes.find(n => n.id === ST.focus), key = node && stConversationWindow(node) && node.key;
    if (!key) { show("chats"); return; }
    const item = this.rows?.get(key) || pjRecentByKey(key);
    if (item) openItem(key, item);
    else openFound(key, key.startsWith("c:") ? key.slice(2) : null);
  }
};
function conversationHistoryItem(key) { return conversationSidebar.rows?.get(key); }
async function loadConversationHistoryItem(key) {
  if (!conversationSidebar.rows) await conversationSidebar.refresh();
  return conversationHistoryItem(key);
}
document.addEventListener("click", e => {
  const b = e.target.closest?.("#clist button");
  if (!b || !conversationSidebar.visible()) return;
  if (b.dataset.historyProject || b.dataset.historyMore) {
    const name = b.dataset.historyProject || b.dataset.historyMore;
    const count = conversationSidebar.projects.get(name) || 0;
    conversationSidebar.projects.set(name, b.dataset.historyMore ? count + 5 : count ? 0 : 5);
    conversationSidebar.draw();
    const selector = b.dataset.historyMore ? "data-history-more" : "data-history-project";
    const next = $("#historyRows").querySelector(`[${selector}="${CSS.escape(name)}"]`) ||
      $("#historyRows").querySelector(`[data-history-project="${CSS.escape(name)}"]`);
    next?.focus({preventScroll:true});
  } else if (b.hasAttribute("data-history-retry")) {
    void conversationSidebar.refresh();
  } else if (b.hasAttribute("data-history-close")) {
    if (S.view === "stage") conversationSidebar.toggle(false);
    else { setMini(true); $("#unfold")?.focus(); }
  } else if (b.dataset.historyKey) {
    const key = b.dataset.historyKey;
    if (S.view === "stage") {
      const flag = b.dataset.historyFlag && ST.positionMarks[b.dataset.historyFlag];
      if (flag) void stReturnToMark(flag, undefined, true);
      else stOpen(key);
      if (conversationSidebar.narrow.matches) conversationSidebar.toggle(false);
    } else {
      const item = conversationSidebar.rows?.get(key) || pjRecentByKey(key);
      if (item) openItem(key, item);
      else openFound(key, key.startsWith("c:") ? key.slice(2) : null);
      if (conversationSidebar.narrow.matches) setMini(true);
    }
    conversationSidebar.select(key);
  }
});
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && S.view === "stage" && conversationSidebar.stageOpen && !e.defaultPrevented && !document.querySelector(".modal")) {
    e.preventDefault(); e.stopImmediatePropagation(); conversationSidebar.toggle(false);
  }
}, true);
