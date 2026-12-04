/* PGA app · 备忘 (memos): ＋ 新备忘 at the top right adds a page to the stage — full height, beside the conversations.
   - A memo is a Markdown file (pga/memos.py), written as one sheet of text: blank lines are just blank lines. The dot on the
     right (or ⌘↵) opens a conversation from the paragraph the cursor is in.
   - Type @ (or ＠) inline after any task to bind an open stage page, conversation, or category manager — the bound target
     automatically gets a stage position mark (1–5) and turns into a clickable chip showing its live mark badge & status.
   - Type [] or - [ ] (or press ⌘⇧↵ / click ☑) to turn any line into an interactive task checkbox, stored as standard Markdown.
   - Paste a picture (⌘V) or drop one in: it becomes its own paragraph.
   - ⌘C on a conversation (hover it in the list, or focus its window) or a document copies a reference to it; paste in another chat or memo
     turns that into a link you can click to open it again. (The reference is also plain text: pga://<kind>/<key>.)
   The page is a node of the stage (app-stage.js, n.memo); closing it keeps the memo. Embedded windows only contribute the ⌘C part. */

const MM = { wins: [], data: new Map(), z: 70, hover: null, pop: null, dismissedAt: null, ragCache: new Map(), ragReq: 0, ragTimer: null, ragAbort: null };
const MM_EMBED = document.documentElement.classList.contains("embed") || window.parent !== window;
const mmStore = { get: (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } }, set: (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} } };
const MM_ICON = { conv: "💬", mgr: "◎", file: "▤", knowledge: "📚", memo: "📝", pad: "📋", doc: "📚" };
const MM_REF_RE = /\[\[ref:(\w+):([^|\]]+)\|([^\]]*)\]\]/g;
const MM_CHK_LINE_RE = /^([ \t]*)- \[([ xX])\] /;
const mmImg = (name) => `/v1/users/${S.uid}/memo-images/${name}`;
const mmCleanTitle = (t) => String(t || "").replace(/[|\]\r\n]/g, " ").replace(/\s+/g, " ").trim().slice(0, 80);

function mmStageHost() {
  try {
    if (typeof ST !== "undefined" && ST?.nodes && window.top === window) return window;
    if (window.top && window.top !== window && window.top.ST?.nodes) return window.top;
    if (window.parent && window.parent !== window && window.parent.ST?.nodes) return window.parent;
  } catch {}
  return window;
}

function memoBtns() {
  if (MM_EMBED) return "";
  return `<button class="sm" data-memo="new">＋ ${L("新备忘", "New memo")}</button><button class="sm ghost" data-memo="list" title="${L("所有备忘", "All memos")}">📝</button><button class="sm ghost" data-nettest title="${L("网络测试：看看这台电脑现在能不能连上 Claude、OpenAI、GitHub 等", "Network test: can this machine reach Claude, OpenAI, GitHub…")}">🌐</button>`;
}

/* ------------------------------------------------ text <-> paragraphs & inline tokens */
function mmParse(text) {
  const out = [];
  for (const p of String(text || "").split(/\n[ \t]*\n\s*/)) {
    const t = p.replace(/^\s+|\s+$/g, ""); if (!t) continue;
    let m;
    if ((m = t.match(/^!\[\]\(img\/([\w.]+)\)$/))) out.push({ t: "img", v: m[1] });
    else if ((m = t.match(/^\[\[ref:(\w+):([^|\]]+)\|([^\]]*)\]\]$/))) out.push({ t: "ref", kind: m[1], key: m[2], title: m[3] });
    else if (out.length && out[out.length - 1].t === "text") out[out.length - 1].v += "\n\n" + t;   // paragraphs of text stay one sheet
    else out.push({ t: "text", v: t });
  }
  return out.length ? out : [{ t: "text", v: "" }];
}
function mmText(blocks) {
  return blocks.map((b) => b.t === "img" ? `![](img/${b.v})` : b.t === "ref" ? `[[ref:${b.kind}:${b.key}|${b.title}]]` : b.v.replace(/^\s+|\s+$/g, "")).filter(Boolean).join("\n\n") + "\n";
}
const mmHash = (s) => { let h = 5381; for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0; return (h >>> 0).toString(36); };
const mmSentKey = (w, b) => w.id + ":" + mmHash(b.t === "ref" ? b.kind + b.key : b.v);

function mmDecodeRef(kind, key, title) {
  if (kind === "mgr") {
    let project = key;
    try { project = decodeURIComponent(key); } catch {}
    return { kind, key, project, title: title || `${project} · ${L("管理员", "Manager")}` };
  }
  if (kind === "file") {
    const web = key.startsWith("web:");
    let path = web ? key.slice(4) : key;
    try { path = decodeURIComponent(path); } catch {}
    return { kind, key, path, web, file: { path, web }, title: title || path.split("/").pop() || path };
  }
  return { kind, key, title: title || key };
}

function mmEncodeFileKey(file) {
  if (!file?.path) return "";
  return (file.web ? "web:" : "") + encodeURIComponent(file.path);
}

function mmStripPlain(text) {
  return String(text || "")
    .replace(MM_REF_RE, (_, _k, _key, title) => title || "")
    .replace(/^[ \t]*- \[[ xX]\] /gm, "")
    .trim();
}

function mmMentionHtml(kind, key, title) {
  const icon = MM_ICON[kind] || "🔗";
  const safeTitle = mmCleanTitle(title || key);
  return `<span class="mmention" contenteditable="false" data-kind="${esc(kind)}" data-key="${esc(key)}" data-title="${esc(safeTitle)}" title="${esc(safeTitle)}"><span class="mmention-mark" hidden></span><span class="mmention-ico" aria-hidden="true">${icon}</span><span class="mmention-t">${esc(safeTitle)}</span><span class="mmention-st" hidden></span><span role="button" class="mmention-x" data-mmention-del tabindex="-1" title="${L("解除绑定", "Remove binding")}" aria-label="${L("解除绑定", "Remove binding")}">×</span></span>`;
}

function mmChkHtml(checked) {
  const on = checked ? "1" : "0";
  return `<span class="mchk" contenteditable="false" data-mchk="${on}" role="checkbox" aria-checked="${checked ? "true" : "false"}" title="${L("点击切换完成状态", "Click to toggle done")}"></span>`;
}

function mmRenderInline(line) {
  let out = "", last = 0, m;
  MM_REF_RE.lastIndex = 0;
  while ((m = MM_REF_RE.exec(line))) {
    if (m.index > last) out += esc(line.slice(last, m.index));
    out += mmMentionHtml(m[1], m[2], m[3]);
    last = m.index + m[0].length;
  }
  if (last < line.length) out += esc(line.slice(last));
  return out;
}

function mmRenderEditableHtml(text) {
  const raw = String(text || "");
  if (!raw) return "";
  return raw.split("\n").map((line) => {
    const cm = line.match(MM_CHK_LINE_RE);
    if (cm) return esc(cm[1]) + mmChkHtml(cm[2].toLowerCase() === "x") + mmRenderInline(line.slice(cm[0].length));
    return mmRenderInline(line);
  }).join("\n");
}

function mmReadEditable(el) {
  if (!el) return "";
  const walk = (node) => {
    let out = "";
    const kids = node.childNodes || [];
    for (let idx = 0; idx < kids.length; idx++) {
      const c = kids[idx];
      if (c.nodeType === 3) {
        out += (c.nodeValue || "").replace(/\u200B/g, "");
      } else if (c.nodeType === 1) {
        const tag = (c.tagName || "").toUpperCase();
        if (c.classList?.contains("mchk")) {
          out += c.dataset.mchk === "1" ? "- [x] " : "- [ ] ";
        } else if (c.classList?.contains("mmention")) {
          out += `[[ref:${c.dataset.kind}:${c.dataset.key}|${c.dataset.title || c.dataset.key}]]`;
        } else if (tag === "BR") {
          if (c.dataset?.mmSentinel === "1") continue;
          const isLast = idx === kids.length - 1;
          // Ignore a lone browser-inserted trailing <br> in an empty block or right after '\n'.
          if (isLast && (out === "" || out.endsWith("\n"))) continue;
          out += "\n";
        } else if (tag === "DIV" || tag === "P") {
          if (out && !out.endsWith("\n")) out += "\n";
          const inner = walk(c);
          out += inner;
          if (idx < kids.length - 1 && (!inner || !out.endsWith("\n"))) out += "\n";
        } else {
          out += walk(c);
        }
      }
    }
    return out;
  };
  return walk(el).replace(/\r\n?/g, "\n");
}

function mmCaretOffset(el) {
  const sel = document.getSelection?.();
  if (!sel || !sel.rangeCount || !el.contains(sel.anchorNode)) return null;
  try {
    const r = document.createRange();
    r.selectNodeContents(el);
    r.setEnd(sel.anchorNode, sel.anchorOffset);
    const frag = r.cloneContents();
    return mmReadEditable(frag).length;
  } catch { return null; }
}

function mmPlaceCaretEnd(el) {
  if (!el) return;
  el.focus();
  const sel = document.getSelection?.();
  if (!sel) return;
  const r = document.createRange();
  r.selectNodeContents(el);
  r.collapse(false);
  sel.removeAllRanges();
  sel.addRange(r);
}

function mmPlaceCaretAtOffset(el, targetOffset) {
  if (!el) return;
  el.focus();
  if (targetOffset == null) { mmPlaceCaretEnd(el); return; }
  const sel = document.getSelection?.();
  if (!sel) return;
  let rem = Math.max(0, targetOffset);
  const place = (node) => {
    for (const c of node.childNodes) {
      if (c.nodeType === 3) {
        const len = (c.nodeValue || "").length;
        if (rem <= len) {
          const r = document.createRange();
          r.setStart(c, rem); r.collapse(true);
          sel.removeAllRanges(); sel.addRange(r);
          return true;
        }
        rem -= len;
      } else if (c.nodeType === 1) {
        if (c.classList?.contains("mchk") || c.classList?.contains("mmention")) {
          const tok = c.classList.contains("mchk")
            ? (c.dataset.mchk === "1" ? "- [x] " : "- [ ] ")
            : `[[ref:${c.dataset.kind}:${c.dataset.key}|${c.dataset.title || c.dataset.key}]]`;
          if (rem <= tok.length) {
            const r = document.createRange();
            if (rem === 0) r.setStartBefore(c); else r.setStartAfter(c);
            r.collapse(true);
            sel.removeAllRanges(); sel.addRange(r);
            return true;
          }
          rem -= tok.length;
        } else if (place(c)) {
          return true;
        }
      }
    }
    return false;
  };
  if (!place(el)) mmPlaceCaretEnd(el);
}

function mmEnsureSentinel(el) {
  el.querySelectorAll('br[data-mm-sentinel="1"]').forEach((br) => br.remove());
  const text = mmReadEditable(el);
  if (text.endsWith("\n")) {
    const br = document.createElement("br");
    br.dataset.mmSentinel = "1";
    el.appendChild(br);
  }
}

