/* PGA app · 页面. A page is a saved state of the whole stage: which conversations stand on it and where (order, widths,
   small pages, wires, workspaces), how far each had got (its turns, where you were reading, what you had typed and not
   sent) and when — kept on the server (pga.pages), so it is the same in the desktop app and a browser tab.
   You work on one page at a time. The one you are on is the live stage (pga_st4, as before) and is saved back to its
   page as you go; switching puts it away and lays out another. A conversation may stand on several pages. */

const PG = { list: [], cur: null, ready: false, sig: "", pending: new Map(), restoreTimers: new Map(), markReadings: new WeakMap() };
window.PG = PG;
const pgUrl = (id) => `/v1/users/${S.uid}/pages` + (id ? "/" + encodeURIComponent(id) : "");
const pgCur = () => PG.list.find((p) => p.id === PG.cur) || null;
const pgName = (p) => p?.name || L("页面", "Page");

/* ------------------------------------------------ how far a conversation had got, read off its window */
function pgProg(n, recent) {
  const old = n.prog || null;
  if (PG.pending.has(n.id) || n._pgRestoring) return PG.pending.get(n.id) || old;
  try {
    const d = n.el?.querySelector("iframe")?.contentDocument, box = d?.querySelector("#cdlg");
    if (n.managerProject && d?.querySelector("#chatText")) return { ...old, draft: d.querySelector("#chatText").value.slice(0, 4000), msgs: 0, msg: 0, end: false, title: n.title };
    const ms = [...(d?.querySelectorAll("#cdlgIn .cmsg") || [])]; if (!box || !ms.length || !box.clientHeight) return old;   // not opened yet, or folded away: as it was
    const top = box.getBoundingClientRect().top;
    // Message bottoms are ordered: locate the reading position without measuring
    // every earlier message in a long conversation.
    let lo = 0, hi = ms.length;
    while (lo < hi) { const mid = (lo + hi) >>> 1;
      if (ms[mid].getBoundingClientRect().bottom > top + 1) hi = mid; else lo = mid + 1; }
    const i = lo < ms.length ? lo : 0;
    const it = recent ? recent.get(n.key) : recentItems().find((y) => y.item === n.key);
    return { turns: ms.filter((m) => m.classList.contains("me")).length, msgs: ms.length,
      msg: i, off: Math.round(top - ms[i].getBoundingClientRect().top),                  // the message at the top of the window, and how far into it
      end: box.scrollHeight - box.scrollTop - box.clientHeight < 40,                     // at the latest words
      draft: (d.querySelector("#chatText")?.value || "").slice(0, 4000), last: it?.last || old?.last || null, title: it?.title || stTitle(n.key) };
  } catch { return old; }
}
// A Flag is a fixed reading location, independent of the page's latest checkpoint.
function pgMarkReading(n) {
  const doc = n.el?.querySelector('iframe')?.contentDocument;
  const box = doc?.querySelector('#cdlg'), history = doc?.querySelector('#cdlgIn');
  if (!box?.clientHeight || !history?.firstElementChild) return null;
  const top = box.getBoundingClientRect().top;
  const anchors = history.querySelectorAll('.tanchor[id]');
  let lo = 0, hi = anchors.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (anchors[mid].getBoundingClientRect().top <= top) lo = mid + 1;
    else hi = mid;
  }
  const anchor = anchors[lo - 1];
  return {scrollTop:box.scrollTop, anchor:anchor?.id, offset:anchor ? top - anchor.getBoundingClientRect().top : 0};
}
function pgReturnToReading(n, reading) {
  PG.markReadings.set(n, reading);
  const frame = n.el?.querySelector('iframe');
  if (frame?.contentDocument?.querySelector('#cdlg') && frame.contentDocument !== frame._pgaLoading?.previous)
    window.pgRestore(n, frame);
}
function pgSnap() {                                 // the stage as it stands, every conversation with how far it had got
  const recent = new Map(recentItems().map(x => [x.item, x]));
  for (const n of stWins()) if (!n.pad && n.key) { const p = pgProg(n, recent); if (p) n.prog = p; }
  const a = $("#starena");
  return { v: 5, nodes: ST.nodes.map(({ max, sent, run, runAt, done, el, _pgRestoring, _stageSuspended, ...n }) => JSON.parse(JSON.stringify(n))),
    ws: JSON.parse(JSON.stringify(ST.ws || {})), view: { groupFold: ST.groupFold || {}, groupSolo: ST.groupSolo || null,
      foldCatIds: structuredClone(ST.foldCatIds || {}), foldAllIds: [...(ST.foldAllIds || [])],
      timeManualOrder: !!ST.timeManualOrder,
      sl: Math.round(a?.scrollLeft || 0), focus: ST.focus } };
}

