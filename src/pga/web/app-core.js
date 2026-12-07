/* PGA app · state, the API, text helpers. Plain scripts sharing one global scope, loaded in order by app.html. */
const $ = (s, el = document) => el.querySelector(s);
const esc = PGATree.esc;
const store = { get(k) { try { return localStorage.getItem(k); } catch { return null; } }, set(k, v) { try { localStorage.setItem(k, v); } catch {} } };
const Q = new URLSearchParams(location.search), AS_UID = Q.get("as");
const EMBED = !!Q.get("embed");   // a conversation in a window on the stage: its side rail is never shown (html.embed .rail: display none)
const LANG = Q.get("lang") || store.get("pga_lang") || "zh", EN = LANG === "en";
PGATree.setLang(LANG); document.documentElement.lang = EN ? "en" : "zh-CN";
const L = (zh, en) => (EN ? en : zh);
const S = { uid: AS_UID || store.get("pga_uid"), settingsSection: location.hash === "#model-settings" ? "models" : Q.get("section") || "general", view: location.hash === "#model-settings" ? "settings" : (Q.get("view") === "canvas" ? "stage" : Q.get("view")) || (Q.get("tree") ? "tree" : "stage"), aim: Q.get("tree"), node: Q.get("node"),
  mode: store.get("pga_tree_mode") || "thought", dir: store.get("pga_tree_dir") || "down", beh: {}, contRefs: [], bud: null, tree: null, detail: {}, tab: store.get("pga_drawer_tab") || "overview",
  drawer: false, search: "", seen: new Set(), agents: [], sending: false, op: null, showHidden: false, forest: null, draft: "", proc: null, live: [],
  chats: null, chat: Q.get("c"), chatTurns: {}, chatDraft: "", chatRefs: [], chatAgent: "auto", planting: false };