/* ------------------------------------------------ pages of the stage (a memo is a full-height page, like a conversation) */
const memoNodeTitle = (n) => "📝 " + ((n.planId && n.title) || MM.titles[n.memo] || L("备忘", "Memo"));
function memoWinHtml(n) {
  return `<div class="stwin stmemowin">${["e", "w", "n", "s", "ne", "nw", "se", "sw"].map((d) => `<i class="rz rz-${d}" data-rz="${d}"></i>`).join("")}
    <div class="stwh" data-stfocus="${n.id}"><b class="stwt">📝 <span class="memot">${n.planId ? esc(n.title) : L("备忘", "Memo")}</span></b><span class="memost"></span><span class="grow"></span>
      <button class="stb stwsb" data-stw="ws">●</button><button class="stb" data-stw="min" title="${L("缩成小页面", "Make it a small page")}">–</button><button class="stb" data-stw="max" title="${L("最大化（Esc 还原）", "Maximise (Esc restores)")}">▢</button><button class="stb" data-stw="close" title="${n.planId ? L("关闭计划页", "Close plan page") : L("关掉这一页（备忘已保存，可从 📝 再打开）", "Close the page (the memo is kept; reopen it from 📝)")}">×</button></div>
    <div class="memob"></div>
    <div class="memofoot" hidden></div></div>`;
}
MM.titles = {};
async function memoNew() {
  let r; try { r = await api(`/v1/users/${S.uid}/memos`, { method: "POST", body: {} }); } catch (e) { toast(e.message); return; }
  memoShow(r.id, true);
}
function memoShow(id, focus) {                                     // the memo's page on the stage: brought up, or added at the end of the row
  if (S.view !== "stage") show("stage");
  let n = ST.nodes.find((x) => x.memo === id);
  if (!n) { n = { id: "memo-" + id, type: "win", memo: id, ord: stWins().length, bw: 440 }; ST.nodes.push(n); stWins().forEach((o, k) => { o.ord = k; }); }
  n.mini = false; delete n.small; (ST.stageOpen ||= new Set()).add(n.id); ST.focus = n.id; stRender(); stSave(); stShow(n.id);
  if (focus) setTimeout(() => {
    const ed = n.el?.querySelector?.(".mtext") || document.querySelector(`.stnode[data-nid="${n.id}"] .mtext`);
    if (ed) mmPlaceCaretEnd(ed);
  }, 80);
}
async function memoMount(n, el) {
  if (n.planId) return mountStagePlan(n, el);
  if (n.memoSource) {
    const frame = document.createElement("iframe"); frame.style.cssText = "width:100%;height:100%;border:0;flex:1";
    frame.addEventListener("load", () => stHold(frame, n));
    frame.src = "/?" + new URLSearchParams({ embed: "1", memoWorkspace: n.memoSource, ...(typeof AS_UID !== "undefined" && AS_UID ? { as: AS_UID } : {}) });
    el.querySelector(".memofoot")?.remove();
    el.querySelector(".memob").replaceWith(frame); return;
  }                                  // the page was drawn: load the memo into it
  const id = n.memo;
  let w = MM.wins.find((x) => x.id === id);
  if (w) { w.el = el; memoBody(w); memoHead(w); return; }
  const t0 = setInterval(async () => {
    if (!S.uid) return; clearInterval(t0);
    let r; try { r = await api(`/v1/users/${S.uid}/memos/${id}`); } catch { toast(L("这个备忘找不到了，已拿掉它的页面", "That memo is gone; its page was removed")); ST.nodes = ST.nodes.filter((x) => x !== n); stRender(); stSave(); return; }
    if (MM.wins.find((x) => x.id === id)) return;
    w = { id, rev: r.rev, blocks: mmParse(r.text), el, saveT: null, dirty: false };
    MM.wins.push(w); memoBody(w); memoHead(w);
    el.addEventListener("keydown", (e) => { if (!(e.metaKey || e.ctrlKey)) e.stopPropagation(); });
    el.addEventListener("dragover", (e) => { if ([...(e.dataTransfer?.types || [])].includes("Files")) e.preventDefault(); });
    el.addEventListener("drop", (e) => { const fs = [...(e.dataTransfer?.files || [])].filter((f) => f.type.startsWith("image/")); if (!fs.length) return; e.preventDefault(); memoImages(w, fs, w.blocks.length - 1); });
  }, 150);
}
async function memoUnmount(id) { const w = MM.wins.find((x) => x.id === id); if (!w) return; await memoSave(w); MM.wins = MM.wins.filter((x) => x !== w); }
function memoTitle(w) {
  for (const b of w.blocks) {
    if (b.t === "ref") return mmCleanTitle(b.title || b.key).slice(0, 40);
    if (b.t === "text") {
      for (const line of (b.v || "").split("\n")) {
        const clean = mmStripPlain(line).replace(/^#+\s*/, "").trim();
        if (clean) return clean.slice(0, 40);
      }
    }
  }
  return "";
}
function memoHead(w) { MM.titles[w.id] = memoTitle(w); const t = w.el?.querySelector(".memot"); if (t) t.textContent = MM.titles[w.id] || L("新备忘", "New memo"); }
function memoStatus(w, t) { const s = w.el?.querySelector(".memost"); if (s) s.textContent = t; }

function memoFooter(w) {
  const foot = w.el?.querySelector(".memofoot");
  if (!foot) return;
  let total = 0, done = 0, unmarked = 0;
  const host = mmStageHost();
  for (const b of w.blocks) {
    if (b.t !== "text") continue;
    for (const line of (b.v || "").split("\n")) {
      const m = line.match(MM_CHK_LINE_RE);
      if (m) { total++; if (m[2].toLowerCase() === "x") done++; }
    }
    MM_REF_RE.lastIndex = 0;
    let rm;
    while ((rm = MM_REF_RE.exec(b.v || ""))) {
      const ref = mmDecodeRef(rm[1], rm[2], rm[3]);
      if (host.stFindMark && !host.stFindMark(ref)) unmarked++;
    }
  }
  const pct = total ? Math.round((done / total) * 100) : 0;
  const progress = total ? `<span class="mf-prog" title="${L(`已完成 ${done} / ${total} 项待办`, `${done} / ${total} tasks done`)}"><span class="mf-bar"><i style="width:${pct}%"></i></span><b>${done}/${total}</b></span>` : "";
  const markAll = unmarked ? `<span role="button" tabindex="0" class="mf-btn mf-mark" data-mfoot="markall" title="${L("为本备忘中未标记的 @ 绑定补全页面标记", "Add marks for all unmarked @ bindings in this memo")}">⚑ ${L(`补全标记 (${unmarked})`, `Mark all (${unmarked})`)}</span>` : "";
  const html = `${progress}<span class="grow"></span>${markAll}<span role="button" tabindex="0" class="mf-btn" data-mfoot="chk" title="${L("把当前行设为待办复选框（⌘⇧↵）", "Toggle task checkbox on current line (⌘⇧↵)")}">☑ ${L("待办", "Task")}</span><span role="button" tabindex="0" class="mf-btn" data-mfoot="at" title="${L("输入 @ 绑定打开的页面或管理员", "Type @ to bind an open page or manager")}">@ ${L("绑定页面", "Bind")}</span>`;
  foot.hidden = false;
  if (foot._html !== html) { foot.innerHTML = html; foot._html = html; }
}

function memoBody(w, focusAt) {
  const body = w.el.querySelector(".memob"), sent = mmStore.get("pga_memo_sent", {});
  body.innerHTML = w.blocks.map((b, i) => {
    const dot = `<button class="mdot ${sent[mmSentKey(w, b)] ? "sent" : ""}" data-mdot="${i}" tabindex="-1" title="${L("点这里：用光标所在的那一段开一个新对话（也可以按 ⌘↵）", "Click: start a conversation from the paragraph the cursor is in (or ⌘↵)")}"></button>`;
    const ph = i === 0 ? L("随手记待办或想法；输入 @ 绑定打开的页面/管理员并自动打标记；输入 [] 加复选框；⌘↵ 开新对话", "Write tasks or notes; type @ to bind an open page or manager with a mark; type [] for checkboxes; ⌘↵ starts a chat") : "";
    const c = b.t === "img" ? `<img src="${esc(mmImg(b.v))}" alt="">`
      : b.t === "ref" ? `<a class="mref" data-mref="${i}" title="${esc(b.kind + "://" + b.key)}">${MM_ICON[b.kind] || "🔗"} ${esc(b.title || b.key)}</a>`
      : `<div class="mtext" contenteditable="true" spellcheck="false" data-mta="${i}" data-placeholder="${esc(ph)}">${mmRenderEditableHtml(b.v)}</div>`;
    return `<div class="mb ${b.t}" data-mb="${i}"><div class="mbc">${c}</div>${dot}</div>`;
  }).join("");
  body.querySelectorAll(".mtext").forEach((ed) => {
    const i = Number(ed.dataset.mta);
    mmEnsureSentinel(ed);
    memoWire(w, ed, i);
  });
  memoSyncWinMentions(w);
  memoFooter(w);
  if (focusAt) {
    const ed = body.querySelector(`[data-mta="${focusAt.i}"]`);
    if (ed) mmPlaceCaretAtOffset(ed, focusAt.pos);
  }
}
const memoFit = () => {};

/* ------------------------------------------------ live sync of mention chips (mark badge, focus ring, status dot) */
function mmFindLiveNode(host, ref) {
  const nodes = host?.ST?.nodes;
  if (!nodes) return null;
  if (ref.kind === "mgr") return nodes.find((n) => n.type === "win" && n.managerProject === ref.project) || null;
  if (ref.kind === "conv") return nodes.find((n) => n.type === "win" && !n.file && !n.memo && !n.knowledge && !n.pad && n.key === ref.key) || null;
  if (ref.kind === "file") return nodes.find((n) => n.type === "win" && n.file?.path === ref.path && !!n.file.web === !!ref.web) || null;
  if (ref.kind === "memo") return nodes.find((n) => n.type === "win" && n.memo === ref.key) || null;
  if (ref.kind === "knowledge") return nodes.find((n) => n.type === "win" && n.knowledge === ref.key) || null;
  if (ref.kind === "pad") return nodes.find((n) => n.type === "win" && n.pad) || null;
  return null;
}

function memoSyncWinMentions(w) {
  if (!w?.el) return;
  const host = mmStageHost();
  const focusId = host?.ST?.focus || null;
  w.el.querySelectorAll(".mmention").forEach((chip) => {
    const ref = mmDecodeRef(chip.dataset.kind, chip.dataset.key, chip.dataset.title);
    const node = mmFindLiveNode(host, ref);
    const mark = host.stFindMark?.(node || ref) || null;
    const active = !!node && !node.managerParked && node.id === focusId;
    const running = !!node && !node.file && !node.memo && !node.knowledge && !node.pad && (!!host.stBusy?.(node) || !!node.run);
    const done = !!node && !running && !!node.done;
    const closed = !node;
    chip.classList.toggle("active", active);
    chip.classList.toggle("marked", !!mark);
    chip.classList.toggle("closed", closed);
    chip.classList.toggle("is-mgr", ref.kind === "mgr");
    const badge = chip.querySelector(".mmention-mark");
    if (badge) {
      badge.hidden = !mark;
      if (mark && badge.textContent !== mark.digit) badge.textContent = mark.digit;
    }
    const st = chip.querySelector(".mmention-st");
    if (st) {
      st.hidden = !running && !done;
      st.classList.toggle("run", running);
      st.classList.toggle("done", done);
    }
    const parts = [ref.title];
    if (mark) parts.push(L(`标记 ${mark.digit}（按 ${mark.digit} 或点击跳转）`, `Mark ${mark.digit} (press ${mark.digit} or click to jump)`));
    else parts.push(L("点击打开 · 右键可添加标记", "Click to open · right-click to add a mark"));
    if (running) parts.push(L("运行中", "Running"));
    else if (done) parts.push(L("已完成", "Done"));
    else if (closed) parts.push(L("当前未打开", "Closed"));
    const tip = parts.join(" · ");
    if (chip.title !== tip) chip.title = tip;
  });
  memoFooter(w);
}

function memoSyncMentions() {
  for (const w of MM.wins) memoSyncWinMentions(w);
  // Also notify any embedded memoWorkspace iframes on the stage.
  if (typeof ST !== "undefined" && ST?.nodes) {
    for (const n of ST.nodes) {
      if (!n.memoSource || !n.el) continue;
      try { n.el.querySelector("iframe")?.contentWindow?.memoSyncMentions?.(); } catch {}
    }
  }
}
window.memoSyncMentions = memoSyncMentions;

/* ------------------------------------------------ @ mention picker: instant local ranking + L1 RAG */
const MM_STOP = new Set(["什么", "怎么", "如何", "一下", "这个", "那个", "帮我", "尝试", "查看", "看目", "目前", "今天", "需要", "事情", "进行", "处理", "关于", "the", "and", "for", "with"]);

function mmExtractTaskQuery(lineText) {
  return mmStripPlain(String(lineText || "").replace(/[@＠][^\s@＠]*$/, "")).replace(/^\d+[.、)\s]+/, "").trim();
}