/* A synchronous, tab-local checkpoint survives refresh even if the final PUT is cancelled. */
const pgLocalKey = () => `pga:scroll:${S.uid}:${PG.cur}`;
function pgLocalSave(snap = pgSnap(), serialized) {
  if (!PG.cur) return;
  try { sessionStorage.setItem(pgLocalKey(), serialized ?? JSON.stringify(snap)); } catch {}
}
function pgScheduleCheckpoint() {
  clearTimeout(PG.scrollTimer);
  if (PG.scrollIdle != null) { window.cancelIdleCallback?.(PG.scrollIdle); PG.scrollIdle = null; }
  const generation = PG.scrollGeneration = (PG.scrollGeneration || 0) + 1;
  PG.scrollTimer = setTimeout(() => {
    PG.scrollTimer = null;
    const save = () => { if (generation !== PG.scrollGeneration) return; PG.scrollIdle = null;
      if (S.stageMotion || globalThis.liveInputDelay?.()) { pgScheduleCheckpoint(); return; }
      if (PG.ready) pgLocalSave(); };
    if (window.requestIdleCallback) PG.scrollIdle = window.requestIdleCallback(save, {timeout:1500});
    else save();
  }, 600);
}
function pgWatchScroll(d) {
  if (!d || d.__pgScrollWatch) return;
  d.__pgScrollWatch = true;
  d.addEventListener("scroll", () => { if (PG.ready) pgScheduleCheckpoint(); }, {capture:true, passive:true});
  // Do not let a checkpoint queued by scrolling interrupt the next keystroke.
  d.addEventListener("input", () => { if (PG.ready && (PG.scrollTimer || PG.scrollIdle != null)) pgScheduleCheckpoint(); }, true);
}
pgWatchScroll(document);
addEventListener("beforeunload", () => { if (PG.ready) pgLocalSave(); });

/* ------------------------------------------------ the server */
async function pgPut(id, body) {
  const r = await api(pgUrl(id), { method: "PUT", body }), i = PG.list.findIndex((p) => p.id === id);
  if (i >= 0) PG.list[i] = r; else PG.list.unshift(r);
  PG.list.sort((a, b) => (b.updated_at || "").localeCompare(a.updated_at || "")); return r;
}
async function pgSaveCur(force) {                   // the page you are on, saved back — only when it changed
  if (!PG.ready || !PG.cur) return;
  clearTimeout(PG.t); PG.t = null;
  // A snapshot measures reading positions inside every mounted conversation.
  // Defer automatic saves while panning; explicit saves/page exit still flush.
  if (!force && (S.stageMotion || globalThis.liveInputDelay?.())) { PG.t = setTimeout(() => pgSaveCur(), 700); return; }
  const snap = pgSnap(), sig = JSON.stringify(snap);
  pgLocalSave(snap, sig);
  if (!force && sig === PG.sig) return; PG.sig = sig;
  try { await pgPut(PG.cur, { snap }); pgBtn(); } catch (e) { PG.sig = ""; console.warn("page save", e); }
}
const _stSavePG = stSave;                           // every change to the stage: its page follows a moment later
stSave = function (...a) { const r = _stSavePG(...a); if (PG.ready && !PG.t) PG.t = setTimeout(() => pgSaveCur(), 2500); return r; };
setInterval(() => { if (PG.ready && S.view === "stage" && !document.hidden) pgSaveCur(); }, 20000);   // where you are reading changes without a stage change
addEventListener("pagehide", () => {                // leaving: the last state goes with a request that outlives the tab
  if (!PG.ready || !PG.cur) return;
  pgLocalSave();
  try { fetch(pgUrl(PG.cur), { method: "PUT", keepalive: true, headers: { "Content-Type": "application/json" }, body: JSON.stringify({ snap: pgSnap() }) }); } catch {}
});