if (EMBED && window.frameElement?._pgaInView === false) S.stageDormant = true;
/* A choice belongs to this open composer. History and other windows do not set its defaults. */
function chatChoiceKey() { return S.lineView ? S.lineTarget || '' : S.imp?.key || S.chat || ''; }
function chatChoiceRead(key) {
  if (S.chatChoiceActive !== key || S.chatChoiceUser !== S.uid) return null;
  return {agent:S.chatAgent, model:S.chatModel?.[key] || '', effort:S.chatEffort?.[key] || ''};
}
function chatReportedChoice(key) {
  const live = S.live?.key === key && S.live.run;
  if (live?.agent && (live.env?.model || live.model))
    return {agent:live.agent, model:live.env?.model || live.model, effort:live.env?.effort || live.effort, id:live.id};
  const turn = S.chatTurns?.[key]?.findLast(t => t.role === 'agent' && !t.error && !t.multi && t.agent && (t.model || t.how?.model));
  if (turn) return {agent:turn.agent, model:turn.model || turn.how.model, effort:turn.composer_effort ?? (turn.requested_effort || turn.how?.effort || turn.effort), id:turn.version || turn.run};
  return S.chatAssignments?.[key];
}
function chatShownChoice(key) {
  const source = chatReportedChoice(key);
  const requested = S.chatAgent || 'auto';
  const manual = S.chatChoiceBaseline?.key === key && S.chatChoiceBaseline.turn === (source?.id || '');
  const effective = manual ? null : source;
  const agent = effective?.agent || requested;
  const opts = S.agentOpts?.[agent];
  const explicit = S.chatModel?.[key];
  const reported = opts?.models?.find(m => m.id === effective?.model || m.aliases?.includes(effective?.model) ||
    (m.api_model && m.api_model === effective?.model))?.id || effective?.model;
  const model = reported || explicit || opts?.default_model || '';
  return {agent, model, effort:S.chatEffort?.[key] ?? effective?.effort ?? ''};
}
function chatChoiceSave(key = chatChoiceKey(), manual = true) {
  S.chatChoiceBaseline = manual ? {key, turn:chatReportedChoice(key)?.id || ''} : null;
  S.chatChoiceUser = S.uid;
  S.chatChoiceActive = key;
}
function chatChoiceRestore(key = chatChoiceKey()) {
  if (S.chatChoiceActive === key && S.chatChoiceUser === S.uid) return;
  S.chatAgent = 'auto';
  S.chatModel = {};
  S.chatEffort = {};
  S.chatFastPrev = {};
  chatChoiceSave(key, false);
}
window.S = S;   // the stage reads each page's state (sending, chat) from outside its frame; a top-level const is not on window
const YOU = () => S.aim === "you";
const lq = (q) => (EN ? (q.includes("?") ? "&" : "?") + "lang=en" : "");
const treeApi = () => { const p = YOU() ? `/v1/users/${S.uid}/tree` : `/v1/aims/${S.aim}/tree`; return p + lq(p); };
const when = (iso) => iso ? new Date(iso).toLocaleString(EN ? "en-GB" : "zh-CN", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
const ago = (iso) => { if (!iso) return ""; const s = (Date.now() - new Date(iso)) / 1000;
  return s < 60 ? L("刚刚", "just now") : s < 3600 ? L(`${Math.floor(s / 60)} 分钟前`, `${Math.floor(s / 60)}m ago`) : s < 86400 ? L(`${Math.floor(s / 3600)} 小时前`, `${Math.floor(s / 3600)}h ago`) : L(`${Math.floor(s / 86400)} 天前`, `${Math.floor(s / 86400)}d ago`); };
/* 提醒: a card at the top right of the whole window (a page in a frame hands it up), one under another, newest on top —
   an icon, what it is about, the line itself. Click it for what it points at (onClick), × to dismiss; a pointer over it
   holds it. done / warn stay longer than a plain note. key: a later card with the same key takes this one's place, unless
   this one carries more (prio). toast(text) is the plain note. */
const NT_ICON = { info: "i", done: "✓", warn: "!", run: "…" };
function noticeHost() {
  let box = document.getElementById("ntbox");
  if (!box) { box = document.createElement("div"); box.id = "ntbox"; box.setAttribute("aria-live", "polite"); document.body.appendChild(box); }
  return box;
}
function notice(o) {
  try { const top = window.top; if (top !== window && top.location.origin === location.origin && top.notice) return top.notice(o); } catch {}
  const saved = o.kind === 'done' && o.key ? window.pgaNotifications?.record(o) : null;
  if (o.key && o.onClick && window.petShow) {
    if (o.kind === 'done') window.petShow({...o, cornerCard:true});
    else if (o.kind === 'warn' && !window.PGA_NATIVE?.petNotifications) return window.petShow(o);
  }
  const box = noticeHost();
  const kind = o.kind || (/失败|出错|错误|没能|不能|无法|error|fail|cannot|could not/i.test(`${o.title || ""} ${o.text || ""}`) ? "warn" : "info");
  const old = o.key && [...box.children].find((c) => c.dataset.key === o.key);
  if (old && (old._prio || 0) > (o.prio || 0) && Date.now() - old._at < 15000) return old;
  old?.remove();
  const c = document.createElement("div"); c.className = `ntc nt-${kind}${o.onClick ? " act" : ""}`; c.dataset.key = o.key || ""; c._prio = o.prio || 0; c._at = Date.now();
  c.innerHTML = `<i class="nti">${NT_ICON[kind] || "i"}</i><div class="ntb">${o.title ? `<b>${esc(o.title)}</b>` : ""}<span>${esc(o.text || "")}</span></div><button class="ntx" title="${L("关掉", "Dismiss")}">×</button>`;
  const shut = () => { c.classList.add("out"); setTimeout(() => c.remove(), 260); };
  if (o.onChoice) {
    c.dataset.choice = "pending";
    const button = c.querySelector(".ntx");
    button.className = "nt-choice";
    button.removeAttribute("title");
    button.textContent = o.cancelLabel;
    c.querySelector(".ntb").appendChild(button);
    const finish = granted => {
      if (c.dataset.choice !== "pending") return;
      c.dataset.choice = "resolved";
      clearTimeout(c._t);
      shut();
      o.onChoice(granted);
    };
    button.addEventListener("click", () => finish(false));
    box.prepend(c);
    c._t = setTimeout(() => finish(true), o.ms);
    return c;
  }
  const arm = () => { clearTimeout(c._t); c._t = setTimeout(shut, o.ms || (kind === "info" ? 4200 : 9000)); };
  c.addEventListener("click", async e => {
    if (e.target.closest(".ntx")) return shut();
    if (!o.onClick) return;
    shut();
    try { if (await o.onClick() !== false && saved) await window.pgaNotifications?.read(await saved); } catch {}
  });
  c.addEventListener("pointerenter", () => clearTimeout(c._t)); c.addEventListener("pointerleave", arm);
  box.prepend(c);
  const ordinary = [...box.children].filter(card => !card.dataset.choice && !card.dataset.approvalId);
  for (const extra of ordinary.slice(4)) extra.remove();
  arm();
  return c;
}
function toast(m, o = {}) { return notice({ text: String(m ?? ""), ...o }); }
/* The big lists every page refreshes (the forest, the chats, the time tree, the categories, the agents) are fetched once for
   the whole window: the stage and every conversation in a frame on it ask the top window, which fetches at most once per
   SHARED_MS and hands the same answer to all of them (when the server's answer did not change, the very same object, so a
   page can tell nothing changed). Anything that writes clears it, before and after, so what you just did shows at once. */
const SHARED_GET = /^\/v1\/(users\/[^/]+\/(forest|chats\?archived=true|timeline\?|conversation-projects$|console$)|agents$)/, SHARED_MS = 12000;
const pgaTop = (() => { try { const t = window.top; if (t !== window && t.location.origin === location.origin && t.__pgaShared) return t; } catch {} return window; })();
if (pgaTop === window) window.__pgaShared = (() => {
  const m = new Map();
  return {
    clear() { m.clear(); },
    get(path) {
      const e = m.get(path); if (e && (e.busy || Date.now() - e.at < SHARED_MS)) return e.p;
      const n = { at: Date.now(), busy: true, text: e?.text, data: e?.data };
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 15000);
      n.p = fetch(path, {signal:controller.signal}).then(async (res) => {
        const text = await res.text();
        if (res.ok && n.text === text) return n.data;
        let data = null; try { data = text ? JSON.parse(text) : null; } catch { data = text; }
        if (!res.ok) throw new Error((data && (data.detail?.toString?.() || data.error)) || res.statusText);
        n.text = text; n.data = data; return data;
      }).catch((err) => { if (m.get(path) === n) m.delete(path); throw err; }).finally(() => { clearTimeout(timeout); n.busy = false; n.at = Date.now(); });
      m.set(path, n); return n.p;
    },
  };
})();
async function api(path, opts = {}) {
  const method = opts.method || (opts.body ? "POST" : "GET");
  if (method === "GET" && SHARED_GET.test(path)) return pgaTop.__pgaShared.get(path);
  // File readers POST the local path even for read-only checks.
  const invalidates = method !== "GET" && !(method === "POST" && /^\/v1\/users\/[^/]+\/files\/(stat|view)$/.test(path));
  if (invalidates) pgaTop.__pgaShared?.clear();
  try {
    const res = await fetch(path, { method, headers: opts.body ? { "Content-Type": "application/json" } : {}, body: opts.body ? JSON.stringify(opts.body) : undefined, signal: opts.signal });
    const text = await res.text(); let data = null; try { data = text ? JSON.parse(text) : null; } catch { data = text; }
    if (res.status === 409 && data?.detail?.code === 'manager_workspace_required' && opts.body && !('workspace_folder' in opts.body)) {
      const uid = S.uid;
      const folder = await requestManagerFolder(data.detail, uid);
      if (uid !== S.uid) throw new Error(L('账户已切换', 'Account changed'));
      return api(path, {...opts, body: {...opts.body, workspace_folder: folder}});
    }
    if (!res.ok) throw new Error((data && (data.detail?.toString?.() || data.error)) || res.statusText);
    return data;
  } finally { if (invalidates) pgaTop.__pgaShared?.clear(); }
}
function localFileLink(href) {
  if (!href || href.startsWith("//") || href.startsWith("#")) return false;
  if (/^(file:|sandbox:|\/Users\/|\/tmp\/|\/private\/|\/mnt\/|~\/)/i.test(href)) return true;
  return !/^[a-z][a-z\d+.-]*:/i.test(href) && /\.(pdf|docx?|rtf|odt|ods|odp|xlsx?|xlsm|pptx?|csv|tsv|txt|md|tex|png|jpe?g|gif|webp|svg|mp4|m4v|mov|webm|ogv|mkv|avi|zip|py|js|ts|jsx|tsx|html|css|json|ya?ml|toml|xml|sql|swift|go|rs|cpp|java|sh|mjs|svelte|log|cjs|scss|less|vue|kt|rb|php|lua|scala|dart|cs|hpp|cc|c|h|zsh|bash|ini|cfg|conf|jsonl|ipynb|graphql|proto|bib|diff|patch)(?:[:#?]|$)/i.test(href);
}
let FILE_LINKS_ON = false;
function outputImage(href, title, alt = "", caption = "") {
  const local = localFileLink(href);
  if (!local && !/^(https?:\/\/|\/|data:image\/(?:png|jpeg|gif|webp);base64,)/i.test(href || "")) return esc(alt);
  const img = `<img class="pga-output-image" ${local ? `data-local-image="${esc(href)}"` : `src="${esc(href)}"`} alt="${esc(alt)}" loading="lazy" decoding="async">`;
  return `<a class="pga-image-link" href="${local ? "#" : esc(href)}" ${local ? `data-local-file="${esc(href)}"` : `data-zoom="${esc(href)}"`}>${img}<span class="pga-image-caption">${caption || esc(alt || L("查看图片", "View image"))}</span></a>`;
}
function fileLinkExtensions() {
  if (FILE_LINKS_ON) return;
  FILE_LINKS_ON = true;
  marked.use({ renderer: { link(href, title, text) {
    if (/\.(png|jpe?g|gif|webp|svg)(?:[?#].*)?$/i.test(href || "") && !/<img\b/i.test(text || "")) return outputImage(href, title, "", text);
    if (!localFileLink(href)) return false;
    return `<a href="#" data-local-file="${esc(href)}" title="${esc(title || href)}">${text}</a>`;
  }, image(href, title, text) {
    // Keep the renderer valid inside a Markdown image link (no nested anchors).
    if (localFileLink(href)) return `<img class="pga-output-image" data-local-image="${esc(href)}" alt="${esc(text || "")}" loading="lazy" decoding="async">`;
    if (!/^(https?:\/\/|\/|data:image\/(?:png|jpeg|gif|webp);base64,)/i.test(href || "")) return esc(text || "");
    return `<img class="pga-output-image" src="${esc(href)}" alt="${esc(text || "")}" loading="lazy" decoding="async">`;
  } } });
}
const md = (t) => (window.marked && window.DOMPurify ? (fileLinkExtensions(), typeof mathExtensions === "function" && mathExtensions(), DOMPurify.sanitize(marked.parse(String(t || "").replace(/\*\*([^*\n]+?)\*\*/g, "<strong>$1</strong>"), { breaks: true, gfm: true }))) : esc(t).replace(/\r\n?|\n/g, "<br>"));
const asq = AS_UID ? `?as=${encodeURIComponent(AS_UID)}` : "";
const qs = () => {
  const q = new URLSearchParams();
  if (S.view === "tree" && S.aim) { q.set("tree", S.aim); if (S.node) q.set("node", S.node); }
  if (S.view === "chats") { q.set("view", "chats"); if (S.chat) q.set("c", S.chat); }
  const manager = S.view === "chats" && window.pmProjectFor?.(S.chat);
  if (manager) q.set("manager", manager);
  if (Q.get('embed')) q.set('embed', Q.get('embed'));
  if (manager) for (const mode of ['pmfull', 'pmpanel', 'pmfrom']) if (Q.get(mode)) q.set(mode, Q.get(mode));
  if (["notes", "looks", "graph", "home", "settings"].includes(S.view)) q.set("view", S.view);
  if (S.view === "settings" && S.settingsSection && S.settingsSection !== "general") q.set("section", S.settingsSection);
  if (AS_UID) q.set("as", AS_UID); if (Q.get("lang")) q.set("lang", Q.get("lang"));
  const s = q.toString(); return s ? "?" + s : location.pathname;
};
document.querySelectorAll("[data-l]").forEach((el) => { const [zh, en] = el.dataset.l.split("|"); el.textContent = L(zh, en); });
PGAShell.mount($("#shell")); $("#toAgents").href = "/agents" + asq; $("#home").href = "/" + asq;