function mmLocalTokens(text) {
  const s = String(text || "").trim(), low = s.toLowerCase();
  const raw = new Set();
  for (const w of low.match(/[a-z0-9_.-]{2,}/g) || []) raw.add(w);
  for (const run of s.match(/[\u4e00-\u9fff]+/g) || []) {
    for (const seg of run.split(/[的了和与在是将把被给向到于之及其并或等]+/)) {
      if (seg.length >= 2) for (let i = 0; i < seg.length - 1; i++) raw.add(seg.slice(i, i + 2));
    }
  }
  const filtered = new Set([...raw].filter((t) => !MM_STOP.has(t)));
  return filtered.size ? filtered : raw;
}

function mmLocalScore(item, query, terms) {
  if (!terms.size) return 0;
  const titleLow = String(item.title || "").toLowerCase();
  const metaLow = [item.groupName, item.project, item.file?.path].filter(Boolean).join(" ").toLowerCase();
  let tHits = 0, mHits = 0;
  for (const t of terms) {
    if (titleLow.includes(t)) tHits++;
    else if (metaLow.includes(t)) mHits++;
  }
  const qLow = query.toLowerCase();
  const exact = qLow.length >= 2 && titleLow.includes(qLow) ? 0.9 : 0;
  if (!tHits && !mHits && !exact) return 0;
  return ((tHits * 1.8 + mHits * 0.9) / terms.size) + exact;
}

function mmClosePop() {
  clearTimeout(MM.ragTimer); MM.ragTimer = null;
  try { MM.ragAbort?.abort(); } catch {}
  MM.ragAbort = null;
  document.querySelector(".mm-pop")?.remove();
  MM.pop = null;
}

function mmLineBeforeCaret(el) {
  const sel = document.getSelection?.();
  if (!sel || !sel.rangeCount || !sel.isCollapsed || !el.contains(sel.anchorNode)) return "";
  try {
    const r = document.createRange();
    r.selectNodeContents(el);
    r.setEnd(sel.anchorNode, sel.anchorOffset);
    const txt = mmReadEditable(r.cloneContents());
    return txt.slice(txt.lastIndexOf("\n") + 1);
  } catch { return ""; }
}

function mmDetectAtTrigger(el) {
  const sel = document.getSelection?.();
  if (!sel || !sel.rangeCount || !sel.isCollapsed) return null;
  const node = sel.anchorNode;
  if (!node || node.nodeType !== 3 || !el.contains(node)) return null;
  const offset = sel.anchorOffset;
  const before = (node.nodeValue || "").slice(0, offset);
  const line = before.slice(before.lastIndexOf("\n") + 1);
  const m = line.match(/([@＠])([^\s@＠]*)$/);
  if (!m) return null;
  const atOffset = offset - m[0].length;
  if (MM.dismissedAt && MM.dismissedAt.node === node && MM.dismissedAt.atOffset === atOffset && MM.dismissedAt.query === m[2]) return null;
  return { node, atOffset, endOffset: offset, query: m[2], symbol: m[1] };
}

function mmCollectCandidates(memoId, query, lineText = "", ragItems = null) {
  const host = mmStageHost();
  const q = String(query || "").trim().toLowerCase();
  const taskQuery = mmExtractTaskQuery(lineText);
  const open = [], managers = [], history = [], seen = new Set();
  const openById = new Map();
  const recent = new Map((host.recentItems?.() || []).map((x) => [x.item, x]));
  const allNodes = (host.ST?.nodes || []).filter((n) => n.type === "win");
  // Sort active stage windows in stage order first, followed by parked managers.
  allNodes.sort((a, b) => (!!a.managerParked - !!b.managerParked) || ((a.ord ?? 0) - (b.ord ?? 0)));

  for (const n of allNodes) {
    if (n.memo && n.memo === memoId) continue;
    let item = null;
    if (n.managerProject && n.key?.startsWith("chat:pm-")) {
      const k = encodeURIComponent(n.managerProject);
      const id = `mgr:${k}`;
      if (seen.has(id)) continue; seen.add(id);
      item = {
        id, group: "open", kind: "mgr", key: k, chatKey: n.key, project: n.managerProject, node: n,
        icon: "◎", title: `${n.managerProject} · ${L("管理员", "Manager")}`,
        color: host.ST?.groupColors?.get("pj:" + n.managerProject) || "",
        sub: L("管理员", "Manager") + (n.managerParked ? " · " + L("后台", "Parked") : ""),
      };
    } else if (n.file) {
      const k = mmEncodeFileKey(n.file);
      const id = `file:${k}`;
      if (seen.has(id)) continue; seen.add(id);
      item = {
        id, group: "open", kind: "file", key: k, file: n.file, node: n,
        icon: "▤", title: n.title || n.file.path.split("/").pop() || n.file.path,
        sub: n.file.web ? L("网页", "Web") : L("文件", "File"),
      };
    } else if (n.knowledge) {
      const id = `knowledge:${n.knowledge}`;
      if (seen.has(id)) continue; seen.add(id);
      item = {
        id, group: "open", kind: "knowledge", key: n.knowledge, node: n,
        icon: "📚", title: host.KN?.items?.get(n.knowledge)?.title || n.title || L("知识汇总", "Knowledge"),
        sub: L("知识汇总", "Knowledge"),
      };
    } else if (n.memo) {
      const id = `memo:${n.memo}`;
      if (seen.has(id)) continue; seen.add(id);
      item = {
        id, group: "open", kind: "memo", key: n.memo, node: n,
        icon: "📝", title: (n.planId && n.title) || host.MM?.titles?.[n.memo] || n.title || L("备忘", "Memo"),
        sub: n.planId ? L("计划页", "Plan") : L("备忘", "Memo"),
      };
    } else if (n.pad) {
      const id = "pad:pad";
      if (seen.has(id)) continue; seen.add(id);
      item = {
        id, group: "open", kind: "pad", key: "pad", node: n,
        icon: "📋", title: L("计划", "Plans"),
        sub: L("计划本", "Notepad"),
      };
    } else if (n.key) {
      const id = `conv:${n.key}`;
      if (seen.has(id)) continue; seen.add(id);
      const g = host.stGroupOf?.(n);
      const running = !!host.stBusy?.(n) || !!n.run;
      const done = !running && !!n.done;
      const statusTxt = running ? L("运行中", "Running") : done ? L("已完成", "Done") : n.mini ? L("小窗", "Mini") : "";
      const subParts = [g?.name || "", statusTxt].filter(Boolean);
      const baseTitle = n.title || recent.get(n.key)?.title || host.stNodeTitle?.(n) || host.stTitle?.(n.key) || "";
      let domTitle = "";
      if (!baseTitle || baseTitle === n.key) {
        domTitle = n.prog?.title || n.el?.querySelector?.(".stwt")?.textContent?.trim() || "";
        if (!domTitle || domTitle === n.key) {
          try { domTitle = n.el?.querySelector?.("iframe")?.contentDocument?.querySelector?.("#chead h1")?.textContent?.trim() || ""; } catch {}
        }
      }
      const title = (baseTitle && baseTitle !== n.key ? baseTitle : domTitle) || n.key;
      item = {
        id, group: "open", kind: "conv", key: n.key, node: n,
        icon: "💬", title,
        groupName: g?.name || "", color: g?.c || "",
        running, done, sub: subParts.join(" · ") || L("对话", "Chat"),
      };
    }
    if (item) {
      item.markDigit = host.stFindMark?.(n)?.digit || null;
      open.push(item);
      openById.set(item.id, item);
    }
  }

  // Category managers (from open stage categories first, then catalog / recent groups).
  const projectNames = [];
  const addProj = (name) => { if (name && !projectNames.includes(name)) projectNames.push(name); };
  for (const g of host.stPmCats?.() || []) if (g.id?.startsWith("pj:")) addProj(g.id.slice(3));
  for (const name of host.PJ?.catalog?.names || []) addProj(name);
  for (const g of host.pjGroups?.(host.recentItems?.() || []) || []) addProj(g.name);
  const mgrById = new Map();
  for (const name of projectNames) {
    const k = encodeURIComponent(name);
    const id = `mgr:${k}`;
    if (seen.has(id)) continue; seen.add(id);
    const mgr = {
      id, group: "managers", kind: "mgr", key: k, project: name,
      icon: "◎", title: `${name} · ${L("管理员", "Manager")}`,
      color: host.ST?.groupColors?.get("pj:" + name) || "",
      sub: L("分类管理员", "Category manager"),
      markDigit: host.stFindMark?.({ kind: "mgr", project: name })?.digit || null,
    };
    managers.push(mgr);
    mgrById.set(id, mgr);
  }

  const matches = (item) => {
    if (!q) return true;
    const hay = [
      item.title, item.sub, item.groupName, item.project, item.markDigit,
      item.kind === "mgr" ? "管理员 manager pm" : "",
      item.kind === "file" ? (item.file?.path || "") : "",
    ].join(" ").toLowerCase();
    return hay.includes(q);
  };

  // Build "相关推荐" (L1 RAG hits merged with instant local task-context scoring).
  const rag = [], ragIds = new Set();
  const contextQuery = q || taskQuery;
  const ctxTerms = contextQuery.length >= 2 ? mmLocalTokens(contextQuery) : new Set();

  if (Array.isArray(ragItems) && ragItems.length) {
    for (const hit of ragItems) {
      const kind = hit.kind;
      const key = kind === "mgr" ? encodeURIComponent(hit.project || hit.key) : hit.key;
      const id = `${kind}:${key}`;
      if (ragIds.has(id)) continue;
      ragIds.add(id);
      const live = openById.get(id) || mgrById.get(id) || null;
      const project = hit.project || live?.project || live?.groupName || "";
      const isOpen = !!openById.has(id);
      const sub = live?.running ? "" : live?.done ? ""
        : kind === "doc" ? L("知识库", "Knowledge")
        : kind === "mgr" ? (isOpen ? L("已打开 · 管理员", "Open · Manager") : L("分类管理员", "Manager"))
        : [project, isOpen ? L("已打开", "Open") : L("历史对话", "History")].filter(Boolean).join(" · ");
      rag.push({
        id, group: "rag", kind, key,
        chatKey: live?.chatKey, project, node: live?.node, file: live?.file,
        icon: MM_ICON[kind] || "💬",
        title: live?.title || hit.title || key,
        groupName: project,
        color: live?.color || (project ? host.ST?.groupColors?.get("pj:" + project) || "" : ""),
        running: !!live?.running, done: !!live?.done,
        markDigit: live?.markDigit || (kind !== "doc" ? host.stFindMark?.(kind === "mgr" ? { kind, project } : { kind, key })?.digit || null : null),
        sub,
        snippet: hit.snippet || "",
      });
    }
  } else if (!q && ctxTerms.size) {
    // 0ms instant local recommendation before backend L1 RAG returns.
    const localScored = [...open, ...managers]
      .map((it) => ({ it, score: mmLocalScore(it, taskQuery, ctxTerms) }))
      .filter((x) => x.score >= 0.45)
      .sort((a, b) => b.score - a.score)
      .slice(0, 4);
    for (const { it } of localScored) {
      ragIds.add(it.id);
      rag.push({ ...it, group: "rag", snippet: "" });
    }
  }

  const outOpen = open.filter((it) => !ragIds.has(it.id) && matches(it));
  const outMgrs = managers.filter((it) => !ragIds.has(it.id) && matches(it));

  // When typing a query after @, also surface matching closed conversations not already in RAG.
  if (q) {
    const pool = [...recent.values(), ...(host.S?.chats || []).map((c) => ({ item: c.key, title: c.title, project: c.project }))];
    for (const c of pool) {
      const key = c.item || c.key;
      const id = `conv:${key}`;
      if (!key || key.startsWith("chat:pm-") || seen.has(id) || ragIds.has(id)) continue;
      seen.add(id);
      const title = c.title || host.stTitle?.(key) || L("新对话", "New chat");
      const proj = typeof host.pjName === "function" ? host.pjName(c) : (c.project || "");
      const cand = {
        id, group: "history", kind: "conv", key,
        icon: "💬", title, groupName: proj,
        sub: [proj, L("未打开", "Closed")].filter(Boolean).join(" · "),
        markDigit: host.stFindMark?.({ kind: "conv", key })?.digit || null,
      };
      if (matches(cand)) {
        history.push(cand);
        if (history.length >= 8) break;
      }
    }
  }

  const items = [...rag, ...outOpen, ...outMgrs, ...history];
  const seedText = taskQuery || query.trim();
  if (seedText && typeof host.stAsk === "function") {
    items.push({
      id: "action:new_conv", group: "action", action: "new_conv", taskText: seedText,
      icon: "＋", title: L(`用「${seedText.slice(0, 22)}」新建对话并绑定`, `New chat for “${seedText.slice(0, 22)}” & bind`),
      sub: L("自动打标记", "Auto-mark"),
    });
  }
  return items;
}