/* ------------------------------------------------ laying a page out on the stage */
function pgApply(snap) {
  const was = new Map(stWins().map((n) => [n.id, n.file ? JSON.stringify([n.file.uid, n.file.path, !!n.file.web]) : n.key || (n.pad ? "pad" : "")]));
  ST.drag = ST.rz = ST.pan = ST.wire = null; ST.shift = null; document.querySelector(".stmenu")?.remove();
  ST.spaceRight = 0;                               // blank pulled past either end is not part of a page
  ST.nodes = snap?.nodes || []; ST.ws = snap?.ws || {}; PG.pending.clear();
  const normalized = typeof stNormalizeStageNodes === "function" ? stNormalizeStageNodes(ST.nodes, snap?.view?.focus) : { changed: false, remap: new Map() };
  for (const n of stWins()) { delete n.done; delete n.run;
    const key = n.file ? JSON.stringify([n.file.uid, n.file.path, !!n.file.web]) : n.key || (n.pad ? "pad" : ""), el = document.querySelector(`.stnode[data-nid="${n.id}"]`);
    if (was.has(n.id) && was.get(n.id) !== key) el?.remove();               // the same place, another conversation: a fresh window
    if (!n.pad && !n.file && n.prog) PG.pending.set(n.id, n.prog); }
  if (!ST.nodes.some((n) => n.pad)) stPadOut();                              // the notepad is not on this page: it waits, kept
  const v = snap?.view || {}; ST.groupFold = v.groupFold || {}; ST.groupSolo = ST.groupSolo || v.groupSolo || null;
  if (ST.groupSolo === "pj:日常对话") ST.groupSolo = "pj:默认";
  ST.foldCatIds = {...v.foldCatIds}; ST.foldAllIds = [...(v.foldAllIds || [])];
  ST.timeManualOrder = !!v.timeManualOrder;
  const wantedFocus = normalized.remap.get(v.focus) || v.focus;
  ST.focus = stWins().some((w) => w.id === wantedFocus) ? wantedFocus : stWins().find((w) => !w.pad)?.id || stWins()[0]?.id || null;
  _stSavePG(); if (normalized.changed && PG.ready && !PG.t) PG.t = setTimeout(() => pgSaveCur(), 500); stRender(); stContexts(); stListItems?.(); stMap?.();
  pgKick();
  requestAnimationFrame(() => {
    const a = $("#starena"); if (!a) return;
    let sl = Math.max(0, (v.sl || 0) - (v.spaceLeft || 0));
    if (ST.chatPinLayoutKey) {
      const focused = ST.nodes.find(n => n.id === ST.focus);
      const pos = ST.pos.get(ST.focus);
      // Panning can leave focus in an earlier category. Restore where the user was reading.
      if (!pos || pos.pinPageX != null || focused?.screenPin)
        sl = stPinScrollTarget(sl, Number.isFinite(v.sl) ? null : focused) ?? sl;
    }
    if (sl + a.clientWidth > a.scrollWidth) stGrow?.(sl + a.clientWidth);
    a.scrollLeft = sl; stMap?.();
    if (typeof stPmRestored === "function") stPmRestored();
  });
}
function pgKick() {                                // windows already loaded (kept across the switch, or loaded before the pages came in): no load to wait for
  for (const n of stWins()) { const f = n.el?.querySelector("iframe"); try { if (PG.pending.has(n.id) && f?.contentDocument?.readyState === "complete" && f.contentDocument.querySelector("#cdlg")) pgRestore(n, f); } catch {} }
}
window.pgCancelRestore = function (n) {
  const id = typeof n === "string" ? n : n?.id, state = PG.restoreTimers.get(id);
  if (!state) return;
  state.cancelled = true; state.unbind?.();
  for (const timer of state.timers) clearTimeout(timer);
  state.timers.clear(); PG.restoreTimers.delete(id);
  const current = ST.nodes.find((x) => x.id === id); if (current) delete current._pgRestoring;
};
window.pgRestore = function (n, f) {               // a window of the page you switched to has loaded: back where you were reading, your draft back in
  // iframe load handlers may still hold the node from before pgApply replaced the snapshot.
  n = ST.nodes.find((x) => x.id === n.id) || n;
  const reading = PG.markReadings?.get(n);
  const pending = PG.pending.get(n.id);
  if (!pending && !reading) return;
  const p = pending || n.prog || {};
  const restoreDraft = !!pending || !!PG.restoreTimers.get(n.id)?.draftPending;
  PG.markReadings?.delete(n); PG.pending.delete(n.id);
  if (pending) n.prog = p;
  const cw = f.contentWindow; let d; try { d = f.contentDocument; } catch { return; }
  window.pgCancelRestore(n);
  const state = { frame: f, document: d, timers: new Set(), cancelled: false, draftPending:restoreDraft };
  PG.restoreTimers.set(n.id, state);
  const schedule = (fn, delay) => {
    const timer = setTimeout(() => { state.timers.delete(timer); if (!state.cancelled) fn(); }, delay);
    state.timers.add(timer); return timer;
  };
  const cleanup = () => {
    if (!state.timers.size && PG.restoreTimers.get(n.id) === state) {
      state.unbind?.(); PG.restoreTimers.delete(n.id);
    }
  };
  const currentDocument = () => {
    if (state.cancelled || !f.isConnected || !ST.nodes.includes(n)) return false;
    try { return f.hasAttribute("src") && f.contentDocument === d; } catch { return false; }
  };
  if (pending) n._pgRestoring = true;
  pgWatchScroll(d);
  if (reading || !p.stay) try { cw.eval("typeof PJ === 'object' && (PJ.jumped = true)"); if (cw.S) { cw.S.focusDone = true; cw.S.scrollChat = false; } } catch {}   // its own "start at the latest words" stands down
  let touched = false; const mark = () => { touched = true; delete n._pgRestoring; };
  const interaction = ["wheel", "keydown", "pointerdown", "touchstart"];
  state.unbind = () => { for (const ev of interaction) d.removeEventListener?.(ev, mark, true); };
  for (const ev of interaction) d.addEventListener(ev, mark, { capture: true, once: true, passive: true });
  const put = () => {                               // the message that was at the top, where it was — held while the conversation fills in
    if (reading) {
      const box = d.querySelector('#cdlg');
      if (!box?.clientHeight || !d.querySelector('#cdlgIn')?.firstElementChild) return false;
      const anchor = reading.anchor && d.getElementById(reading.anchor);
      box.scrollTop = anchor ? box.scrollTop + anchor.getBoundingClientRect().top - box.getBoundingClientRect().top + reading.offset : reading.scrollTop;
      return !!anchor || (!reading.anchor && Math.abs(box.scrollTop - reading.scrollTop) < 1);
    }
    const box = d.querySelector("#cdlg"), ms = [...d.querySelectorAll("#cdlgIn .cmsg")]; if (!box || !ms.length || !box.clientHeight || (p.msgs && ms.length < p.msgs)) return false;
    if (p.end) box.scrollTop = box.scrollHeight;
    else { const m = ms[Math.min(p.msg || 0, ms.length - 1)]; box.scrollTop += m.getBoundingClientRect().top - box.getBoundingClientRect().top + (p.off || 0); }
    return true;
  };
  const t0 = Date.now(); let restoredAt = null;
  const tick = () => {
    if (!currentDocument() || touched || (!reading && (p.stay || n.managerProject))) { delete n._pgRestoring; cleanup(); return; }
    let restored = false; try { restored = put(); } catch {}
    if (restored && restoredAt == null) restoredAt = Date.now();
    // Let slow history finish, but don't retain a closed/replaced iframe forever.
    const waitingForContent = restoredAt == null;
    const remaining = waitingForContent ? 30000 - (Date.now() - t0) : 6000 - (Date.now() - restoredAt);
    if (remaining > 0) schedule(tick, Math.min(250, remaining));
    else { delete n._pgRestoring; cleanup(); }
  };
  const draft = () => {
    if (!currentDocument()) { cleanup(); return; }
    const t = d.querySelector("#chatText");
    if (!t) { const remaining = 30000 - (Date.now() - t0); if (remaining > 0) schedule(draft, Math.min(250, remaining)); else cleanup(); return; }
    state.draftPending = false;
    if (p.draft && !t.value.trim()) { t.value = p.draft; try { cw.S.chatDraft = p.draft; } catch {} t.dispatchEvent(new Event("input", { bubbles: true })); }
    cleanup();
  };
  if (restoreDraft) schedule(draft, 150);
  if (reading) tick(); else schedule(tick, 150);
};

