/* PGA app · the chat experience learned from Open WebUI (reimplemented, not copied — see notes/open-webui-study.md):
   rich answers (highlighted code with copy and preview, KaTeX math, Mermaid diagrams), an action bar on every message
   (copy, regenerate with versions, rate, read aloud, edit = a new branch), a composer with attachments, voice input,
   "/" prompts, "@" agents and ↑ history, search across everything you said, rename and export, and keyboard shortcuts.
   Plain script in the app's shared global scope, loaded after app-live.js and before app-events.js. */

/* Keep an in-progress draft usable when an answer or queue update redraws the composer. */
function paintComposer(html) {
  const host = $('#ccomp');
  if (!host) return;
  const key = String(S.lineView ? S.lineTarget : S.imp?.key || S.chat || '');
  const box = host.querySelector('#chatText');
  const focused = box && document.activeElement === box && host.dataset.composerKey === key;
  if (focused && box._pgaComposing) {
    if (!box._composerRedrawPending) {
      box._composerRedrawPending = true;
      box.addEventListener('compositionend', () => setTimeout(() => {
        box._composerRedrawPending = false;
        if (box.isConnected && host.dataset.composerKey === key) renderChat();
      }, 0), {once:true});
    }
    return;
  }
  const draft = focused ? {value:box.value, start:box.selectionStart, end:box.selectionEnd,
    direction:box.selectionDirection, top:box.scrollTop} : null;
  // Detaching a range input cancels the browser's active drag. Refresh its siblings in place.
  const rail = host.dataset.composerKey === key && host.querySelector('#modelRail');
  if (rail?.parentElement) {
    const inner = rail.parentElement;
    const template = document.createElement('template');
    template.innerHTML = html;
    const nextInner = template.content.firstElementChild;
    const bar = nextInner.querySelector('.cbar');
    for (const child of [...inner.childNodes]) if (child !== rail) child.remove();
    while (nextInner.firstChild && nextInner.firstChild !== bar) rail.before(nextInner.firstChild);
    inner.append(...nextInner.childNodes);
  } else {
    host.innerHTML = html;
  }
  host.dataset.composerKey = key;
  const next = host.querySelector('#chatText');
  if (next && (S.sending || S.regenBusy)) next.placeholder = L('可以继续输入 · 发送时插入当前任务，不支持时排队', 'Keep typing · Send inserts into the current task, or queues if unavailable');
  if (draft && next) {
    next.value = draft.value;
    next.focus({preventScroll:true});
    next.setSelectionRange(draft.start, draft.end, draft.direction);
    next.scrollTop = draft.top;
  }
}

/* ------------------------------------------------ rich answers */
let MATH_ON = false;
function mathExtensions() {               // $…$, $$…$$, \(…\), \[…\] → KaTeX, inside marked (so markdown does not eat the math)
  if (MATH_ON || !window.marked || !window.katex) return;
  MATH_ON = true;
  const tex = (t, display) => { try { return katex.renderToString(t, { displayMode: display, throwOnError: false }); } catch { return esc(t); } };
  marked.use({ extensions: [
    { name: "mathBlock", level: "block", start: (src) => { const i = src.search(/\$\$|\\\[/); return i < 0 ? undefined : i; },
      tokenizer(src) { const m = /^\$\$([\s\S]+?)\$\$/.exec(src) || /^\\\[([\s\S]+?)\\\]/.exec(src); if (m) return { type: "mathBlock", raw: m[0], text: m[1].trim() }; },
      renderer: (t) => `<div class="mathb">${tex(t.text, true)}</div>` },
    { name: "mathInline", level: "inline", start: (src) => { const i = src.search(/\$(?!\s)|\\\(/); return i < 0 ? undefined : i; },
      tokenizer(src) { const m = /^\$(?![\s$])([^$\n]+?)(?<!\s)\$(?!\d)/.exec(src) || /^\\\(([\s\S]+?)\\\)/.exec(src); if (m) return { type: "mathInline", raw: m[0], text: m[1] }; },
      renderer: (t) => tex(t.text, false) },
  ] });
}
let MERMAID = null;
function loadMermaid() {
  if (MERMAID) return MERMAID;
  MERMAID = new Promise((ok) => { const s = document.createElement("script"); s.src = "https://cdn.jsdelivr.net/npm/mermaid@10.9.1/dist/mermaid.min.js";
    s.onload = () => { mermaid.initialize({ startOnLoad: false, theme: document.documentElement.dataset.theme === "light" ? "default" : "dark", securityLevel: "strict" }); ok(window.mermaid); };
    s.onerror = () => ok(null); document.head.appendChild(s); });
  return MERMAID;
}
const PREVIEWABLE = /^(html|svg|xml)$/i;
function enhance(root) {                   // code blocks: highlight, a header with the language, copy and (for HTML/SVG) preview
  mathExtensions();
  for (const code of root.querySelectorAll("pre > code:not([data-done])")) {
    code.dataset.done = "1";
    const pre = code.parentElement, lang = ((code.className.match(/language-([\w+-]+)/) || [])[1] || "").toLowerCase();
    if (lang === "mermaid") {
      const box = document.createElement("div"); box.className = "mermaid"; box.textContent = code.textContent; pre.replaceWith(box);
      loadMermaid().then((m) => m && m.run({ nodes: [box] }).catch(() => { box.classList.add("bad"); }));
      continue;
    }
    if (window.hljs) { try { if (lang && hljs.getLanguage(lang)) hljs.highlightElement(code); else if (!lang && code.textContent.length < 20000) hljs.highlightElement(code); } catch {} }
    const hd = document.createElement("div"); hd.className = "codehd";
    hd.innerHTML = `<span>${esc(lang || (code.result?.language) || "code")}</span><span class="grow"></span>${PREVIEWABLE.test(lang) || /^\s*<(!doctype|html|svg)/i.test(code.textContent) ? `<button data-act="preview">${L("预览", "Preview")}</button>` : ""}<button data-act="copycode">${L("复制", "Copy")}</button>`;
    pre.classList.add("codeblk"); pre.insertBefore(hd, code);
  }
}
new MutationObserver((ms) => { for (const m of ms) for (const n of m.addedNodes) if (n.nodeType === 1 && (n.querySelector?.("pre > code:not([data-done])") || n.matches?.("pre"))) { enhance(n.matches?.("pre") ? n.parentElement : n); } })
  .observe(document.body, { childList: true, subtree: true });

/* copy: the clipboard API where the page may use it, else a hidden text box (focused and selected, or the browser
   copies nothing); the button itself says it worked, and when the browser refuses both the text is selected on the
   page for ⌘C — never a "copied" that did not happen */
async function copyText(t, btn, el) {
  let ok = false;
  try { if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(t); ok = true; } } catch {}
  if (!ok) {
    const a = document.createElement("textarea"), keep = document.activeElement;
    a.value = t; a.setAttribute("readonly", ""); a.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;pointer-events:none";
    document.body.appendChild(a); a.focus({ preventScroll: true }); a.select(); a.setSelectionRange(0, a.value.length);
    try { ok = document.execCommand("copy"); } catch { ok = false; }
    a.remove(); try { keep?.focus?.({ preventScroll: true }); } catch {}
  }
  if (ok && btn) {
    const was = btn.innerHTML; btn.classList.add("copied"); btn.innerHTML = btn.dataset.act === "copycode" ? L("已复制 ✓", "Copied ✓") : "✓";
    clearTimeout(btn._t); btn._t = setTimeout(() => { btn.innerHTML = was; btn.classList.remove("copied"); }, 1500);
  }
  if (!ok && el) { const r = document.createRange(); r.selectNodeContents(el); const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r); }
  toast(ok ? L("已复制", "Copied") : el ? L("浏览器不让网页写剪贴板：已帮你选中，按 ⌘C 复制", "The browser blocks the clipboard: selected for you, press ⌘C")
    : L("浏览器不让网页写剪贴板，复制没有成功", "The browser blocks the clipboard; nothing was copied"));
  return ok;
}
function preview(code) {
  modal(`<div class="pvh"><b>${L("预览", "Preview")}</b><span class="dimt">${L("在隔离的框里运行，不能读你的页面", "Runs in an isolated frame; it cannot read your page")}</span></div>
    <iframe class="pvf" sandbox="allow-scripts" referrerpolicy="no-referrer"></iframe>`);
  const f = document.querySelector(".modal .pvf"); f.srcdoc = code;
  document.querySelector(".modal .box").classList.add("wide");
}