function mmCaretRect(el, trigger) {
  try {
    const r = document.createRange();
    r.setStart(trigger.node, trigger.atOffset);
    r.setEnd(trigger.node, Math.max(trigger.atOffset, trigger.endOffset));
    const rect = r.getBoundingClientRect();
    if (rect && (rect.width || rect.height || rect.top || rect.left)) return rect;
  } catch {}
  return el.getBoundingClientRect();
}

function mmDrawPop() {
  document.querySelector(".mm-pop")?.remove();
  const p = MM.pop;
  if (!p) return;
  const el = document.createElement("div");
  el.className = "mm-pop";
  el.setAttribute("role", "listbox");
  const groupTitles = {
    rag: L("✨ 相关推荐", "✨ Recommended"),
    open: L("打开的页面", "Open pages"),
    managers: L("分类管理员", "Managers"),
    history: L("其他对话", "Other chats"),
    action: L("快捷新建", "Quick create"),
  };
  const counts = {};
  for (const it of p.items) counts[it.group] = (counts[it.group] || 0) + 1;
  const headerLeft = p.ragLoading
    ? L("正在检索相关对话与资料…", "Searching related chats & docs…")
    : p.trigger?.query
      ? L(`搜索「${p.trigger.query}」`, `Filter “${p.trigger.query}”`)
      : p.ragQuery
        ? L(`基于「${p.ragQuery.slice(0, 14)}${p.ragQuery.length > 14 ? "…" : ""}」推荐`, `Matched for “${p.ragQuery.slice(0, 14)}”`)
        : L("绑定页面 · 自动添加标记", "Bind page · auto-mark");
  let html = `<div class="mm-pop-h"><span>${p.ragLoading ? '<i class="mm-pop-spin"></i>' : ""}${esc(headerLeft)}</span><kbd>↑↓ · ↵</kbd></div><div class="mm-pop-l">`;
  if (!p.items.length) {
    html += `<div class="mm-pop-empty">${L("没有匹配的页面或管理员", "No matching open pages or managers")}</div>`;
  } else {
    let lastGroup = "";
    p.items.forEach((it, idx) => {
      if (it.group !== lastGroup) {
        lastGroup = it.group;
        const cnt = (it.group === "open" || it.group === "managers" || it.group === "rag") ? ` <em>${counts[it.group]}</em>` : "";
        html += `<div class="mm-pop-g${it.group === "rag" ? " is-rag" : ""}">${esc(groupTitles[it.group] || "")}${cnt}</div>`;
      }
      let lead;
      if (it.markDigit) {
        lead = `<span class="mm-pop-mark" title="${L(`已有标记 ${it.markDigit}`, `Mark ${it.markDigit}`)}">${esc(it.markDigit)}</span>`;
      } else if (it.kind === "conv") {
        const col = it.color || "var(--dim)";
        lead = `<span class="mm-pop-lead"><i class="mm-pop-dot" style="background:${esc(col)}"></i></span>`;
      } else if (it.kind === "mgr") {
        const col = it.color ? ` style="color:${esc(it.color)}"` : "";
        lead = `<span class="mm-pop-lead mm-pop-mgr"${col} aria-hidden="true">◎</span>`;
      } else {
        lead = `<span class="mm-pop-lead" aria-hidden="true">${it.icon}</span>`;
      }
      let trail = "";
      if (it.running) trail = `<span class="mm-pop-tag run"><i></i>${L("运行中", "Running")}</span>`;
      else if (it.done) trail = `<span class="mm-pop-tag done"><i></i>${L("完成", "Done")}</span>`;
      else if (it.sub) trail = `<span class="mm-pop-sub">${esc(it.sub)}</span>`;
      const snip = it.snippet ? `<div class="mm-pop-snip">${esc(it.snippet)}</div>` : "";
      html += `<div class="mm-pop-i${idx === p.i ? " on" : ""}${it.action ? " act" : ""}${snip ? " has-snip" : ""}" role="option" aria-selected="${idx === p.i}" data-mpi="${idx}">${lead}<div class="mm-pop-main"><div class="mm-pop-row"><span class="mm-pop-title">${esc(it.title)}</span>${trail}</div>${snip}</div></div>`;
    });
  }
  html += `</div>`;
  el.innerHTML = html;
  el.style.zIndex = MM.z + 20;
  document.body.appendChild(el);

  const cr = mmCaretRect(p.ed, p.trigger);
  const w = Math.min(344, Math.max(272, innerWidth - 20));
  el.style.width = w + "px";
  const ph = el.offsetHeight || 260;
  const left = Math.max(8, Math.min(cr.left, innerWidth - w - 8));
  const below = cr.bottom + 6;
  const top = below + ph <= innerHeight - 8 ? below : Math.max(8, cr.top - ph - 6);
  el.style.left = left + "px";
  el.style.top = top + "px";

  el.addEventListener("mousedown", (e) => {
    const row = e.target.closest("[data-mpi]");
    if (!row) return;
    e.preventDefault();
    e.stopPropagation();
    mmChooseMention(Number(row.dataset.mpi));
  });
  el.addEventListener("mousemove", (e) => {
    const row = e.target.closest("[data-mpi]");
    if (!row) return;
    const idx = Number(row.dataset.mpi);
    if (MM.pop && MM.pop.i !== idx) {
      MM.pop.i = idx;
      MM.pop.userMoved = true;
      el.querySelectorAll(".mm-pop-i.on").forEach((x) => { x.classList.remove("on"); x.setAttribute("aria-selected", "false"); });
      row.classList.add("on");
      row.setAttribute("aria-selected", "true");
    }
  });
  el.querySelector(".mm-pop-i.on")?.scrollIntoView({ block: "nearest" });
}

function mmStageOpenKeys() {
  const host = mmStageHost();
  const keys = [];
  for (const n of host.ST?.nodes || []) {
    if (n.type !== "win") continue;
    if (n.managerProject) keys.push("mgr:" + n.managerProject);
    else if (n.key && !n.file && !n.memo && !n.knowledge && !n.pad) keys.push(n.key);
  }
  return keys;
}

function mmScheduleRag(w, blockIndex, ed, trigger, lineText, ragQuery) {
  clearTimeout(MM.ragTimer); MM.ragTimer = null;
  try { MM.ragAbort?.abort(); } catch {}
  MM.ragAbort = null;
  if (!S.uid || !ragQuery || ragQuery.length < 2 || typeof api !== "function") return;
  const cacheKey = `${S.uid}\u0000${ragQuery}`;
  const cached = MM.ragCache.get(cacheKey);
  if (cached && cached.until > Date.now()) {
    if (MM.pop && MM.pop.ed === ed) {
      const prevId = MM.pop.userMoved ? MM.pop.items[MM.pop.i]?.id : null;
      MM.pop.items = mmCollectCandidates(w.id, trigger.query, lineText, cached.items);
      MM.pop.ragLoading = false;
      MM.pop.i = prevId ? Math.max(0, MM.pop.items.findIndex((x) => x.id === prevId)) : 0;
      mmDrawPop();
    }
    return;
  }
  const reqId = ++MM.ragReq;
  if (MM.pop && MM.pop.ed === ed) { MM.pop.ragLoading = true; mmDrawPop(); }
  MM.ragTimer = setTimeout(async () => {
    MM.ragTimer = null;
    if (reqId !== MM.ragReq || !MM.pop || MM.pop.ed !== ed) return;
    const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    MM.ragAbort = ctrl;
    try {
      const res = await api(`/v1/users/${S.uid}/memo-suggest`, {
        method: "POST",
        body: { query: ragQuery, open_keys: mmStageOpenKeys(), limit: 6 },
        ...(ctrl ? { signal: ctrl.signal } : {}),
      });
      const ragItems = Array.isArray(res?.items) ? res.items : [];
      MM.ragCache.set(cacheKey, { items: ragItems, until: Date.now() + 30000 });
      if (MM.ragCache.size > 32) MM.ragCache.delete(MM.ragCache.keys().next().value);
      if (reqId !== MM.ragReq || !MM.pop || MM.pop.ed !== ed) return;
      const prevId = MM.pop.userMoved ? MM.pop.items[MM.pop.i]?.id : null;
      MM.pop.items = mmCollectCandidates(w.id, trigger.query, lineText, ragItems);
      MM.pop.ragLoading = false;
      MM.pop.i = prevId ? Math.max(0, MM.pop.items.findIndex((x) => x.id === prevId)) : 0;
      mmDrawPop();
    } catch {
      if (reqId === MM.ragReq && MM.pop && MM.pop.ed === ed) {
        MM.pop.ragLoading = false;
        mmDrawPop();
      }
    } finally {
      if (MM.ragAbort === ctrl) MM.ragAbort = null;
    }
  }, 150);
}

function mmUpdatePop(w, blockIndex, ed) {
  if (ed._mmComposing) { mmClosePop(); return; }
  const trigger = mmDetectAtTrigger(ed);
  if (!trigger) { mmClosePop(); return; }
  const lineText = mmLineBeforeCaret(ed);
  const taskQuery = mmExtractTaskQuery(lineText);
  const ragQuery = trigger.query.trim().length >= 2 ? trigger.query.trim() : (!trigger.query.trim() && taskQuery.length >= 2 ? taskQuery : "");
  const cacheKey = ragQuery ? `${S.uid}\u0000${ragQuery}` : "";
  const cached = cacheKey ? MM.ragCache.get(cacheKey) : null;
  const ragItems = cached && cached.until > Date.now() ? cached.items : null;
  const items = mmCollectCandidates(w.id, trigger.query, lineText, ragItems);
  const prevIdx = MM.pop?.ed === ed ? MM.pop.i : 0;
  MM.pop = { w, blockIndex, ed, trigger, lineText, ragQuery, ragLoading: false, userMoved: false, items, i: Math.min(prevIdx, Math.max(0, items.length - 1)) };
  mmDrawPop();
  if (ragQuery && !ragItems) mmScheduleRag(w, blockIndex, ed, trigger, lineText, ragQuery);
}

function mmInsertChipNode(ed, range, kind, key, title) {
  const wrap = document.createElement("span");
  wrap.innerHTML = mmMentionHtml(kind, key, title);
  const chip = wrap.firstElementChild;
  const space = document.createTextNode(" ");
  range.deleteContents();
  range.insertNode(space);
  range.insertNode(chip);
  const sel = document.getSelection?.();
  if (sel) {
    const next = document.createRange();
    next.setStart(space, 1);
    next.collapse(true);
    sel.removeAllRanges();
    sel.addRange(next);
  }
  return chip;
}