/* ------------------------------------------------ add, switch, rename, write over, delete */
async function pgGo(id) {
  if (id === PG.cur) return;
  if (typeof stFileCanClose === "function" && stWins().some(n => n.file && !stFileCanClose(n))) return;
  await pgSaveCur(true);
  if (await pgRouteDevice(id)) return;
  let p; try { p = await api(pgUrl(id)); } catch (e) { toast(L("打不开这个页面：", "Could not open the page: ") + e.message); return; }
  PG.cur = id; store.set(pgSelectionKey(), id); PG.sig = "";
  pgApply(p.snap); PG.sig = JSON.stringify(ST.nodes) + JSON.stringify(ST.ws);
  pgBtn(); pgPanelDraw();
}
const pgId = () => Math.random().toString(36).slice(2, 10);
function pgNextName() { const ns = PG.list.map((p) => Number((/^(?:页面|Page) (\d+)$/.exec(p.name) || [])[1] || 0)); return L(`页面 ${Math.max(0, ...ns) + 1}`, `Page ${Math.max(0, ...ns) + 1}`); }
async function pgNew() {                            // an empty stage (the notepad only, unless you closed it)
  const id = pgId(), snap = { v: 5, nodes: store.get("pga_pad_off") === "1" ? [] : [stPadNode(-1)], ws: {}, view: {} };
  try { await pgPut(id, { name: pgNextName(), snap }); } catch (e) { toast(e.message); return; }
  await pgGo(id);
}
async function pgShot() {                           // a snapshot of the stage as it stands, kept under its own name; you stay where you are
  const now = new Date(), stamp = `${now.getMonth() + 1}-${now.getDate()} ${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
  const name = prompt(L("这份快照叫什么？", "Name this snapshot"), `${pgName(pgCur())} · ${stamp}`); if (!name?.trim()) return;
  try { await pgPut(pgId(), { name: name.trim(), snap: pgSnap() }); toast(L(`已存成「${name.trim()}」，你还在当前页面`, `Saved as “${name.trim()}”; you are still on this page`)); } catch (e) { toast(e.message); }
  pgPanelDraw();
}
async function pgCopy(id) {
  const src = PG.list.find((p) => p.id === id); if (!src) return;
  try { const snap = id === PG.cur ? pgSnap() : (await api(pgUrl(id))).snap; await pgPut(pgId(), { name: L(`${pgName(src)} 副本`, `${pgName(src)} copy`), snap }); } catch (e) { toast(e.message); }
  pgPanelDraw();
}
async function pgRename(id) {
  const p = PG.list.find((x) => x.id === id), t = p && prompt(L("这个页面叫什么？", "Name this page"), p.name); if (!t?.trim()) return;
  try { await pgPut(id, { name: t.trim() }); } catch (e) { toast(e.message); }
  pgBtn(); pgPanelDraw();
}
async function pgOver(id) {                         // another page made what the stage is now
  const p = PG.list.find((x) => x.id === id); if (!p) return;
  if (!confirm(L(`用现在的台面覆盖「${pgName(p)}」？它原来的排法和进度会被替换。`, `Write the stage as it is now over “${pgName(p)}”? What it held is replaced.`))) return;
  try { await pgPut(id, { snap: pgSnap() }); toast(L(`「${pgName(p)}」已更新`, `“${pgName(p)}” updated`)); } catch (e) { toast(e.message); }
  pgPanelDraw();
}
async function pgDel(id) {
  const p = PG.list.find((x) => x.id === id); if (!p) return;
  if (PG.list.length < 2) { toast(L("至少要留一个页面", "Keep at least one page")); return; }
  if (!confirm(L(`删掉页面「${pgName(p)}」？里面的对话本身不会删，只是这一页的排法和进度没了。`, `Delete the page “${pgName(p)}”? Its conversations stay; only this arrangement goes.`))) return;
  if (id === PG.cur) { await pgGo(PG.list.find((x) => x.id !== id).id); if (id === PG.cur) return; }
  try { await api(pgUrl(id), { method: "DELETE" }); } catch {}
  PG.list = PG.list.filter((x) => x.id !== id); pgBtn(); pgPanelDraw();
}

/* ------------------------------------------------ the button on the map, and the panel it opens: every page, searchable */
window.pgBtn = function () {
  const button = $("#stpgb");
  if (!button) return;
  button.innerHTML = `<svg class="st-glyph" viewBox="0 0 16 16" aria-hidden="true" focusable="false">
    <rect x="2" y="2.5" width="12" height="11" rx="2"/><path d="M2 6h12"/>
  </svg><span class="stpg-name">${esc(pgName(pgCur()))}</span><em aria-hidden="true">▾</em>`;
};
const pgTitle = (c) => { const t = c.key && stTitle(c.key); return t && t !== c.key ? t : c.prog?.title || t || L("新对话", "New chat"); };   // known now, else as it was when saved
function pgChatLine(c) {
  const p = c.prog || {}, t = pgTitle(c);
  const read = p.end ? L("读到最新", "at the latest") : p.msgs ? L(`读到 ${Math.round(((p.msg || 0) + 1) / p.msgs * 100)}%`, `read ${Math.round(((p.msg || 0) + 1) / p.msgs * 100)}%`) : "";
  const bits = [p.turns ? L(`${p.turns} 轮`, `${p.turns} turns`) : "", read, p.draft ? L("✎ 有草稿", "✎ draft") : "", p.last ? ago(p.last) : ""].filter(Boolean);
  return `<div class="pgchat" title="${esc(t + (p.draft ? "\n✎ " + p.draft.slice(0, 200) : ""))}"><span>${c.mini ? "▫ " : ""}${esc(t)}</span><em>${esc(bits.join(" · "))}</em></div>`;
}
function pgCard(p) {
  const on = p.id === PG.cur, chats = on ? stWins().filter((w) => !w.pad).map((w) => ({ key: w.key, mini: w.mini, w: w.bw, ws: w.ws, prog: pgProg(w) || w.prog })) : p.chats || [];
  const ws = on ? ST.ws || {} : p.ws || {}, row = chats.filter((c) => !c.mini), tot = row.reduce((s, c) => s + (c.w || 600), 0) || 1;
  const strip = row.map((c) => `<i style="flex:${(c.w || 600) / tot};${ws[c.ws] ? `--wc:${ws[c.ws].c}` : ""}" class="${ws[c.ws] ? "ws" : ""}"></i>`).join("");
  return `<div class="pgcard${on ? " on" : ""}" data-pggo="${esc(p.id)}">
    <div class="pgch"><b>${esc(pgName(p))}</b>${on ? `<span class="pgnow">${L("当前", "current")}</span>` : ""}<em>${L(`${chats.length} 个对话`, `${chats.length} chats`)} · ${esc(on ? L("自动保存", "saved as you go") : ago(p.updated_at))}</em>
      <span class="pgacts"><i data-pgop="rename" title="${L("重命名", "Rename")}">✎</i>${on ? "" : `<i data-pgop="over" title="${L("用现在的台面覆盖它", "Write the stage as it is now over it")}">⤓</i>`}<i data-pgop="copy" title="${L("复制一份", "Duplicate")}">⧉</i><i data-pgop="del" title="${L("删除", "Delete")}">×</i></span></div>
    ${strip ? `<div class="pgstrip">${strip}</div>` : ""}
    <div class="pgchats">${chats.slice(0, 6).map(pgChatLine).join("")}${chats.length > 6 ? `<div class="pgchat more">${L(`还有 ${chats.length - 6} 个…`, `${chats.length - 6} more…`)}</div>` : ""}${chats.length ? "" : `<div class="pgchat more">${L("空白页面", "Empty page")}</div>`}</div></div>`;
}
function pgPanelDraw() {
  const box = $("#pgpanel"); if (!box) return;
  const q = (box.querySelector("#pgq")?.value || "").trim().toLowerCase();
  const hit = (p) => !q || pgName(p).toLowerCase().includes(q) || (p.chats || []).some((c) => pgTitle(c).toLowerCase().includes(q));
  const list = [...PG.list].sort((a, b) => (b.id === PG.cur) - (a.id === PG.cur) || (b.updated_at || "").localeCompare(a.updated_at || "")).filter(hit);
  box.querySelector("#pglist").innerHTML = list.map(pgCard).join("") || `<div class="cvdim" style="padding:16px">${PG.ready ? L("没有找到", "Nothing found") : L("载入中…", "Loading…")}</div>`;
}
function pgPanel(btn) {
  if ($("#pgpanel")) { $("#pgpanel").remove(); return; }
  document.querySelector(".stmenu")?.remove();
  const b = btn.getBoundingClientRect(), m = document.createElement("div"); m.id = "pgpanel"; m.className = "pgpanel card";
  m.style.left = Math.max(8, Math.min(b.left, innerWidth - 480)) + "px"; if (btn.closest('.map-bottom')) m.style.bottom = (innerHeight - b.top + 6) + 'px';
  else m.style.top = b.bottom + 6 + 'px';
  m.innerHTML = `<div class="pgh"><b>${L("页面", "Pages")}</b><span class="cvdim">${L("整个台面的快照：打开了哪些对话、怎么排的、每个读到哪。一次处理一个", "Snapshots of the whole stage: which conversations, how they stand, how far each got. One at a time")}</span></div>
    <div class="pgtools"><input id="pgq" placeholder="${L("搜页面名或里面的对话…", "Search pages or their conversations…")}"><button class="sm" data-pgnew><svg class="st-glyph" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M8 3v10M3 8h10"/></svg>${L("新建空白", "New")}</button><button class="sm" data-pgshot title="${L("把现在的台面另存一份，你留在当前页面", "Keep the stage as it is now under a name; you stay on this page")}"><svg class="st-glyph" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M2.25 5.25h2l1.1-1.5h5.3l1.1 1.5h2A1.25 1.25 0 0 1 15 6.5v5.75a1.25 1.25 0 0 1-1.25 1.25H2.25A1.25 1.25 0 0 1 1 12.25V6.5a1.25 1.25 0 0 1 1.25-1.25Z"/><circle cx="8" cy="9" r="2.25"/></svg>${L("存快照", "Snapshot")}</button></div>
    <div class="pglist" id="pglist"></div>`;
  document.body.appendChild(m); m.querySelector("#pgq").addEventListener("input", pgPanelDraw); pgPanelDraw(); m.querySelector("#pgq").focus();
  if (PG.ready) api(pgUrl()).then((l) => { PG.list = l; pgPanelDraw(); }).catch(() => {});   // changed in another window meanwhile

}
document.addEventListener("click", (e) => {
  const open = e.target.closest("[data-pgopen]"); if (open) { pgPanel(open); return; }
  const box = $("#pgpanel"); if (!box) return;
  if (!e.target.closest("#pgpanel")) { if (!e.target.closest(".modal")) box.remove(); return; }
  if (e.target.closest("[data-pgnew]")) { pgNew(); return; }
  if (e.target.closest("[data-pgshot]")) { pgShot(); return; }
  const card = e.target.closest("[data-pggo]"); if (!card) return; const id = card.dataset.pggo, op = e.target.closest("[data-pgop]")?.dataset.pgop;
  if (op === "rename") pgRename(id); else if (op === "over") pgOver(id); else if (op === "copy") pgCopy(id); else if (op === "del") pgDel(id); else pgGo(id);
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && $("#pgpanel")) $("#pgpanel").remove(); });

/* ------------------------------------------------ starting: the pages from the server; the first time, the stage you had becomes 页面 1
   (and pages kept in this browser by the earlier version are carried over) */
const pgSelectionKey = () => "pga:page:selected:" + S.uid;

function pgPlatform() {
  const ua = navigator.userAgent || "";
  if (/iPhone|iPod/.test(ua)) return "iPhone";
  if (/iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return "iPad";
  if (/Android/.test(ua)) return "Android";
  if (/Windows/.test(ua)) return "Windows";
  if (/Macintosh|Mac OS X/.test(ua)) return "Mac";
  if (/Linux/.test(ua)) return "Linux";
  return L("本设备", "This device");
}

async function pgDeviceHome(platform) {
  // A local desktop browser and the desktop app share the identity of their PGA node.
  // A phone may use a loopback gateway into another machine and needs its own page.
  if (["Mac","Windows","Linux"].includes(platform) && ["localhost","127.0.0.1","[::1]"].includes(location.hostname)) {
    const mesh = await api("/v1/mesh/status").catch(() => null);
    if (/^[0-9a-f]{64}$/.test(mesh?.iroh_endpoint_id || "")) return "device-" + mesh.iroh_endpoint_id.slice(0, 32);
  }
  let id = store.get("pga:page:device");
  if (!id) {
    id = "device-" + Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, "0")).join("");
    store.set("pga:page:device", id);
  }
  return id;
}

function pgOpenEnvironment(url, title) {
  const workspace = document.createElement("section");
  workspace.style.cssText = "position:fixed;inset:0;z-index:2147483646;display:flex;flex-direction:column;background:Canvas";
  const back = document.createElement("button");
  back.className = "sm";
  back.style.alignSelf = "flex-start";
  back.textContent = L("‹ 返回本机", "‹ Back to this device");
  back.onclick = () => workspace.remove();
  const frame = document.createElement("iframe");
  frame.title = title;
  frame.style.cssText = "border:0;width:100%;flex:1;min-height:0";
  frame.onerror = () => {
    if (!workspace.isConnected) return;
    workspace.remove();
    toast(L("连接设备失败，请稍后重试", "Could not connect to the device. Please try again."));
  };
  frame.referrerPolicy = "no-referrer";
  frame.src = url.href;
  workspace.append(back, frame);
  document.body.append(workspace);
  frame.focus();
}

// Each machine can supply its own forwarded PGA environments. The cloud has its own user and storage.
async function pgLinkedEnvironments(container) {
  if (!["localhost", "127.0.0.1", "[::1]"].includes(location.hostname)) return;
  let entries;
  try { entries = (await import("/ui/local-environments.js")).default; } catch { return; }
  if (!Array.isArray(entries)) return;
  for (const entry of entries) {
    if (!entry?.name || !/^http:\/\/127\.0\.0\.1:\d{1,5}$/.test(entry.origin)) continue;
    if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(entry.user || "")) continue;
    const url = new URL(entry.origin);
    url.search = new URLSearchParams({as:entry.user, view:"stage"});
    const button = document.createElement("button");
    button.className = "sm";
    button.textContent = entry.name;
    button.onclick = async () => {
      pgOpenEnvironment(url, entry.name);
    };
    container.append(button);
  }
}

async function pgRouteDevice(id) {
  if (!/^device-[0-9a-f]{32}$/.test(id) || id === store.get("pga:page:device")) return false;
  const request = Symbol();
  PG.deviceRequest = request;
  try {
    const mesh = await api("/v1/mesh/status");
    if (PG.deviceRequest !== request) return true;
    if (id === "device-" + mesh.iroh_endpoint_id?.slice(0, 32)) return false;
    const {origin} = await api("/v1/mesh/device-pages/" + id + "/open", {method:"POST", body:{}});
    if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw new Error("Invalid gateway");
    if (PG.deviceRequest !== request) return true;
    const url = new URL(origin);
    url.search = new URLSearchParams({as:S.uid, view:"stage", devicePage:id});
    pgOpenEnvironment(url, mesh.devices?.find(device => device.id === id)?.name || L("远程工作区", "Remote workspace"));
  } catch {
    if (PG.deviceRequest !== request) return true;
    toast(L("连接设备失败，请稍后重试", "Could not connect to the device. Please try again."));
    if (!PG.ready && PG.cur === id) {
      PG.cur = null;
      return false;
    }
  }
  return true;
}

function pgWorkspaceChat(id, source, target) {
  const conversation = "chat:" + id + "-codex";
  const base = "/v1/users/" + encodeURIComponent(S.uid);
  const form = document.createElement("form");
  form.style.cssText = "display:grid;gap:.7em;width:min(40rem,85vw);margin-top:1em";
  const label = document.createElement("label"), input = document.createElement("textarea");
  label.textContent = L("使用 ", "Use ") + (source || "PGA") + L(" 的 Codex 操作 ", "’s Codex on ") + target;
  input.required = true;
  input.rows = 3;
  label.append(input);
  input.style.cssText = "display:block;width:100%;box-sizing:border-box";
  const history = document.createElement("div"), send = document.createElement("button");
  history.style.cssText = "max-height:50vh;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere";
  history.setAttribute("role", "log");
  send.textContent = L("发送", "Send");
  function line(who, value) {
    const p = document.createElement("p"), name = document.createElement("b");
    name.textContent = who + "  ";
    p.append(name, value); history.append(p);
    history.scrollTop = history.scrollHeight;
  }
  send.disabled = true;
  api(base + "/chats/" + encodeURIComponent(conversation) + "?limit=25").then(data => {
    for (const row of data.turns || []) line(row.role === "user" ? L("你", "You") : "Codex", row.text || row.error || "");
  }).catch(e => line("PGA", e.message)).finally(() => { send.disabled = false; });
  form.onsubmit = async event => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || send.disabled) return;
    line(L("你", "You"), text);
    send.disabled = true;
    send.textContent = L("正在执行…", "Running…");
    input.value = "";
    try {
      const result = await api(base + "/agents/ask", {method:"POST", body:{agent:"codex", conversation, text, mcp:false}});
      line("Codex", result.text || result.error || L("执行失败", "Execution failed"));
    } catch (e) { line("PGA", e.message); }
    finally { send.disabled = false; send.textContent = L("发送", "Send"); }
  };
  form.append(history, label, send);
  return form;
}

async function pgInit() {
  const platform = pgPlatform();
  const requested = new URLSearchParams(location.search).get("devicePage");
  PG.cur = /^device-[0-9a-f]{32}$/.test(requested) ? requested : store.get(pgSelectionKey());
  if (await pgRouteDevice(PG.cur)) return;
  let list; try { list = await api(pgUrl()); } catch { return; }
  // Keep the established Mac stage on upgrade. Other devices get a fresh stage on first use.
  if (!PG.cur && platform === "Mac") PG.cur = store.get("pga_page_cur");
  if (!list.length) {
    let old = null; try { old = JSON.parse(localStorage.getItem("pga_pages") || "null"); } catch {}
    for (const p of old?.list || []) { let snap = null;
      if (p.id === old.cur) snap = pgSnap(); else try { snap = JSON.parse(localStorage.getItem("pga_pg_" + p.id) || "null"); } catch {}
      if (snap) try { await api(pgUrl(p.id), { method: "PUT", body: { name: p.name, snap } }); } catch {} }
    if (platform === "Mac" && old?.list?.length) PG.cur = old.cur;
    try { localStorage.removeItem("pga_pages"); for (const p of old?.list || []) localStorage.removeItem("pga_pg_" + p.id); } catch {}
    list = await api(pgUrl()).catch(() => []);
  }
  PG.list = list;
  const here = list.find((p) => p.id === PG.cur);
  if (!here) {
    const home = await pgDeviceHome(platform);
    try {
      if (!list.some(p => p.id === home)) {
        const preserveStage = platform === "Mac" && !list.length;
        const body = { name: platform };
        if (preserveStage) body.snap = pgSnap();
        await pgPut(home, body);
      }
      const page = await api(pgUrl(home));
      PG.cur = home;
      pgApply(page.snap);
    } catch (e) { toast(e.message); return; }
  } else if (!stWins().some((w) => !w.pad) && here.chats?.length) {   // this browser lost its stage (cleared storage): the page brings it back
    try { pgApply((await api(pgUrl(PG.cur))).snap); } catch {}
  }
  else {
    let saved; try { saved = JSON.parse(sessionStorage.getItem(pgLocalKey()) || "null"); } catch {}
    if (saved) pgApply(saved);
    else {
      // pga_st4 stores the layout but not the arena scroll offset.
      try { pgApply((await api(pgUrl(PG.cur))).snap); } catch {
        for (const n of stWins()) if (!n.pad && !n.file && n.prog) PG.pending.set(n.id, n.prog);
      }
    }
  }
  for (const n of stWins()) try { pgWatchScroll(n.el?.querySelector("iframe")?.contentDocument); } catch {}
  if (PG.cur) store.set(pgSelectionKey(), PG.cur);
  pgKick();
  const s = pgSnap(); PG.sig = JSON.stringify(s.nodes) + JSON.stringify(s.ws);
  PG.ready = true; pgBtn(); pgPanelDraw();
}
// Only opening the stage needs saved pages. Conversation frames never poll for it.
function pgStart() {
  if (!S.uid || PG.ready || PG.starting) return PG.starting;
  PG.starting = pgInit().finally(() => { PG.starting = null; });
  return PG.starting;
}