/* ------------------------------------------------ the action bar on each message */
const ICO = (d) => `<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${d}</svg>`;
const I = { copy: ICO('<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h8"/>'), regen: ICO('<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>'),
  speak: ICO('<path d="M11 5 6 9H3v6h3l5 4z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M18.5 5.5a9 9 0 0 1 0 13"/>'),
  up: ICO('<path d="M7 11v9H4v-9z"/><path d="M7 11l4-8a2 2 0 0 1 3 2l-1 5h5a2 2 0 0 1 2 2.3l-1.2 6A2 2 0 0 1 16.8 20H7"/>'),
  down: ICO('<path d="M7 13V4H4v9z"/><path d="M7 13l4 8a2 2 0 0 0 3-2l-1-5h5a2 2 0 0 0 2-2.3l-1.2-6A2 2 0 0 0 16.8 4H7"/>'),
  edit: ICO('<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>'), clip: ICO('<path d="m21 11-8.5 8.5a5 5 0 0 1-7-7L14 4a3.5 3.5 0 0 1 5 5l-8.5 8.5a2 2 0 0 1-3-3L15 7"/>'),
  mic: ICO('<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0"/><path d="M12 18v3"/>'), search: ICO('<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>') };

const CI = {
  model: ICO('<rect x="5" y="5" width="14" height="14" rx="3"/><path d="M9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3"/>'),
  effort: ICO('<path d="M4 7h16M4 17h16"/><circle cx="9" cy="7" r="2" fill="var(--panel)"/><circle cx="15" cy="17" r="2" fill="var(--panel)"/>'),
  reference: ICO('<path d="M12 6c-3-2-6-2-9-1v14c3-1 6-1 9 1 3-2 6-2 9-1V5c-3-1-6-1-9 1v14"/><path d="M6 9h3m6 0h3"/>'),
  split: ICO('<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M12 4v16M6 8h3m6 0h3M6 12h3m6 0h3"/>'),
  knowledge: ICO('<path d="M4 3h11l4 4v14H4zM14 3v5h5M8 12h7M8 16h5"/>'),
  library: ICO('<path d="M4 4v16M9 4v16M14 4v16M18 4l3 16M3 8h2m3 0h2m3 0h2"/>'),
  polish: ICO('<path d="m4 20 12-12 4 4L8 24" transform="translate(0 -3)"/><path d="m5 3 1 3 3 1-3 1-1 3-1-3-3-1 3-1zM19 2v4m-2-2h4"/>'),
  note: ICO('<path d="M12 4H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h13a2 2 0 0 0 2-2v-7M15 3l6 6M12 16l-4 1 1-4L19 3l3 3z"/>')
};
const plain = (t) => String(t || "").replace(/```[\s\S]*?```/g, " ").replace(/[#*_`>|-]+/g, " ").replace(/\s+/g, " ").trim();
function questionBranchButton(point, key) {
  return `<button class="txt" data-cbranch="question:${esc(point)}" data-ckey="${esc(key)}" title="${L("在新页面用当时的上下文重新回答这一问", "Answer this question again in a new page with its original context")}">${L("从这里继续", "Carry on here")}</button>`;
}
function continueTaskButton(t) {
  return `<button type="button" class="txt" data-source-chat="${esc(t.thread)}" title="${L('打开这项任务的原对话', 'Open the original task conversation')}">${L('从这里继续', 'Carry on here')}</button>`;
}
function userActs(t, key, prevRun) {
  if (!t.run) return "";
  return `<div class="macts right"><button data-act="copy" data-text="${esc(t.text)}" title="${L("复制", "Copy")}">${I.copy}</button>
    ${t.thread ? continueTaskButton(t) : questionBranchButton(t.run, key)}
    <button data-act="edit" data-run="${t.run}" data-key="${esc(key)}" data-prev="${esc(prevRun || "")}" title="${L("改一改再问：长成一条新分支，原来的不动", "Edit and ask again: grows a new branch, the original stays")}">${I.edit}</button></div>`;
}
function replyActs(t, key) {
  if (!t.run) return "";
  const vs = t.versions || [], i = Math.max(0, vs.findIndex((v) => v.run === t.version)), busy = S.regenBusy === t.run, sec = t.second, sb = S.secondBusy === t.run;
  return `<div class="macts">
    ${vs.length > 1 ? `<span class="vers"><button data-act="ver" data-run="${t.run}" data-v="${esc(vs[Math.max(0, i - 1)].run)}" ${i === 0 ? "disabled" : ""}>‹</button><span class="num">${i + 1}/${vs.length}</span><button data-act="ver" data-run="${t.run}" data-v="${esc(vs[Math.min(vs.length - 1, i + 1)].run)}" ${i === vs.length - 1 ? "disabled" : ""}>›</button></span>` : ""}
    <button data-act="copy" data-text="${esc(t.text)}" title="${L("复制", "Copy")}">${I.copy}</button>
    <button data-act="regen" data-run="${t.run}" data-key="${esc(key)}" ${busy ? "disabled" : ""} title="${L("重新生成：同样的问题再答一版，几版之间可以切换", "Regenerate: another version of this answer; flip between versions")}">${busy ? `<span class="spin"></span>` : I.regen}</button>
    <button data-act="speak" data-text="${esc(plain(t.text).slice(0, 4000))}" title="${L("朗读", "Read aloud")}">${I.speak}</button>
    <button data-act="rate" data-run="${esc(t.version || t.run)}" data-to="${t.rating === 1 ? 0 : 1}" class="${t.rating === 1 ? "on" : ""}" title="${L("好回答", "Good answer")}">${I.up}</button>
    <button data-act="rate" data-run="${esc(t.version || t.run)}" data-to="${t.rating === -1 ? 0 : -1}" class="${t.rating === -1 ? "on bad" : ""}" title="${L("不好的回答", "Bad answer")}">${I.down}</button>
    <button data-act="tonote" data-text="${esc(t.text)}" title="${L("存进计划", "Save to a plan")}">${typeof MI === "object" ? MI.note : "✎"}</button>
    ${vs.length > 1 ? `<button class="txt ${typeof sideOn === "function" && sideOn(t) ? "on" : ""}" data-act="sideby" data-run="${t.run}" title="${L("几个版本并排看", "Read the versions side by side")}">${L("并排", "Side by side")}</button>` : ""}
    <span class="sep"></span>
    <button class="txt" data-second="${t.run}" data-ckey="${esc(key)}" ${sb ? "disabled" : ""} title="${L("在当前窗口内开启双 Agent 分屏，分别回答并继续对话", "Compare two agents in this window and keep talking to both")}">${sb ? L("正在准备分屏…", "Opening…") : L("第二意见", "Second opinion")}</button>
    ${t.thread ? `${continueTaskButton(t)}
    <button type="button" class="txt" data-qa-reply="${esc(t.run)}" data-qa-version="${esc(t.version || t.run)}" title="${L("接着这条回答继续追问", "Follow up on this answer")}">${L("追问这条回答", "Follow up on this answer")}</button>` : `<button class="txt" data-cbranch="${t.run}" data-ckey="${esc(key)}" title="${L("从这个回答之后分出一段新对话", "Branch after this answer")}">${L("从这里继续", "Carry on here")}</button>`}</div>`;
}
function editBox(t) {
  return `<div class="editbox"><textarea id="editText">${esc(t.text)}</textarea><div class="row2"><span class="dimt" style="font-size:12px">${L("改过的问题会长成一条新分支，原来那段保留在旁边。", "The edited question grows a new branch; the original stays beside it.")}</span><span class="grow"></span>
    <button class="ghost" data-act="editcancel">${L("取消", "Cancel")}</button><button class="primary" data-act="editsend">${L("发送", "Send")}</button></div></div>`;
}
async function regen(run, key) {
  if (composerBusy()) return;
  let continueQueue = false;
  S.regenBusy = run; renderChat(); startLive((c) => c.includes(":regen:" + run), undefined, {conversationFilter:{contains:":regen:" + run}}); S.live.key = key;
  try { const r = await liveRequest(`/v1/users/${S.uid}/chats/regen`, { body: { run, agent: $("#chatAgent")?.value || "auto" } }); continueQueue = !r.error && r.ok !== false && !r.stopped; if (r.error && !r.text) toast(r.error); }
  catch (err) { toast(err.message); }
  finally { S.regenBusy = null; stopLive(); await loadChat(key); await drainFollowups(key, continueQueue); }
}
async function editSend() {
  if (composerBusy()) return;
  const e = S.editing; if (!e) return;
  const text = ($("#editText")?.value || "").trim(); if (!text) return;
  try {
    let key;
    if (e.prev) { const r = await api(`/v1/users/${S.uid}/chats/branch`, { body: { from: e.key, upto: e.prev } }); key = r.key; }
    else key = `chat:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
    if (composerBusy()) return;
    S.editing = null; S.lineView = null; S.imp = null; S.chat = key; S.chatTurns[key] = []; history.replaceState(null, "", qs());
    await loadChat(key); loadTimeline(); renderChat(); $("#chatText").value = text; await chatSend();
  } catch (err) { toast(err.message); }
}
let SPEAKING = null;
function speak(text, btn) {
  if (!window.speechSynthesis) { toast(L("这个浏览器不能朗读", "This browser cannot read aloud")); return; }
  if (SPEAKING) { speechSynthesis.cancel(); SPEAKING.classList.remove("on"); const was = SPEAKING; SPEAKING = null; if (was === btn) return; }
  const u = new SpeechSynthesisUtterance(text); u.lang = /[㐀-鿿]/.test(text) ? "zh-CN" : "en-US";
  u.onend = u.onerror = () => { btn.classList.remove("on"); if (SPEAKING === btn) SPEAKING = null; };
  SPEAKING = btn; btn.classList.add("on"); speechSynthesis.speak(u);
}

/* ------------------------------------------------ the composer: attachments, voice, "/" prompts, "@" agents, ↑ history */
S.att = []; S.sentHist = []; S.prompts = null;
const composeTools = () => `<button type="button" class="ghost ctool" data-act="attach" aria-label="${L('添加附件','Attach files')}" title="${L("添加附件：图片和文档，也可以粘贴或拖入", "Attach images and documents, or paste / drop them")}">${I.clip}</button>
  <button type="button" class="ghost ctool ${S.listening ? "on" : ""}" data-act="mic" aria-label="${L('语音输入','Voice input')}" aria-pressed="${!!S.listening}" title="${L("语音输入", "Voice input")}">${I.mic}</button>${typeof moreTools === "function" ? moreTools() : ""}`;
const attsHtml = () => (S.att.length ? `<div class="atts">${S.att.map((a, i) => `<span class="att">${a.type.startsWith("image/") ? `<img src="${a.data}" alt="">` : "📄"}<span>${esc(a.name)}</span><button data-act="unattach" data-i="${i}">×</button></span>`).join("")}</div>` : "");
function rerenderComposer() { const t = $("#chatText")?.value; if (S.view === "chats") renderChat(); const n = $("#chatText"); if (n && t != null) { n.value = t; autoGrow(n); } }
async function addFiles(list) {
  for (const f of [...(list || [])].slice(0, 6 - S.att.length)) {
    if (f.size > 20e6) { toast(L(`${f.name} 太大（超过 20 MB）`, `${f.name} is over 20 MB`)); continue; }
    const data = await new Promise((ok) => { const r = new FileReader(); r.onload = () => ok(r.result); r.readAsDataURL(f); });
    S.att.push({ name: f.name || "pasted.png", type: f.type || "application/octet-stream", data, size: f.size });
  }
  rerenderComposer();
}
function takeAtts() {                      // for the request: pictures and documents, then the composer is empty again
  const a = S.att; S.att = [];
  return { images: a.filter((x) => x.type.startsWith("image/")).map((x) => ({ name: x.name, data: x.data })),
           files: a.filter((x) => !x.type.startsWith("image/")).map((x) => ({ name: x.name, data: x.data })) };
}
let REC = null;
function mic() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) { toast(L("这个浏览器不支持语音输入（Chrome、Safari 可以）", "Voice input needs Chrome or Safari")); return; }
  if (REC) { REC.stop(); return; }
  const box = $("#chatText") || $("#tnText"); if (!box) return;
  const base = box.value ? box.value + " " : "";
  REC = new SR(); REC.lang = EN ? "en-US" : "zh-CN"; REC.interimResults = true; REC.continuous = true;
  REC.onresult = (e) => { let s = ""; for (const r of e.results) s += r[0].transcript; const b = $("#chatText") || $("#tnText"); if (b) { b.value = base + s; autoGrow(b); } };
  REC.onend = () => { REC = null; S.listening = false; document.querySelectorAll('[data-act="mic"]').forEach((b) => b.classList.remove("on")); };
  REC.onerror = (e) => { toast(L("语音输入出错：", "Voice input: ") + (e.error || "")); };
  S.listening = true; document.querySelectorAll('[data-act="mic"]').forEach((b) => b.classList.add("on")); REC.start();
}
async function prompts() { if (S.prompts == null) S.prompts = await api(`/v1/users/${S.uid}/prompts`).catch(() => []); return S.prompts; }
let POP = null;                            // the "/" or "@" list above the composer: {box, kind, items, i, start}
function closePop() { if (!POP) return; document.querySelector(".cpop")?.remove(); POP = null; }
async function suggest(box) {
  const generation = box._suggestGeneration = (box._suggestGeneration || 0) + 1;
  if (box._pgaComposing) { closePop(); return; }
  const v = box.value, pos = box.selectionStart, before = v.slice(0, pos);
  let m = before.match(/(^|\s)@([\w.\-一-鿿]*)$/), items, kind;
  if (m) { kind = "@"; const q = m[2].toLowerCase(); items = S.agents.filter((a) => a.name.toLowerCase().includes(q) || agentLabel(a.name).toLowerCase().includes(q)).map((a) => ({ id: a.name, label: agentLabel(a.name), sub: a.role || "" })); }
  else if ((m = before.match(/^\/([\w\-一-鿿]*)$/))) { kind = "/"; const q = m[1].toLowerCase(), ps = await prompts();
    items = ps.filter((p) => p.command.toLowerCase().includes(q) || p.title.toLowerCase().includes(q)).map((p) => ({ id: p.command, label: "/" + p.command, sub: p.title, text: p.text }));
    items.push({ id: "__manage", label: L("管理提示词库…", "Manage prompts…"), sub: L("新建、修改、删除", "add, edit, delete") }); }
  else if ((m = before.match(/(^|\s)#([\w\-一-鿿]*)$/))) { kind = "#"; const q = m[2].toLowerCase(), K = S.forest?.knowledge || [];
    items = K.filter((k) => (k.title || "").toLowerCase().includes(q)).slice(0, 30).map((k) => ({ id: k.id, label: k.title, sub: sysName(k) + (k.chars ? ` · ${kfmt(k.chars)} ${L("字", "chars")}` : "") }));
    items.push({ id: "__upload", label: L("上传一份文档…", "Upload a document…"), sub: L("读成文字存进知识库，并在这次对话里引用", "kept in the knowledge base and cited here") },
      { id: "__web", label: L("网页…", "A web page…"), sub: L("抓下网页的文字存进知识库，并在这次对话里引用", "fetch a page into the knowledge base and cite it here") }); }
  if (box._suggestGeneration !== generation || box._pgaComposing || box.value !== v || box.selectionStart !== pos || !box.isConnected) return;
  if (!kind) { closePop(); return; }
  POP = { box, kind, items, i: 0, start: pos - m[0].length + (m[1] && kind !== "/" ? m[1].length : 0) };
  drawPop();
}
function drawPop() {
  document.querySelector(".cpop")?.remove(); if (!POP || !POP.items.length) { POP = null; return; }
  const el = document.createElement("div"); el.className = "cpop";
  el.innerHTML = `<div class="ph">${POP.kind === "@" ? L("交给哪个 agent", "Which agent") : POP.kind === "#" ? L("引用知识（只把相关段落给 agent）", "Cite knowledge (only matching passages go)") : L("提示词", "Prompts")}<span>↑↓ · Enter</span></div>` + POP.items.map((x, i) => `<div class="pi ${i === POP.i ? "on" : ""}" data-pi="${i}"><b>${esc(x.label)}</b><span>${esc(x.sub || "")}</span></div>`).join("");
  const r = POP.box.getBoundingClientRect(); el.style.left = r.left + "px"; el.style.bottom = innerHeight - r.top + 6 + "px"; el.style.width = Math.min(460, r.width) + "px";
  document.body.appendChild(el);
}
function choosePop(i) {
  const p = POP; if (!p) return; const x = p.items[i]; closePop(); if (!x) return;
  if (x.id === "__manage") { managePrompts(); return; }
  const v = p.box.value, pos = p.box.selectionStart;
  if (p.kind === "#") {
    p.box.value = v.slice(0, p.start) + v.slice(pos); p.box.focus();
    if (x.id === "__upload") { uploadDoc(p.box.id === "tnText"); return; }
    if (x.id === "__web") { addWebPage(p.box.id === "tnText"); return; }
    citeRef(x.id, p.box.id === "tnText"); return;
  }
  if (p.kind === "@") {
    const sel = $("#chatAgent") || $("#tnAgent"); if (sel) { sel.value = x.id; sel.dispatchEvent(new Event("change", { bubbles: true })); }
    p.box.value = v.slice(0, p.start) + v.slice(pos); toast(L(`这条交给 ${x.label}`, `This goes to ${x.label}`));
  } else { p.box.value = x.text + v.slice(pos); }
  p.box.focus(); autoGrow(p.box);
}
async function managePrompts() {
  const ps = await prompts();
  const row = (p, i) => `<div class="prow" data-pr="${i}"><input type="text" class="pc" value="${esc(p.command)}" placeholder="${L("命令，如 总结", "command, e.g. summarize")}"><input type="text" class="pt" value="${esc(p.title)}" placeholder="${L("说明", "title")}">
    <textarea class="px" placeholder="${L("提示词内容", "The prompt")}">${esc(p.text)}</textarea><button class="ghost sm" data-act="pdel" data-i="${i}">${L("删除", "Delete")}</button></div>`;
  modal(`<h2>${L("提示词库", "Prompt library")}</h2><div class="muted" style="margin-bottom:12px">${L("在输入框开头打 / 就能选一条，选中后会把它填进输入框。", "Type / at the start of the composer to pick one; it fills the composer.")}</div>
    <div id="plist">${(ps.length ? ps : [{ command: "", title: "", text: "" }]).map(row).join("")}</div>
    <div class="form" style="border:0;background:none;padding:0"><div class="row"><button class="ghost" data-act="padd">${L("＋ 新的一条", "+ New prompt")}</button><span class="grow"></span><button class="ghost" data-closemodal="1">${L("取消", "Cancel")}</button><button class="primary" data-act="psave">${L("保存", "Save")}</button></div></div>`);
}
function readPrompts() { return [...document.querySelectorAll("#plist .prow")].map((r) => ({ command: r.querySelector(".pc").value.trim(), title: r.querySelector(".pt").value.trim(), text: r.querySelector(".px").value })); }

/* ------------------------------------------------ knowledge: upload a document, cite it with # */
function citeRef(id, tree) {
  const list = tree ? S.contRefs : S.chatRefs; if (!list.includes(id)) list.push(id);
  const k = (S.forest?.knowledge || []).find((x) => x.id === id); toast(L(`这次对话引用「${k?.title || ""}」`, `This conversation cites “${k?.title || ""}”`));
  const t = (tree ? $("#tnText") : $("#chatText"))?.value; if (tree) renderCont(); else renderChat();
  const n = tree ? $("#tnText") : $("#chatText"); if (n && t != null) { n.value = t; autoGrow(n); n.focus(); }
}
function uploadDoc(cite = null, onUploaded = null, notify = toast) {
  const i = document.createElement("input"); i.type = "file"; i.multiple = true;
  i.accept = ".pdf,.docx,.doc,.rtf,.odt,.xlsx,.pptx,.txt,.md,.markdown,.csv,.tsv,.json,.yaml,.yml,.html,.htm,.tex,.py,.js,.ts,.java,.c,.cpp,.go,.rs,.sql,.log";
  i.onchange = async () => {
    for (const f of i.files) {
      if (f.size > 30e6) { notify(L(`${f.name} 超过 30 MB`, `${f.name} is over 30 MB`)); continue; }
      notify(L(`正在读 ${f.name}…`, `Reading ${f.name}…`));
      try {
        const data = await new Promise((ok, fail) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = () => fail(r.error); r.readAsDataURL(f); });
        const r = await api(`/v1/users/${S.uid}/knowledge/upload`, { body: { name: f.name, data } });
        notify(L(`「${r.title}」进了知识库：${kfmt(r.chars)} 字，${r.passages} 段`, `“${r.title}” is in the knowledge base: ${kfmt(r.chars)} chars, ${r.passages} passages`));
        S.forest = null;
        await loadForest();
        if (cite !== null) citeRef(r.id, cite);
        onUploaded?.(S.forest);
      } catch (err) { notify(err.message); }
    }
  };
  i.click();
}
async function editFact(body) { try { await api(`/v1/bodies/${body.id}/facts`, { method: "PUT", body }); S.forest = null; loadForest(); showDoc(body.id); } catch (err) { toast(err.message); } }
async function sysPrompt(key) {
  const cur = S.chatSys?.[key] ?? (await api(`/v1/users/${S.uid}/chat-system?key=${encodeURIComponent(key)}`).catch(() => ({ text: "" }))).text;
  modal(`<h2>${L("这段对话的设定", "Instructions for this conversation")}</h2><div class="muted" style="margin-bottom:10px">${L("比如「用英文回答」「你是严格的审稿人」「回答控制在三句话以内」。这段对话里每个 agent 都会读到；开新会话时生效。", "E.g. “answer in English”, “you are a strict reviewer”, “three sentences at most”. Every agent in this conversation reads them, from its next session.")}</div>
    <textarea id="sysText" style="width:100%;min-height:140px;background:var(--raised);border:1px solid var(--line-2);border-radius:10px;padding:10px 12px;color:var(--text)">${esc(cur || "")}</textarea>
    <div class="form" style="border:0;background:none;padding:0"><div class="row"><button class="ghost" data-closemodal="1">${L("取消", "Cancel")}</button><button class="primary" data-act="syssave" data-key="${esc(key)}">${L("保存", "Save")}</button></div></div>`);
  $("#sysText").focus();
}

/* ------------------------------------------------ search, rename, export */
function searchBox() {
  modal(`<input type="text" id="sq" class="sq" placeholder="${L("搜索你说过的话、agent 的回答、导入的对话…", "Search what you said, the answers, imported conversations…")}" autocomplete="off"><div id="sres" class="sres"><div class="dimt">${L("至少两个字", "Two characters at least")}</div></div>`);
  document.querySelector(".modal .box").classList.add("search"); $("#sq").focus();
}
let SQT = null;
async function runSearch(q) {
  const box = $("#sres"); if (!box) return;
  if (q.trim().length < 2) { box.innerHTML = `<div class="dimt">${L("至少两个字", "Two characters at least")}</div>`; return; }
  const xs = await api(`/v1/users/${S.uid}/chats-search?q=${encodeURIComponent(q)}`).catch(() => []);
  const hl = (s) => esc(s).replace(new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi"), (m) => `<mark>${m}</mark>`);
  box.innerHTML = xs.length ? xs.map((x, i) => `<div class="sr ${i === 0 ? "on" : ""}" data-sopen="${esc(x.key)}" data-cid="${esc(x.cid || "")}"><div class="st"><b>${hl(x.title || "")}</b><span>${esc(x.kind === "import" ? x.agent : "PGA · " + (x.agent || ""))} · ${esc(ago(x.at))}</span></div><div class="ss">${hl(x.snippet || "")}</div></div>`).join("")
    : `<div class="dimt">${L("没找到", "Nothing found")}</div>`;
}
function openFound(key, cid) {
  document.querySelector(".modal")?.remove();
  if (S.view !== "chats") show("chats");
  S.lineView = null; S.treeItem = null;
  if (cid) { const x = (S.tl?.sessions || []).find((y) => y.item === key); S.chat = null; S.imp = { cid, key, line: x?.line || key }; renderChat(); loadImported(cid); return; }
  S.imp = null; S.chat = key; S.tlSel = key; history.replaceState(null, "", qs()); renderTimeline(); renderChat(); loadChat(key);
}
function editChatTitle(current, category = false) {
  return new Promise(resolve => {
    const dialog = document.createElement("dialog");
    dialog.className = "title-editor";
    const label = category ? L("分区名称", "Section name") : L("对话标题", "Conversation title");
    dialog.setAttribute("aria-label", label);
    dialog.innerHTML = `<form method="dialog" class="form"><label>${label}<input type="text" name="title" maxlength="${category ? 60 : 80}"></label>
      <p>${category ? L("保存后，整个分区将使用新名称。", "Saving renames the entire section.") : L("留空可恢复自动标题。", "Leave empty for an automatic title.")}</p>
      <div class="row"><button value="save" class="primary">${L("保存", "Save")}</button>
      <button value="cancel">${L("取消", "Cancel")}</button></div></form>`;
    const input = dialog.querySelector("input");
    input.value = current;
    dialog.addEventListener("close", () => {
      dialog.remove();
      resolve(dialog.returnValue === "save" ? input.value : null);
    }, {once: true});
    document.body.append(dialog);
    dialog.showModal();
    input.focus();
    input.select();
  });
}
async function renameChat(key, shownTitle) {
  if (typeof isQaFeed === "function" && isQaFeed(key)) return;
  const project = window.pmProjectFor?.(key);
  if (project) {
    if (project === PJN) return toast(L("默认分区保留此名称", "The default section has a fixed name"));
    const name = (await editChatTitle(project, true))?.trim();
    if (!name || name === project) return;
    try { await pjRename(project, name); toast(L("分区已改名", "Section renamed")); }
    catch (err) { toast(err.message); }
    return;
  }
  const cur = shownTitle || (S.allChats || []).find((c) => c.key === key)?.title || "";
  const t = await editChatTitle(cur);
  if (t === null) return;
  try {
    const saved = await api(`/v1/users/${S.uid}/chats/title`, { method: "PUT", body: { key, title: t } });
    (S.chatTitles ||= {})[key] = saved.title;
    toast(L("改好了", "Renamed"));
    await loadChats();
    await loadTimeline();
    if (S.view === "stage") stRender();
    if (S.view === "chats") renderChat();
  } catch (err) { toast(err.message); }
}
function exportChat(fmt) {
  const key = S.chat, turns = S.lineView ? [] : S.chatTurns[key] || [];
  let items = turns.map((t) => ({ role: t.role === "user" ? "user" : "assistant", agent: t.agent || "", text: t.text || "", at: t.at || "" }));
  let title = (S.allChats || []).find((c) => c.key === key)?.title || key || "PGA";
  if (S.lineView) { const d = S.lineD?.[S.lineView]; title = S.tl?.lines?.[S.lineView]?.title || title;
    items = lineEntries(d).filter((e) => e.turn || e.conv).map((e) => e.turn ? { role: e.turn.role === "user" ? "user" : "assistant", agent: e.turn.agent || "", text: e.turn.text || "", at: e.at, from: e.x.title }
      : { role: e.conv.who === "user" ? "user" : "assistant", agent: e.agent || "", text: e.conv.text, at: e.at, from: e.x.title }); }
  if (!items.length) { toast(L("这里没有可以导出的对话", "Nothing to export here")); return; }
  const body = fmt === "json" ? JSON.stringify({ title, exported_at: new Date().toISOString(), messages: items }, null, 2)
    : `# ${title}\n\n` + items.map((x) => `### ${x.role === "user" ? L("你", "You") : x.agent || "AI"}${x.at ? ` · ${when(x.at)}` : ""}${x.from ? ` · ${x.from}` : ""}\n\n${x.text}\n`).join("\n");
  const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([body], { type: fmt === "json" ? "application/json" : "text/markdown" }));
  a.download = `${title.replace(/[\\/:*?"<>|\s]+/g, "_").slice(0, 60) || "chat"}.${fmt === "json" ? "json" : "md"}`; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

/* ------------------------------------------------ keyboard shortcuts */
const MOD = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl";
const KEYS = [[`${MOD} ⇧ O`, L("新对话", "New chat")], [MOD === "⌘" ? "⌘S / Ctrl+S" : "Ctrl+S", L("搜索所有对话", "Search everything")], ["⇧ Esc", L("回到输入框", "Focus the composer")],
  ["Ctrl+P", L("台面：显示或隐藏已固定的页面", "Stage: show or hide pinned pages")],
  ["Ctrl K", L("固定或取消固定当前页面", "Pin or unpin the current page")],
  ["Ctrl ⇧", L("进入或离开当前对话输入框", "Enter or leave the current chat input")],
  [`${MOD} ⇧ S`, L("收起 / 展开左栏", "Toggle the sidebar")], [`${MOD} /`, L("这张快捷键表", "These shortcuts")], ["Esc", L("关闭弹窗或退出输入模式", "Close a dialog or leave the composer")], [`${MOD} Esc`, L("停止正在写的回答", "Stop the answer being written")],
  [`${MOD} ⇧ ;`, L("复制最后一个代码块", "Copy the last code block")], ["Enter / ⇧ Enter", L("发送 / 换行", "Send / new line")], ["/", L("（输入框开头）提示词库", "(at the start) prompt library")],
  ["↑ / ↓", L("台面：回退 / 前进；已在末尾时，↓ 打开最近完成的对话", "Stage: back / forward. At the end, ↓ opens the latest finished chat")],
  ["@", L("交给某个 agent", "Hand it to an agent")], ["↑", L("（输入框为空时）上一条你发的话", "(empty composer) your last message")]];
function showKeys() { modal(`<h2>${L("快捷键", "Keyboard shortcuts")}</h2><div class="keys">${KEYS.map(([k, d]) => `<div><kbd>${esc(k)}</kbd><span>${esc(d)}</span></div>`).join("")}</div>`); }

/* ------------------------------------------------ events of this module */
document.addEventListener("click", async (e) => {
  const pi = e.target.closest("[data-pi]"); if (pi) { choosePop(Number(pi.dataset.pi)); return; }
  if (!e.target.closest(".cpop")) closePop();
  const so = e.target.closest("[data-sopen]"); if (so) { openFound(so.dataset.sopen, so.dataset.cid); return; }
  const fd = e.target.closest("[data-fdel]"); if (fd) { const [dim, list, i] = fd.dataset.fdel.split("|"); editFact({ id: fd.dataset.body, dim, remove: { list, i: Number(i) } }); return; }
  const fs = e.target.closest("[data-fsum]"); if (fs) { const t = prompt(L("用你自己的话写这一维：", "This dimension in your own words:"), fs.textContent.startsWith("（") ? "" : fs.textContent); if (t !== null) editFact({ id: fs.dataset.body, dim: fs.dataset.fsum, summary: t }); return; }
  const b = e.target.closest("[data-act]"); if (!b) return;
  const a = b.dataset.act;
  if (a === "copy") copyText(b.dataset.text || "", b);
  else if (a === "copycode") { const code = b.closest("pre")?.querySelector("code"); copyText(code?.textContent || "", b, code); }
  else if (a === "preview") preview(b.closest("pre")?.querySelector("code")?.textContent || "");
  else if (a === "regen") regen(b.dataset.run, b.dataset.key);
  else if (a === "ver") { try { await api(`/v1/users/${S.uid}/chats/pick`, { body: { run: b.dataset.run, version: b.dataset.v } }); await loadChat(S.chat || S.lineTarget); } catch (err) { toast(err.message); } }
  else if (a === "rate") { try { await api(`/v1/users/${S.uid}/chats/rate`, { body: { run: b.dataset.run, rating: Number(b.dataset.to) } }); await loadChat(S.chat || S.lineTarget); } catch (err) { toast(err.message); } }
  else if (a === "speak") speak(b.dataset.text || "", b);
  else if (a === "edit") { S.editing = { run: b.dataset.run, key: b.dataset.key, prev: b.dataset.prev }; renderChat(); const t = $("#editText"); if (t) { t.focus(); t.setSelectionRange(t.value.length, t.value.length); } }
  else if (a === "editcancel") { S.editing = null; renderChat(); }
  else if (a === "editsend") editSend();
  else if (a === "attach") { const i = document.createElement("input"); i.type = "file"; i.multiple = true; i.onchange = () => addFiles(i.files); i.click(); }
  else if (a === "unattach") { S.att.splice(Number(b.dataset.i), 1); rerenderComposer(); }
  else if (a === "mic") mic();
  else if (a === "padd") { const ps = readPrompts(); ps.push({ command: "", title: "", text: "" }); S.prompts = ps; managePrompts(); }
  else if (a === "pdel") { const ps = readPrompts(); ps.splice(Number(b.dataset.i), 1); S.prompts = ps; managePrompts(); }
  else if (a === "psave") { try { S.prompts = await api(`/v1/users/${S.uid}/prompts`, { method: "PUT", body: { prompts: readPrompts() } }); document.querySelector(".modal")?.remove(); toast(L("提示词库已保存", "Prompts saved")); } catch (err) { toast(err.message); } }
  else if (a === "rename") renameChat(b.dataset.key);
  else if (a === "export") { const m = b.nextElementSibling; if (m) m.hidden = !m.hidden; }
  else if (a === "exportmd") { b.closest(".expmenu")?.setAttribute("hidden", ""); exportChat("md"); }
  else if (a === "exportjson") { b.closest(".expmenu")?.setAttribute("hidden", ""); exportChat("json"); }
  else if (a === "search") searchBox();
  else if (a === "upload") uploadDoc(null);
  else if (a === "sysp") sysPrompt(b.dataset.key);
  else if (a === "syssave") { try { const r = await api(`/v1/users/${S.uid}/chat-system`, { method: "PUT", body: { key: b.dataset.key, text: $("#sysText").value } });
      S.chatSys = { ...(S.chatSys || {}), [b.dataset.key]: r.text }; document.querySelector(".modal")?.remove(); toast(r.text ? L("设定已保存", "Instructions saved") : L("设定已清空", "Instructions cleared")); renderChat(); } catch (err) { toast(err.message); } }
  else if (a === "keys") showKeys();
});
// Mark input in capture phase, including manager drafts, the detached composer
// and preview replies. Sibling documents share the same rendering thread.
function markComposerInput(e) {
  const t = e.target;
  if (!(t.matches?.('textarea, input:not([type]), input[type="text"], input[type="search"]') || t.isContentEditable)) return;
  const host = liveInputHost();
  if (e.type === 'compositionstart') host.pgaComposingInput = t;
  if ((e.type === 'compositionend' || e.type === 'focusout') && host.pgaComposingInput === t) host.pgaComposingInput = null;
  host.pgaTypingUntil = Date.now() + 300;
}
for (const type of ['focusin', 'keydown', 'beforeinput', 'input', 'compositionstart', 'compositionend', 'focusout'])
  document.addEventListener(type, markComposerInput, true);
window.addEventListener('pagehide', () => {
  const host = liveInputHost();
  if (host.pgaComposingInput?.ownerDocument === document) host.pgaComposingInput = null;
});
// IME owns the composer while the user is choosing a character. Avoid layout
// resets and suggestion rebuilds until the committed text is available.
for (const type of ["compositionstart", "compositionend"]) document.addEventListener(type, e => {
  const t = e.target;
  if (t.id !== "chatText" && t.id !== "tnText") return;
  t._pgaComposing = type === "compositionstart";
  t._suggestGeneration = (t._suggestGeneration || 0) + 1;
  if (t._pgaComposing) closePop();
  else { autoGrowSoon(t); suggest(t); }
});
document.addEventListener("input", (e) => {
  if (e.target.id === "chatText" || e.target.id === "tnText") {
    suggest(e.target);
  }
  if (e.target.id === "sq") { clearTimeout(SQT); SQT = setTimeout(() => runSearch(e.target.value), 220); }
});
document.addEventListener("paste", (e) => {
  if (!["chatText", "editText"].includes(e.target.id)) return;
  if (e.clipboardData?.getData('text/plain')) return;
  const fs = [...(e.clipboardData?.files || [])]; if (fs.length) { e.preventDefault(); addFiles(fs); }
});
document.addEventListener("dragover", (e) => { if (S.view === "chats" && [...(e.dataTransfer?.types || [])].includes("Files")) { e.preventDefault(); document.body.classList.add("dropping"); } });
document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) document.body.classList.remove("dropping"); });
document.addEventListener("drop", (e) => { if (S.view !== "chats" || !e.dataTransfer?.files?.length) return; e.preventDefault(); document.body.classList.remove("dropping"); addFiles(e.dataTransfer.files); });
/* captured before app-events.js sees the key: the "/" "@" list takes Enter, ↑ brings back your last message, the shortcuts */
document.addEventListener("keydown", (e) => {
  if (e.isComposing || e.keyCode === 229) return;
  const mod = e.metaKey || e.ctrlKey, k = e.key.toLowerCase(), box = e.target.id === "chatText" || e.target.id === "tnText" ? e.target : null;
  if (POP && box) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); e.stopImmediatePropagation(); POP.i = (POP.i + (e.key === "ArrowDown" ? 1 : POP.items.length - 1)) % POP.items.length; drawPop(); return; }
    if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); e.stopImmediatePropagation(); choosePop(POP.i); return; }
    if (e.key === "Escape") { e.preventDefault(); e.stopImmediatePropagation(); closePop(); return; }
  }
  if (e.target.id === "sq") {
    const rs = [...document.querySelectorAll(".sres .sr")], i = rs.findIndex((r) => r.classList.contains("on"));
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && rs.length) { e.preventDefault(); rs[i]?.classList.remove("on"); const n = rs[(i + (e.key === "ArrowDown" ? 1 : rs.length - 1)) % rs.length]; n.classList.add("on"); n.scrollIntoView({ block: "nearest" }); return; }
    if (e.key === "Enter" && rs[Math.max(0, i)]) { e.preventDefault(); const r = rs[Math.max(0, i)]; openFound(r.dataset.sopen, r.dataset.cid); return; }
  }
  if (e.target.dataset?.fadd && e.key === "Enter" && e.target.value.trim()) { e.preventDefault(); editFact({ id: e.target.dataset.body, dim: e.target.dataset.fadd, add: e.target.value.trim() }); return; }
  if (e.target.id === "editText" && e.key === "Enter" && !e.shiftKey) { e.preventDefault(); e.stopImmediatePropagation(); editSend(); return; }
  if (box && e.key === "ArrowUp" && !box.value && S.sentHist.length) { e.preventDefault(); e.stopImmediatePropagation(); box.value = S.sentHist[S.sentHist.length - 1]; autoGrow(box); return; }
  if (mod && e.shiftKey && k === "o") { e.preventDefault(); show("chats"); $("#newChat")?.click(); setTimeout(() => $("#chatText")?.focus(), 60); return; }
  if (k === "s" && mod && !(e.ctrlKey && e.metaKey) && !e.shiftKey && !e.altKey && !e.defaultPrevented) {
    if (document.activeElement?.closest?.("#pgaFilePanel")) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    if (!e.repeat && !$("#sq")) searchBox();
    return;
  }
  if (mod && e.shiftKey && k === "s") { e.preventDefault(); setMini(!S.mini); return; }
  if (mod && (k === "/" || e.code === "Slash")) { e.preventDefault(); showKeys(); return; }
  if (mod && e.shiftKey && (k === ";" || e.code === "Semicolon")) { e.preventDefault(); const cs = document.querySelectorAll("#cdlgIn pre code, #dlgIn pre code"); if (cs.length) copyText(cs[cs.length - 1].textContent); return; }
  if (e.shiftKey && e.key === "Escape") { e.preventDefault(); ($("#chatText") || $("#tnText"))?.focus(); return; }
  if (mod && e.key === "Escape" && !document.querySelector(".modal") && S.live?.run && !S.live.run.finished) { e.preventDefault(); e.stopImmediatePropagation(); requestLiveStop(S.live.run.id); }
}, true);