async function mmEnsureMarkForItem(host, item) {
  if (!host?.stEnsureMark || item?.kind === "doc") return { mark: null, created: false, full: false };
  if (item.kind === "mgr" && !item.node && !item.chatKey && item.project && typeof host.pmResolveManager === "function") {
    try {
      const data = await host.pmResolveManager(item.project);
      if (data?.manager) {
        return host.stEnsureMark({
          kind: "mgr", key: data.manager, project: data.project || item.project,
          title: `${data.project || item.project} · ${L("管理员", "Manager")}`,
        });
      }
    } catch (err) {
      toast(L("管理员解析失败：", "Could not resolve manager: ") + err.message);
      return { mark: null, created: false, full: false };
    }
  }
  return host.stEnsureMark(item.node || {
    kind: item.kind, key: item.chatKey || item.key, project: item.project,
    file: item.file, title: item.title,
  });
}

async function mmChooseMention(idx) {
  const p = MM.pop;
  if (!p) return;
  const item = p.items[idx];
  mmClosePop();
  if (!item) return;
  const { w, blockIndex, ed, trigger } = p;
  const host = mmStageHost();

  const range = document.createRange();
  try {
    range.setStart(trigger.node, trigger.atOffset);
    range.setEnd(trigger.node, trigger.endOffset);
  } catch { return; }

  if (item.action === "new_conv") {
    range.deleteContents();
    w.blocks[blockIndex].v = mmReadEditable(ed);
    memoChanged(w);
    const res = await host.stAsk?.(item.taskText);
    if (!res?.key) return;
    const node = host.ST?.nodes?.find((n) => n.type === "win" && n.key === res.key);
    const title = mmCleanTitle((node && host.stNodeTitle?.(node)) || item.taskText.slice(0, 32));
    const sel = document.getSelection?.();
    const insRange = document.createRange();
    if (sel?.rangeCount && ed.contains(sel.anchorNode)) {
      insRange.setStart(sel.anchorNode, sel.anchorOffset);
      insRange.collapse(true);
    } else {
      insRange.selectNodeContents(ed);
      insRange.collapse(false);
    }
    mmInsertChipNode(ed, insRange, "conv", res.key, title);
    w.blocks[blockIndex].v = mmReadEditable(ed);
    memoChanged(w);
    const mr = host.stEnsureMark?.(node || { kind: "conv", key: res.key, title });
    if (mr?.full) toast(L(`已绑定「${title}」，但 1–5 号标记已满`, `Bound “${title}”, but marks 1–5 are full`));
    else if (mr?.created) toast(L(`已新建对话并添加标记 ${mr.mark.digit}`, `Created chat with mark ${mr.mark.digit}`));
    memoSyncMentions();
    return;
  }

  const title = mmCleanTitle(item.title || item.key);
  mmInsertChipNode(ed, range, item.kind, item.key, title);
  w.blocks[blockIndex].v = mmReadEditable(ed);
  mmEnsureSentinel(ed);
  memoChanged(w);
  memoSyncWinMentions(w);

  const mr = await mmEnsureMarkForItem(host, item);
  if (mr?.full) {
    toast(L(`已绑定「${title}」，但 1–5 号标记已满（可选中旧标记按 0 删除）`, `Bound “${title}”, but marks 1–5 are full (select a mark and press 0 to delete)`));
  } else if (mr?.created) {
    toast(L(`已绑定「${title}」并添加标记 ${mr.mark.digit}`, `Bound “${title}” with mark ${mr.mark.digit}`));
  }
  memoSyncMentions();
}

/* ------------------------------------------------ interactive checkboxes & keyboard helpers */
function mmInsertNewline(w, i, ed) {
  const sel = document.getSelection?.();
  if (!sel || !sel.rangeCount || !ed.contains(sel.anchorNode)) return false;
  // Detect whether current line begins with a task checkbox.
  const lineStart = mmFindLineStart(ed, sel.anchorNode, sel.anchorOffset);
  const firstOnLine = lineStart.chk;
  const range = sel.getRangeAt(0);

  if (firstOnLine) {
    const afterChk = document.createRange();
    afterChk.setStartAfter(firstOnLine);
    afterChk.setEnd(range.startContainer, range.startOffset);
    const beforeCaretText = mmReadEditable(afterChk.cloneContents()).trim();
    const toLineEnd = mmRangeToLineEnd(ed, range.endContainer, range.endOffset);
    const afterCaretText = mmReadEditable(toLineEnd.cloneContents()).trim();
    if (!beforeCaretText && !afterCaretText && sel.isCollapsed) {
      // Pressing Enter on an empty checkbox exits checklist mode cleanly.
      firstOnLine.remove();
      w.blocks[i].v = mmReadEditable(ed);
      mmEnsureSentinel(ed);
      memoChanged(w);
      memoFooter(w);
      return true;
    }
  }

  range.deleteContents();
  const nl = document.createTextNode("\n");
  range.insertNode(nl);
  const next = document.createRange();
  next.setStart(nl, 1);
  next.collapse(true);
  if (firstOnLine) {
    const wrap = document.createElement("span");
    wrap.innerHTML = mmChkHtml(false);
    const newChk = wrap.firstElementChild;
    next.insertNode(newChk);
    next.setStartAfter(newChk);
    next.collapse(true);
  }
  sel.removeAllRanges();
  sel.addRange(next);
  w.blocks[i].v = mmReadEditable(ed);
  mmEnsureSentinel(ed);
  memoChanged(w);
  memoFooter(w);
  return true;
}

function mmFindLineStart(ed, anchorNode, anchorOffset) {
  let cur, first;
  if (anchorNode === ed) {
    cur = anchorOffset > 0 ? ed.childNodes[anchorOffset - 1] : null;
    first = ed.childNodes[anchorOffset] || cur;
  } else {
    let top = anchorNode;
    while (top && top.parentNode !== ed) top = top.parentNode;
    if (anchorNode.nodeType === 3 && top === anchorNode) {
      const nl = (anchorNode.nodeValue || "").lastIndexOf("\n", anchorOffset - 1);
      if (nl >= 0) return { node: anchorNode, offset: nl + 1, chk: null };
    }
    cur = top ? top.previousSibling : ed.lastChild;
    first = top;
  }
  while (cur) {
    if (cur.nodeType === 3) {
      const nl = (cur.nodeValue || "").lastIndexOf("\n");
      if (nl >= 0) {
        const after = (cur.nodeValue || "").slice(nl + 1);
        const chk = !after.trim() && cur.nextSibling?.classList?.contains("mchk") ? cur.nextSibling : null;
        return { node: cur, offset: nl + 1, chk };
      }
    } else if (cur.nodeType === 1 && cur.tagName === "BR") {
      const chk = cur.nextSibling?.classList?.contains("mchk") ? cur.nextSibling : null;
      return { before: cur.nextSibling, chk };
    }
    first = cur;
    cur = cur.previousSibling;
  }
  const chk = first?.classList?.contains("mchk") ? first
    : first?.nodeType === 3 && !(first.nodeValue || "").trim() && first.nextSibling?.classList?.contains("mchk") ? first.nextSibling : null;
  return { before: first, chk };
}

function mmRangeToLineEnd(ed, node, offset) {
  const r = document.createRange();
  r.setStart(node, offset);
  let cur = node;
  if (cur.nodeType === 3) {
    const nl = (cur.nodeValue || "").indexOf("\n", offset);
    if (nl >= 0) { r.setEnd(cur, nl); return r; }
  }
  let top = cur;
  while (top && top.parentNode !== ed) top = top.parentNode;
  let next = top ? top.nextSibling : null;
  while (next) {
    if (next.nodeType === 3) {
      const nl = (next.nodeValue || "").indexOf("\n");
      if (nl >= 0) { r.setEnd(next, nl); return r; }
    } else if (next.nodeType === 1 && next.tagName === "BR") {
      r.setEndBefore(next); return r;
    }
    next = next.nextSibling;
  }
  r.setEnd(ed, ed.childNodes.length);
  return r;
}

function mmToggleLineCheckbox(w, i, ed) {
  ed.focus();
  const sel = document.getSelection?.();
  if (!sel || !sel.rangeCount || !ed.contains(sel.anchorNode)) mmPlaceCaretEnd(ed);
  const s = document.getSelection?.();
  if (!s || !s.rangeCount || !ed.contains(s.anchorNode)) return;
  const start = mmFindLineStart(ed, s.anchorNode, s.anchorOffset);
  if (start.chk) {
    const nextState = start.chk.dataset.mchk === "1" ? "0" : "1";
    start.chk.dataset.mchk = nextState;
    start.chk.setAttribute("aria-checked", nextState === "1" ? "true" : "false");
  } else {
    const wrap = document.createElement("span");
    wrap.innerHTML = mmChkHtml(false);
    const chk = wrap.firstElementChild;
    const r = document.createRange();
    if (start.node) {
      const text = start.node.nodeValue || "";
      const rest = text.slice(start.offset);
      const indent = (rest.match(/^[ \t]*/) || [""])[0].length;
      r.setStart(start.node, start.offset + indent);
      r.collapse(true);
    } else if (start.before) {
      r.setStartBefore(start.before);
      r.collapse(true);
    } else {
      r.setStart(ed, 0);
      r.collapse(true);
    }
    r.insertNode(chk);
    if (!ed.textContent.trim()) {
      const after = document.createRange();
      after.setStartAfter(chk); after.collapse(true);
      s.removeAllRanges(); s.addRange(after);
    }
  }
  w.blocks[i].v = mmReadEditable(ed);
  mmEnsureSentinel(ed);
  memoChanged(w);
  memoFooter(w);
}

function mmMaybeAutoCheckbox(w, i, ed) {
  const sel = document.getSelection?.();
  if (!sel || !sel.rangeCount || !sel.isCollapsed) return false;
  const node = sel.anchorNode;
  if (!node || node.nodeType !== 3 || !ed.contains(node)) return false;
  const off = sel.anchorOffset;
  const before = (node.nodeValue || "").slice(0, off);
  const nl = before.lastIndexOf("\n");
  const line = before.slice(nl + 1);
  const m = line.match(/^([ \t]*)(?:- \[([ xX])\]|\[\]) $/);
  if (!m) return false;
  // Only convert at the actual start of the line (no sibling before it on this line).
  const start = mmFindLineStart(ed, node, off);
  if (start.chk) return false;
  if (nl < 0 && start.before !== node && start.node !== node) return false;
  const r = document.createRange();
  r.setStart(node, nl + 1 + m[1].length);
  r.setEnd(node, off);
  r.deleteContents();
  const wrap = document.createElement("span");
  wrap.innerHTML = mmChkHtml((m[2] || "").toLowerCase() === "x");
  const chk = wrap.firstElementChild;
  r.insertNode(chk);
  const next = document.createRange();
  next.setStartAfter(chk);
  next.collapse(true);
  sel.removeAllRanges();
  sel.addRange(next);
  w.blocks[i].v = mmReadEditable(ed);
  memoChanged(w);
  memoFooter(w);
  return true;
}

/* ------------------------------------------------ wiring the editable sheet */
function memoWire(w, ed, i) {
  ed.addEventListener("compositionstart", () => { ed._mmComposing = true; });
  ed.addEventListener("compositionend", () => {
    ed._mmComposing = false;
    w.blocks[i].v = mmReadEditable(ed);
    memoChanged(w);
    memoFooter(w);
    mmUpdatePop(w, i, ed);
  });
  ed.addEventListener("input", (e) => {
    if (e.isComposing || ed._mmComposing) return;
    if (mmMaybeAutoCheckbox(w, i, ed)) return;
    w.blocks[i].v = mmReadEditable(ed);
    memoChanged(w);
    memoFooter(w);
    mmUpdatePop(w, i, ed);
  });
  ed.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (MM.pop && MM.pop.ed === ed) {
      if (e.key === "ArrowDown") {
        e.preventDefault(); e.stopPropagation();
        if (MM.pop.items.length) { MM.pop.i = (MM.pop.i + 1) % MM.pop.items.length; MM.pop.userMoved = true; mmDrawPop(); }
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault(); e.stopPropagation();
        if (MM.pop.items.length) { MM.pop.i = (MM.pop.i - 1 + MM.pop.items.length) % MM.pop.items.length; MM.pop.userMoved = true; mmDrawPop(); }
        return;
      }
      if ((e.key === "Enter" || e.key === "Tab") && !e.metaKey && !e.ctrlKey && MM.pop.items.length) {
        e.preventDefault(); e.stopPropagation();
        mmChooseMention(MM.pop.i);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault(); e.stopPropagation();
        MM.dismissedAt = { node: MM.pop.trigger.node, atOffset: MM.pop.trigger.atOffset, query: MM.pop.trigger.query };
        mmClosePop();
        return;
      }
    }
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && e.shiftKey) {
      e.preventDefault(); e.stopPropagation();
      mmToggleLineCheckbox(w, i, ed);
      return;
    }
    if ((e.key === "l" || e.key === "L") && (e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey) {
      e.preventDefault(); e.stopPropagation();
      mmToggleLineCheckbox(w, i, ed);
      return;
    }
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {          // ⌘↵: selection if any, else the paragraph the cursor is in
      e.preventDefault(); e.stopPropagation();
      memoAskAt(w, i, mmCaretOffset(ed) ?? w.blocks[i].v.length, mmSelectedText(ed));
      return;
    }
    if (e.key === "Enter" && !e.metaKey && !e.ctrlKey && !e.altKey) {
      e.preventDefault(); e.stopPropagation();
      mmInsertNewline(w, i, ed);
      return;
    }
    if (e.key === "Backspace" && !mmReadEditable(ed) && w.blocks.length > 1) {
      e.preventDefault();
      w.blocks.splice(i, 1);
      const prev = Math.max(0, i - 1);
      memoBody(w, w.blocks[prev].t === "text" ? { i: prev } : null);
      memoChanged(w);
      return;
    }
    if (e.key === "ArrowUp" && (mmCaretOffset(ed) ?? 0) === 0 && i > 0) {
      const prev = w.el.querySelector(`[data-mta="${i - 1}"]`);
      if (prev) { e.preventDefault(); mmPlaceCaretEnd(prev); }
    } else if (e.key === "ArrowDown" && (mmCaretOffset(ed) ?? 0) >= mmReadEditable(ed).length) {
      const next = w.el.querySelector(`[data-mta="${i + 1}"]`);
      if (next) { e.preventDefault(); mmPlaceCaretAtOffset(next, 0); }
    }
  });
  ed.addEventListener("paste", (e) => memoPaste(w, i, e));
  const keep = () => {
    const off = mmCaretOffset(ed);
    if (off != null) (w.caret ||= {})[i] = off;
    (w.selection ||= {})[i] = mmSelectedText(ed);
  };
  ed.addEventListener("keyup", (e) => {
    keep();
    if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) mmUpdatePop(w, i, ed);
  });
  ed.addEventListener("mouseup", () => { keep(); mmUpdatePop(w, i, ed); });
  ed.addEventListener("blur", () => {
    keep();
    setTimeout(() => { if (MM.pop?.ed === ed) mmClosePop(); }, 120);
  });
}

/* ------------------------------------------------ fence-aware paragraphs & paste protection */
function mmFenceOpen(line) {
  let m;
  if ((m = line.match(/^ {0,3}(<{3,})[ \t]*$/))) return { ch: "<", len: m[1].length };
  if ((m = line.match(/^ {0,3}(`{3,})[^`]*$/))) return { ch: "`", len: m[1].length };
  if ((m = line.match(/^ {0,3}(~{3,}).*$/))) return { ch: "~", len: m[1].length };
  return null;
}
function mmFenceClose(line, fence) {
  const re = fence.ch === "<" ? /^ {0,3}(>{3,})[ \t]*$/ : fence.ch === "`" ? /^ {0,3}(`{3,})[ \t]*$/ : /^ {0,3}(~{3,})[ \t]*$/;
  const m = line.match(re);
  return !!(m && m[1].length >= fence.len);
}
function mmParaRanges(v) {
  const src = String(v || ""), out = [];
  const push = (a, b) => {
    while (a < b && /\s/.test(src[a])) a++;
    while (b > a && /\s/.test(src[b - 1])) b--;
    if (b > a) out.push({ s: a, e: b, t: src.slice(a, b) });
  };
  let pos = 0, pStart = -1, pEnd = -1, fence = null;
  while (pos <= src.length) {
    const nl = src.indexOf("\n", pos), end = nl < 0 ? src.length : nl;
    const line = src.slice(pos, end).replace(/\r$/, "");
    if (fence) {
      if (pStart < 0) pStart = pos;
      pEnd = end;
      if (mmFenceClose(line, fence)) fence = null;
    } else if (/^[ \t]*$/.test(line)) {
      if (pStart >= 0) { push(pStart, pEnd); pStart = -1; pEnd = -1; }
    } else {
      if (pStart < 0) pStart = pos;
      pEnd = end;
      fence = mmFenceOpen(line);
    }
    if (nl < 0) break;
    pos = nl + 1;
  }
  if (pStart >= 0) push(pStart, pEnd);
  return out;
}
function mmUnwrapPasteFences(v) {
  const lines = String(v || "").replace(/\r\n?/g, "\n").split("\n"), out = [];
  let codeFence = null, pasteLen = 0, pasteOpen = "", pasteBuf = [];
  for (const line of lines) {
    if (pasteLen) {
      if (mmFenceClose(line, { ch: "<", len: pasteLen })) { out.push(...pasteBuf); pasteLen = 0; pasteOpen = ""; pasteBuf = []; }
      else pasteBuf.push(line);
      continue;
    }
    if (codeFence) {
      out.push(line);
      if (mmFenceClose(line, codeFence)) codeFence = null;
      continue;
    }
    const opened = mmFenceOpen(line);
    if (opened && opened.ch === "<") { pasteLen = opened.len; pasteOpen = line; pasteBuf = []; }
    else { if (opened) codeFence = opened; out.push(line); }
  }
  if (pasteLen) out.push(pasteOpen, ...pasteBuf);
  return out.join("\n");
}
function mmInsideFence(v, offset) {
  const before = String(v || "").slice(0, Math.max(0, offset)).replace(/\r\n?/g, "\n");
  let fence = null;
  for (const line of before.split("\n")) {
    if (fence) { if (mmFenceClose(line, fence)) fence = null; }
    else fence = mmFenceOpen(line);
  }
  return !!fence;
}
function mmWrapPastedText(plain, fullText, selStart, selEnd) {
  const norm = String(plain || "").replace(/\r\n?/g, "\n");
  const trimmed = norm.trim();
  if (!/\n[ \t]*\n/.test(trimmed)) return null;
  if (mmParaRanges(trimmed).length <= 1) return null;
  if (mmInsideFence(fullText, selStart)) return null;
  const body = norm.replace(/^\n+|\n+$/g, "");
  let k = 3;
  for (const line of body.split("\n")) {
    const m = line.match(/^ {0,3}(<{3,}|>{3,})[ \t]*$/);
    if (m) k = Math.max(k, m[1].length + 1);
  }
  const before = String(fullText || "").slice(0, selStart), after = String(fullText || "").slice(selEnd);
  const pre = before && !before.endsWith("\n") ? "\n" : "";
  const post = after && !after.startsWith("\n") ? "\n" : "";
  return `${pre}${"<".repeat(k)}\n${body}\n${">".repeat(k)}${post}`;
}
function mmSelectionOffsets(el) {
  const sel = document.getSelection?.();
  if (!sel || !sel.rangeCount || !el?.contains(sel.anchorNode)) return null;
  try {
    const range = sel.getRangeAt(0);
    if (!el.contains(range.startContainer) || !el.contains(range.endContainer)) return null;
    const r1 = document.createRange();
    r1.selectNodeContents(el); r1.setEnd(range.startContainer, range.startOffset);
    const r2 = document.createRange();
    r2.selectNodeContents(el); r2.setEnd(range.endContainer, range.endOffset);
    return { start: mmReadEditable(r1.cloneContents()).length, end: mmReadEditable(r2.cloneContents()).length };
  } catch { return null; }
}
function mmSelectedText(el) {
  const sel = document.getSelection?.();
  if (!sel || !sel.rangeCount || sel.isCollapsed || !el) return "";
  try {
    const range = sel.getRangeAt(0);
    if (!el.contains(range.startContainer) || !el.contains(range.endContainer)) return "";
    return mmReadEditable(range.cloneContents());
  } catch { return ""; }
}

/* the paragraph (between blank lines) a position falls in: what the dot or ⌘↵ starts a conversation from */
function mmParaAt(v, pos) {
  const ps = mmParaRanges(v);
  return (ps.find((p) => pos >= p.s && pos <= p.e) || [...ps].reverse().find((p) => p.e <= pos) || ps[0] || { t: String(v || "").trim() }).t;
}
async function memoAskAt(w, i, pos, selectedText = "") {
  const b = w.blocks[i];
  const raw = String(selectedText || "").trim() ? selectedText : mmParaAt(b.v, pos);
  const text = mmStripPlain(mmUnwrapPasteFences(raw));
  if (!text) return;
  const host = mmStageHost();
  const res = await host.stAsk(text);
  if (res?.key) { const s = mmStore.get("pga_memo_sent", {}); s[mmSentKey(w, b)] = res.key; mmStore.set("pga_memo_sent", s); memoBody(w, { i, pos }); }
}

/* ------------------------------------------------ saving */
function memoChanged(w) {
  w.dirty = true; memoHead(w); memoStatus(w, "…"); clearTimeout(w.saveT);
  w.saveT = setTimeout(() => memoSave(w), 700);
}
async function memoSave(w) {
  clearTimeout(w.saveT); w.saveT = null; if (!w.dirty) return; w.dirty = false;
  try { const r = await api(`/v1/users/${S.uid}/memos/${w.id}`, { method: "PUT", body: { text: mmText(w.blocks), rev: w.rev } }); w.rev = r.rev; if (!w.dirty) memoStatus(w, L("已保存", "Saved")); }
  catch (err) {
    w.dirty = true;
    if (/another window/.test(err.message)) { toast(L("这个备忘在另一个窗口改过了：已载入那边的版本", "This memo changed in another window: loaded that version")); const r = await api(`/v1/users/${S.uid}/memos/${w.id}`).catch(() => null); if (r) { w.rev = r.rev; w.blocks = mmParse(r.text); w.dirty = false; memoBody(w); memoHead(w); } }
    else memoStatus(w, err.message);
  }
}
window.addEventListener("beforeunload", () => MM.wins.forEach((w) => { if (w.dirty) fetch(`/v1/users/${S.uid}/memos/${w.id}`, { method: "PUT", keepalive: true, headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: mmText(w.blocks), rev: w.rev }) }); }));

/* ------------------------------------------------ pictures and references */
const memoReadFile = (f) => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = no; r.readAsDataURL(f); });
async function memoImages(w, files, at) {
  for (const f of files) {
    if (f.size > 12e6) { toast(L("图片超过 12 MB", "The picture is over 12 MB")); continue; }
    try { const r = await api(`/v1/users/${S.uid}/memo-images`, { body: { data: await memoReadFile(f) } }); memoInsert(w, at, { t: "img", v: r.name }); at++; }
    catch (e) { toast(e.message); }
  }
}
function memoInsert(w, at, ...bs) {                                // after paragraph `at`; an empty text paragraph there is replaced
  const cur = w.blocks[at];
  if (cur && cur.t === "text" && !cur.v.trim()) { w.blocks.splice(at, 1, ...bs); at--; } else w.blocks.splice(at + 1, 0, ...bs);
  if (w.blocks[w.blocks.length - 1].t !== "text") w.blocks.push({ t: "text", v: "" });
  memoBody(w); memoChanged(w);
}
function memoRefs(dt) {
  try { const j = dt.getData("application/x-pga-ref"); if (j) return [JSON.parse(j)]; } catch {}
  const t = dt.getData("text/plain") || "", out = [], re = /([^\n]*?)\s*pga:\/\/(\w+)\/(\S+)/g; let m;
  while ((m = re.exec(t))) {
    if (m[2] === "clip") {
      try { const r = JSON.parse(localStorage.getItem("pga_conversation_clips") || "{}")[m[3]]; if (r) out.push(r); } catch {}
    } else {
      try { out.push({ kind: m[2], key: decodeURIComponent(m[3]), title: m[1].trim() }); } catch {}
    }
  }
  return out;
}
function memoSplitAt(w, i, ed) {                                // a picture pasted mid-text goes where the cursor is: the text splits around it
  const b = w.blocks[i], pos = mmCaretOffset(ed) ?? b?.v?.length ?? 0; if (b?.t !== "text") return i;
  const head = b.v.slice(0, pos).replace(/\s+$/, ""), tail = b.v.slice(pos).replace(/^\s+/, "");
  if (!head || !tail) return head ? i : i - 1 < 0 ? (b.v = tail, w.blocks.splice(i, 0, { t: "text", v: "" }), i) : i - 1;
  b.v = head; w.blocks.splice(i + 1, 0, { t: "text", v: tail }); return i;
}
function mmInsertPlainText(ed, text) {
  const sel = document.getSelection?.();
  if (!sel || !sel.rangeCount || !ed.contains(sel.anchorNode)) mmPlaceCaretEnd(ed);
  const s = document.getSelection?.();
  if (!s || !s.rangeCount) return;
  const r = s.getRangeAt(0);
  r.deleteContents();
  const tn = document.createTextNode(String(text || "").replace(/\r\n?/g, "\n"));
  r.insertNode(tn);
  const after = document.createRange();
  after.setStart(tn, tn.nodeValue.length);
  after.collapse(true);
  s.removeAllRanges();
  s.addRange(after);
}
function memoPaste(w, i, e) {
  const dt = e.clipboardData; if (!dt) return;
  const ed = e.currentTarget;
  const refs = memoRefs(dt);
  const imgs = [...dt.files].filter((f) => f.type.startsWith("image/"));
  if (imgs.length && !dt.getData("text/plain") && !refs.length) {
    e.preventDefault();
    i = memoSplitAt(w, i, ed);
    memoImages(w, imgs, i);
    return;
  }
  if (refs.length) {
    e.preventDefault();
    const sel = document.getSelection?.();
    const host = mmStageHost();
    for (const r of refs) {
      const range = sel?.rangeCount && ed.contains(sel.anchorNode) ? sel.getRangeAt(0) : (() => { const nr = document.createRange(); nr.selectNodeContents(ed); nr.collapse(false); return nr; })();
      const isMgr = r.kind === "conv" && String(r.key || "").startsWith("chat:pm-");
      const node = isMgr ? host.ST?.nodes?.find((n) => n.key === r.key && n.managerProject) : null;
      const kind = isMgr && node?.managerProject ? "mgr" : r.kind;
      const key = isMgr && node?.managerProject ? encodeURIComponent(node.managerProject) : r.key;
      const title = mmCleanTitle(r.title || r.key);
      mmInsertChipNode(ed, range, kind, key, title);
      host.stEnsureMark?.(node || mmDecodeRef(kind, key, title));
    }
    w.blocks[i].v = mmReadEditable(ed);
    mmEnsureSentinel(ed);
    memoChanged(w);
    memoSyncMentions();
    return;
  }
  const plain = dt.getData("text/plain");
  if (plain) {
    e.preventDefault();
    const full = mmReadEditable(ed);
    const offs = mmSelectionOffsets(ed);
    const start = offs ? offs.start : (mmCaretOffset(ed) ?? full.length);
    const end = offs ? offs.end : start;
    const wrapped = mmWrapPastedText(plain, full, start, end);
    mmInsertPlainText(ed, wrapped || plain);
    w.blocks[i].v = mmReadEditable(ed);
    mmEnsureSentinel(ed);
    memoChanged(w);
    memoFooter(w);
    if (wrapped && typeof toast === "function") toast(L("已将粘贴的多段内容合并为单条输入（删去 <<< >>> 可拆分）", "Kept pasted paragraphs as one input (remove <<< >>> to split)"));
  }
}

/* ⌘C on a conversation or document anywhere in the app copies a reference to it */
document.addEventListener("mouseover", (e) => { MM.hover = e.target; }, true);
function memoCopyRef() {
  if (getSelection().toString()) return null;
  const a = document.activeElement; if (a && (/^(TEXTAREA|INPUT|SELECT)$/.test(a.tagName) || a.isContentEditable)) return null;
  if (MM_EMBED) {                                                  // inside a conversation window: that conversation
    const key = typeof S !== "undefined" ? S.chat : null; if (!key) return null;
    let title = ""; try { title = window.parent.stTitle?.(key) || ""; } catch {}
    return { kind: "conv", key, title: title || document.querySelector("#chead h1")?.textContent || key };
  }
  const h = MM.hover?.closest?.("[data-ritem]"); if (h) return { kind: "conv", key: h.dataset.ritem, title: h.getAttribute("title")?.split(" · ")[0] || h.querySelector("b")?.textContent || h.dataset.ritem };
  const d = MM.hover?.closest?.("[data-doc]"); if (d && d.dataset.doc) return { kind: "doc", key: d.dataset.doc, title: (d.querySelector(".t,b,.ti")?.textContent || d.textContent || "").trim().split("\n")[0].slice(0, 60) };
  if (typeof ST !== "undefined" && S.view === "stage") { const n = ST.nodes.find((x) => x.id === ST.focus && x.type === "win" && x.key); if (n) return { kind: "conv", key: n.key, title: stTitle(n.key) }; }
  if (S.view === "chats" && S.chat) return { kind: "conv", key: S.chat, title: document.querySelector("#chead h1")?.textContent || S.chat };
  return null;
}
document.addEventListener("copy", (e) => {
  const r = memoCopyRef(); if (!r || !e.clipboardData) return;
  if (r.kind === "conv" && S.chatTurns?.[r.key]) {
    r.turns = [...(S.chatCtx?.[r.key]?.context || []), ...S.chatTurns[r.key]]
      .map((t) => ({ role: t.role === "user" ? "user" : "assistant", text: String(t.text || "") }));
  }
  const clipId = window.crypto.randomUUID();
  // Plain-text fallback works across iframe/browser clipboard MIME filtering.
  try {
    const cache = JSON.parse(localStorage.getItem("pga_conversation_clips") || "{}");
    cache[clipId] = r;
    localStorage.setItem("pga_conversation_clips", JSON.stringify(Object.fromEntries(Object.entries(cache).slice(-8))));
    r.clipId = clipId;
  } catch {}
  e.preventDefault();
  e.clipboardData.setData("text/plain", r.clipId ? `${r.title} pga://clip/${r.clipId}` : `${r.title} pga://${r.kind}/${encodeURIComponent(r.key)}`);
  e.clipboardData.setData("application/x-pga-ref", JSON.stringify(r));
  try { (MM_EMBED ? window.parent : window).toast(L(`已复制「${String(r.title).slice(0, 20)}」的引用：到另一对话输入框或备忘里粘贴`, `Copied a reference to “${String(r.title).slice(0, 20)}”: paste in another chat or memo`)); } catch {}
});

function memoOpenRef(b) {
  const host = mmStageHost();
  const ref = mmDecodeRef(b.kind, b.key, b.title);
  const live = mmFindLiveNode(host, ref);
  const mark = host.stFindMark?.(live || ref);
  if (mark && typeof host.stReturnToMark === "function") {
    host.stReturnToMark(mark);
    return;
  }
  if (live) {
    if (host.S?.view !== "stage") host.show?.("stage");
    if (live.managerParked) host.stPmActivate?.(live);
    live.mini = false;
    host.stFocus?.(live.id, true);
    host.stShow?.(live.id, true);
    return;
  }
  if (ref.kind === "conv") { if (host.S?.view !== "stage") host.show?.("stage"); host.stOpen?.(ref.key); }
  else if (ref.kind === "mgr") { host.mgOpen?.(ref.project); }
  else if (ref.kind === "file") { host.stOpenFile?.(ref.path, null, host.S?.uid, ref.web); }
  else if (ref.kind === "memo") { host.memoShow?.(ref.key); }
  else if (ref.kind === "doc") { host.showDoc?.(ref.key); }
  else if (ref.kind === "pad") { if (host.S?.view !== "stage") host.show?.("stage"); host.stPadOpen?.(); }
  else toast(b.kind + "://" + b.key);
}

/* ------------------------------------------------ menus, list, clicks */
function memoMenu(x, y, html) {
  document.querySelector(".memomenu")?.remove();
  const m = document.createElement("div"); m.className = "memomenu card"; m.innerHTML = html; document.body.appendChild(m);
  m.style.left = Math.min(x, innerWidth - m.offsetWidth - 8) + "px"; m.style.top = Math.min(y, innerHeight - m.offsetHeight - 8) + "px"; m.style.zIndex = MM.z + 5; return m;
}
function memoMentionMenu(w, chip, x, y) {
  const host = mmStageHost();
  const ref = mmDecodeRef(chip.dataset.kind, chip.dataset.key, chip.dataset.title);
  const live = mmFindLiveNode(host, ref);
  const mark = host.stFindMark?.(live || ref);
  const items = [
    `<button data-mmact="open">↗ ${L("跳转到该页面", "Jump to page")}</button>`,
    mark
      ? `<button data-mmact="unmark">✕ ${L(`移除标记 ${mark.digit}`, `Remove mark ${mark.digit}`)}</button>`
      : `<button data-mmact="mark">⚑ ${L("添加标记", "Add mark")}</button>`,
    `<button data-mmact="del" class="bad">✕ ${L("解除绑定", "Remove binding")}</button>`,
  ].join("");
  const m = memoMenu(x, y, items);
  m.addEventListener("click", async (e) => {
    const a = e.target.closest("[data-mmact]")?.dataset.mmact; if (!a) return; m.remove();
    if (a === "open") {
      memoOpenRef({ kind: chip.dataset.kind, key: chip.dataset.key, title: chip.dataset.title });
    } else if (a === "unmark" && mark) {
      host.stDeleteMark?.(mark);
      memoSyncMentions();
    } else if (a === "mark") {
      const mr = await mmEnsureMarkForItem(host, { ...ref, node: live });
      if (mr?.full) toast(L("1–5 号标记已满，可先删除旧标记", "Marks 1–5 are full; delete an existing mark first"));
      else if (mr?.mark) toast(L(`已添加标记 ${mr.mark.digit}`, `Added mark ${mr.mark.digit}`));
      memoSyncMentions();
    } else if (a === "del") {
      const ed = chip.closest(".mtext");
      const bi = Number(ed?.dataset.mta);
      chip.remove();
      if (ed && !Number.isNaN(bi)) { w.blocks[bi].v = mmReadEditable(ed); memoChanged(w); memoFooter(w); }
    }
  });
}
function memoDotMenu(w, i, btn) {
  const b = w.blocks[i], r = btn.getBoundingClientRect(), k = mmStore.get("pga_memo_sent", {})[mmSentKey(w, b)];
  const empty = b.t === "text" && !b.v.trim();
  const ed = b.t === "text" ? w.el?.querySelector(`[data-mta="${i}"]`) : null;
  const selText = b.t === "text" ? (mmSelectedText(ed) || w.selection?.[i] || "").trim() : "";
  const items = [
    b.t === "img" ? "" : empty ? "" : `<button data-mact="ask">💬 ${selText ? L("用选中内容开新对话", "Start a conversation from selection") : L("用这一段开新对话", "Start a conversation from this")}</button>`,
    k ? `<button data-mact="open">↗ ${L("打开之前开的那段对话", "Open the conversation started from it")}</button>` : "",
    b.t === "ref" ? `<button data-mact="follow">↗ ${L("打开这条引用", "Open this reference")}</button>` : "",
    `<button data-mact="add">＋ ${L("下面加一段", "Add a paragraph below")}</button>`,
    `<button data-mact="del" class="bad">✕ ${L("删除这一段", "Delete this paragraph")}</button>`].join("");
  const m = memoMenu(r.right + 4, r.top - 4, items);
  m.addEventListener("click", async (e) => {
    const a = e.target.closest("[data-mact]")?.dataset.mact; if (!a) return; m.remove();
    if (a === "del") { w.blocks.splice(i, 1); if (!w.blocks.length) w.blocks.push({ t: "text", v: "" }); memoBody(w); memoChanged(w); }
    else if (a === "add") { w.blocks.splice(i + 1, 0, { t: "text", v: "" }); memoBody(w, { i: i + 1 }); }
    else if (a === "follow") memoOpenRef(b);
    else if (a === "open") { const host = mmStageHost(); if (host.S?.view !== "stage") host.show?.("stage"); host.stOpen?.(k); }
    else if (a === "ask") {
      const text = b.t === "ref" ? L(`关于「${b.title}」：`, `About “${b.title}”: `) : mmStripPlain(mmUnwrapPasteFences(selText || mmParaAt(b.v, w.caret?.[i] ?? 0)));
      if (!text) return;
      const host = mmStageHost();
      const res = await host.stAsk(text);
      if (res?.key) { const s = mmStore.get("pga_memo_sent", {}); s[mmSentKey(w, b)] = res.key; mmStore.set("pga_memo_sent", s); memoBody(w); }
    }
  });
}
async function memoList(btn) {
  const rect0 = btn.getBoundingClientRect(), trigger = document.querySelector("#stmore summary");
  const rect = rect0.width ? rect0 : trigger?.getBoundingClientRect() || rect0;
  window.stMoreClose?.(true);
  let r; try { r = await api(`/v1/users/${S.uid}/memos`); } catch (e) { toast(e.message); return; }
  const rows = r.memos.length ? r.memos.map((x) => `<div class="mrow"><button data-mopen="${x.id}">${esc(x.title || L("（空白备忘）", "(empty memo)"))}<em>${esc(ago ? ago(x.updated || x.ts * 1000) : "")}</em></button><button class="ghost" data-mdel="${x.id}" title="${L("删除（放进回收目录）", "Delete (moved to .trash)")}">✕</button></div>`).join("")
    : `<div class="muted" style="padding:8px 10px">${L("还没有备忘", "No memos yet")}</div>`;
  memoMenu(Math.max(8, rect.right - 280), rect.bottom + 6, rows);
}

function mmFindWinFromTarget(t) {
  const memo = t.closest(".stnode");
  if (memo) return MM.wins.find((x) => "memo-" + x.id === memo.dataset.nid) || null;
  const tabPage = t.closest("[data-mt-page]");
  if (tabPage) return MM.wins.find((x) => x.id === tabPage.dataset.mtPage && x.tabbed) || null;
  return null;
}

async function mmMarkAllInMemo(w) {
  const host = mmStageHost();
  let added = 0, full = false;
  for (const chip of w.el.querySelectorAll(".mmention")) {
    const ref = mmDecodeRef(chip.dataset.kind, chip.dataset.key, chip.dataset.title);
    const live = mmFindLiveNode(host, ref);
    if (host.stFindMark?.(live || ref)) continue;
    const mr = await mmEnsureMarkForItem(host, { ...ref, node: live });
    if (mr?.created) added++;
    else if (mr?.full) { full = true; break; }
  }
  memoSyncMentions();
  if (added && !full) toast(L(`已为 ${added} 个绑定补全标记`, `Added marks for ${added} binding(s)`));
  else if (full) toast(L(`已补全 ${added} 个标记，1–5 号标记已满`, `Added ${added} mark(s); marks 1–5 are full`));
}

document.addEventListener("mousedown", (e) => {
  if (e.target.closest?.("[data-mfoot], [data-mdot]")) e.preventDefault();   // keep caret/selection inside .mtext so ☑ / @ / dot act on it
});

document.addEventListener("contextmenu", (e) => {
  const chip = e.target.closest?.(".mmention");
  if (!chip) return;
  const w = mmFindWinFromTarget(chip);
  if (!w) return;
  e.preventDefault();
  e.stopPropagation();
  memoMentionMenu(w, chip, e.clientX, e.clientY);
});

document.addEventListener("click", async (e) => {
  const t = e.target;
  const mb = t.closest("[data-memo]"); if (mb) { mb.dataset.memo === "new" ? memoNew() : memoList(mb); return; }
  if (!t.closest(".memomenu") && !t.closest("[data-mdot]")) document.querySelector(".memomenu")?.remove();
  if (!t.closest(".mm-pop") && !t.closest(".mtext") && !t.closest("[data-mfoot='at']")) mmClosePop();
  const op = t.closest("[data-mopen]"); if (op) { document.querySelector(".memomenu")?.remove(); memoShow(op.dataset.mopen); return; }
  const dl = t.closest("[data-mdel]"); if (dl) {
    if (!confirm(L("删除这个备忘？（文件会放进回收目录，不会彻底消失）", "Delete this memo? (The file goes to .trash, not erased)"))) return;
    const id = dl.dataset.mdel; await api(`/v1/users/${S.uid}/memos/${id}`, { method: "DELETE" }).catch((er) => toast(er.message));
    const n = ST.nodes.find((x) => x.memo === id); if (n) { MM.wins = MM.wins.filter((x) => x.id !== id); ST.nodes = ST.nodes.filter((x) => x !== n); stRender(); stSave(); } document.querySelector(".memomenu")?.remove(); return;
  }
  const w = mmFindWinFromTarget(t); if (!w) return;

  const footBtn = t.closest("[data-mfoot]");
  if (footBtn) {
    e.preventDefault();
    const act = footBtn.dataset.mfoot;
    if (act === "markall") { await mmMarkAllInMemo(w); return; }
    const sel = document.getSelection?.();
    const activeEd = sel?.anchorNode && w.el.contains(sel.anchorNode) ? (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement)?.closest(".mtext") : null;
    const eds = [...w.el.querySelectorAll(".memob .mtext")], ed = activeEd || eds[eds.length - 1];
    const bi = ed ? Number(ed.dataset.mta) : 0;
    if (!ed) return;
    if (act === "chk") { mmToggleLineCheckbox(w, bi, ed); return; }
    if (act === "at") {
      ed.focus();
      if (!sel || !sel.rangeCount || !ed.contains(sel.anchorNode)) mmPlaceCaretEnd(ed);
      MM.dismissedAt = null;
      mmInsertPlainText(ed, "@");
      w.blocks[bi].v = mmReadEditable(ed);
      memoChanged(w);
      mmUpdatePop(w, bi, ed);
      return;
    }
  }

  const chk = t.closest(".mchk");
  if (chk) {
    e.preventDefault(); e.stopPropagation();
    const next = chk.dataset.mchk === "1" ? "0" : "1";
    chk.dataset.mchk = next;
    chk.setAttribute("aria-checked", next === "1" ? "true" : "false");
    const ed = chk.closest(".mtext"), bi = Number(ed?.dataset.mta);
    if (ed && !Number.isNaN(bi)) { w.blocks[bi].v = mmReadEditable(ed); memoChanged(w); memoFooter(w); }
    return;
  }

  const mdel = t.closest("[data-mmention-del]");
  if (mdel) {
    e.preventDefault(); e.stopPropagation();
    const chip = mdel.closest(".mmention"), ed = chip?.closest(".mtext"), bi = Number(ed?.dataset.mta);
    chip?.remove();
    if (ed && !Number.isNaN(bi)) { w.blocks[bi].v = mmReadEditable(ed); memoChanged(w); memoFooter(w); }
    return;
  }

  const chip = t.closest(".mmention");
  if (chip) {
    e.preventDefault(); e.stopPropagation();
    memoOpenRef({ kind: chip.dataset.kind, key: chip.dataset.key, title: chip.dataset.title });
    return;
  }

  if (t.closest(".memob") && !t.closest(".mtext, button, a, img, .mmention, .mchk")) {             // the page is one sheet: a click off the text writes at the end of the last paragraph
    const eds = [...w.el.querySelectorAll(".memob .mtext")], ed = eds[eds.length - 1];
    if (ed) mmPlaceCaretEnd(ed);
    else { w.blocks.push({ t: "text", v: "" }); memoBody(w, { i: w.blocks.length - 1 }); }
    return;
  }
  const dot = t.closest("[data-mdot]"); if (dot) { memoDotMenu(w, Number(dot.dataset.mdot), dot); return; }
  const rf = t.closest("[data-mref]"); if (rf) { memoOpenRef(w.blocks[Number(rf.dataset.mref)]); return; }
  const im = t.closest(".mb.img img"); if (im) { window.open(im.src, "_blank"); }
});

/* Paste a copied conversation as an explicit, removable reference in the draft.
   Saving a snapshot does not send a message or alter the source conversation. */
document.addEventListener("paste", async (e) => {
  const box = e.target;
  if (!["chatText", "editText"].includes(box.id) || e.defaultPrevented || !e.clipboardData) return;
  const refs = memoRefs(e.clipboardData).filter((r) => r.kind === "conv");
  if (!refs.length) return;
  e.preventDefault();
  if (box._pgaSnapshotPending) return;
  const key = S.chat, start = box.selectionStart, end = box.selectionEnd, before = box.value;
  box._pgaSnapshotPending = true;
  try {
    const labels = [];
    for (const ref of refs.slice(0, 4)) {
      if (!ref.turns?.length) throw Error(L("请先打开原对话，加载完成后再复制", "Open and load the source conversation before copying"));
      const saved = await api(`/v1/users/${S.uid}/conversation-snapshots`, { method: "POST", body: ref });
      const mode = saved.mode === "full" ? L("全文上下文", "Full context") : L("知识库 + 最近 3 轮", "Knowledge base + latest 3 exchanges");
      const title = saved.title.replace(/[\[\]\r\n]/g, " ");
      labels.push(`[引用对话：${title} · ${mode}](pga://snapshot/${saved.id})`);
    }
    if (!box.isConnected || S.chat !== key) { toast(L("目标对话已切换，请在目标输入框重新粘贴", "Chat changed; paste again in the destination")); return; }
    const value = labels.join("\n") + "\n";
    if (box.value === before) box.setRangeText(value, start, end, "end");
    else box.setRangeText(value, box.selectionStart, box.selectionEnd, "end");
    box.dispatchEvent(new Event("input", { bubbles: true }));
    if (typeof autoGrow === "function") autoGrow(box);
    toast(L("已附上对话上下文；可以继续输入问题，或删除引用", "Conversation attached; add a question or remove the reference"));
  } catch (err) { toast(err.message); }
  finally { box._pgaSnapshotPending = false; }
});
// Do not send a question before its pasted context has finished saving.
for (const type of ["keydown", "click"]) document.addEventListener(type, (e) => {
  const sending = type === "keydown" ? e.key === "Enter" && !e.shiftKey && ["chatText", "editText"].includes(e.target.id)
    : e.target.closest?.('#chatSend, #lineSend, #impSend, [data-act="editsend"]');
  if (!sending) return;
  const box = type === "keydown" ? e.target : document.querySelector('#chatText, #editText');
  if (box?._pgaSnapshotPending) {
    e.preventDefault(); e.stopImmediatePropagation();
    toast(L("正在附上对话上下文，请稍等", "Attaching conversation context; please wait"));
  }
}, true);
