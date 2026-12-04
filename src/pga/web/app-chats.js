/* PGA app · everyday chats, lines and the time tree, imported conversations. Plain scripts sharing one global scope, loaded in order by app.html. */
/* ------------------------------------------------ everyday chats, on the time tree */
const chatOf = (k) => (S.chats || []).find((c) => c.key === k);
const hueOf = (x) => { let h = 7; for (const c of String(x)) h = (h * 31 + c.charCodeAt(0)) % 360; return h; };
const CONN = { claude_code: "claude", codex: "codex", hermes: "hermes", workbuddy: "workbuddy", codebuddy: "workbuddy" };
function pollTidy(n = 0) { setTimeout(async () => { await loadTimeline(); if (S.tl?.pending && n < 40) pollTidy(n + 1); else if (n) toast(L("整理完了", "Tidied")); }, 6000); }
async function loadTimeline() {
  try { S.tl = await api(`/v1/users/${S.uid}/timeline?days=120`); } catch { S.tl = S.tl || { sessions: [], lines: {} }; }
  renderTimeline();                                    // the list lives in the rail now: every view shows it
}
const renderChatList = () => renderTimeline();
/* rows go by time; each line holds a lane while it keeps talking (next session within a day); when it comes back later
   it takes a free lane and a path is drawn from where it stopped */
function tlLayout() {
  const T = S.tl || { sessions: [] }, ss = T.sessions || [], rows = [], ROW = 48, DAY = 34;
  const nextOf = new Map(), byLine = new Map();
  ss.forEach((x, i) => { if (!byLine.has(x.line)) byLine.set(x.line, []); byLine.get(x.line).push(i); });
  for (const idx of byLine.values()) idx.forEach((i, k) => nextOf.set(i, idx[k + 1]));
  const held = new Map(), free = [], last = new Map(), segs = [], arcs = [], pts = [];
  let y = 18, lanes = 0, day = "";
  const take = () => { free.sort((a, b) => a - b); return free.length ? free.shift() : lanes++; };
  ss.forEach((x, i) => {
    const d = new Date(x.at), dk = d.toDateString();
    if (dk !== day) { day = dk; rows.push({ day: d, y: y + DAY / 2 }); y += DAY; }
    let lane = held.get(x.line);
    const prev = last.get(x.line);
    if (lane === undefined) { lane = take(); if (prev) arcs.push({ from: prev, line: x.line, toY: y + ROW / 2, toLane: lane }); }
    else if (prev) segs.push({ lane, y1: prev.y, y2: y + ROW / 2, line: x.line });
    const p = { i, lane, y: y + ROW / 2, s: x }; pts.push(p); last.set(x.line, p);
    const nx = nextOf.get(i);
    if (nx !== undefined && new Date(ss[nx].at) - new Date(x.end || x.at) < 24 * 3600e3) held.set(x.line, lane);
    else { held.delete(x.line); free.push(lane); }
    y += ROW;
  });
  return { rows, pts, segs, arcs, lanes: Math.max(1, lanes), H: y + 30 };
}
const tlMode = () => store.get("pga_tl_mode") || "lines";
const tlFolded = () => store.get("pga_tl_fold") === "1";
const TLICON = {   // three lanes running into one, and one opening into three
  gather: `<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M3 2v3c0 2 5 3 5 5v4M13 2v3c0 2-5 3-5 5M8 2v12"/></svg>`,
  spread: `<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M8 2v4c0 2-5 3-5 5v3M8 6c0 2 5 3 5 5v3M8 2v12"/></svg>`,
};
/* gathered: every conversation once (its latest stretch), in time order, on one line */
function tlFoldLayout() {
  const T = S.tl || { sessions: [] }, latest = new Map(), rows = [], pts = [], ROW = 48, DAY = 34;
  for (const x of T.sessions || []) { const p = latest.get(x.item); latest.set(x.item, { s: x, n: (p?.n || 0) + 1, turns: (p?.turns || 0) + (x.turns || 0) }); }
  const xs = [...latest.values()].sort((a, b) => (a.s.end || a.s.at).localeCompare(b.s.end || b.s.at));
  let y = 18, day = "";
  for (const v of xs) {
    const d = new Date(v.s.end || v.s.at), dk = d.toDateString();
    if (dk !== day) { day = dk; rows.push({ day: d, y: y + DAY / 2 }); y += DAY; }
    pts.push({ lane: 0, y: y + ROW / 2, s: { ...v.s, at: v.s.end || v.s.at, turns: v.turns }, n: v.n }); y += ROW;
  }
  const segs = pts.length > 1 ? [{ lane: 0, y1: pts[0].y, y2: pts[pts.length - 1].y, line: "__all__" }] : [];
  return { rows, pts, segs, arcs: [], lanes: 1, H: y + 30, folded: true };
}
/* the gathering: every lane slides onto the first one and the joins fade, then the gathered view takes its place
   (spreading out plays it backwards) */
function tlFoldToggle() {
  const svg = $("#tlSvg"), going = !tlFolded(), dx = (el) => -(+el.dataset.lane || 0) * 18;
  const done = () => { store.set("pga_tl_fold", going ? "1" : ""); renderTimeline();
    const s2 = $("#tlSvg"), w = $(".tlwrap"); if (!s2) return;
    if (w) w.scrollTop = S.dir !== "down" ? 0 : w.scrollHeight;          // the two layouts differ in height: back to the latest
    if (going) { s2.classList.add("tlin"); setTimeout(() => s2.classList.remove("tlin"), 500); return; }
    const els = s2.querySelectorAll("[data-lane]"); s2.classList.add("tlspread");
    els.forEach((el) => { el.style.transform = `translateX(${dx(el)}px)`; });
    requestAnimationFrame(() => requestAnimationFrame(() => { els.forEach((el) => { el.style.transform = ""; }); setTimeout(() => s2.classList.remove("tlspread"), 520); })); };
  if (!svg || !going) { done(); return; }
  svg.classList.add("tlgather");
  svg.querySelectorAll("[data-lane]").forEach((el) => { el.style.transform = `translateX(${dx(el)}px)`; });
  setTimeout(done, 460);
}
document.addEventListener("click", (e) => { if (e.target.closest("#tlFold")) { e.preventDefault(); tlFoldToggle(); } });
function renderTimeline() { if (tlMode() === "lines") renderLines(); else renderTimeAxis(); }
const tlHead = () => `<div class="ch"><button class="ghost sm" data-act="search" title="${L("搜索所有对话", "Search everything")} (${MOD === "⌘" ? "⌘S / Ctrl+S" : "Ctrl+S"})">${I.search}</button><span class="seg"><button class="${tlMode() === "lines" ? "on" : ""}" data-tlmode="lines">${L("按线", "Lines")}</button><button class="${tlMode() === "time" ? "on" : ""}" data-tlmode="time">${L("按时间", "Time")}</button></span>${tlMode() === "time" ? `<button class="sm ghost tlfoldb ${tlFolded() ? "on" : ""}" id="tlFold" title="${tlFolded() ? L("展开回一条条线", "Spread back into lines") : L("把所有对话收拢到一条线上，每段对话一个点，快速挑一段", "Gather every conversation onto one line, one point each, to pick one quickly")}" aria-label="${tlFolded() ? L("展开", "Spread") : L("收拢", "Gather")}">${tlFolded() ? TLICON.spread : TLICON.gather}</button>` : ""}<span class="grow"></span>
  <button class="sm ghost" id="tlImport" title="${L("导入别的应用里的对话，并把它们整理到一条条线上", "Bring in conversations from other apps and tidy them into lines")}">${L("导入与整理", "Import & tidy")}</button><button class="sm" id="newChat">${L("＋ 新对话", "+ New chat")}</button>${typeof memoBtns === "function" ? memoBtns() : ""}</div>`;
/* one row per line (one piece of ongoing work), the latest first; the strip under it marks the days it was active */
function renderLines() {
  const box = $("#clist"); if (!box) return;
  const T = S.tl, nArch = (S.allChats || []).filter((c) => c.archived).length + (T?.hidden || []).length;
  if (!T) { box.innerHTML = tlHead() + `<div class="empty">…</div>`; return; }
  const by = new Map();
  for (const x of T.sessions || []) {
    const g = by.get(x.line) || { id: x.line, items: new Set(), agents: new Set(), days: new Set(), first: x.at, last: x.end || x.at, turns: 0 };
    g.items.add(x.item); if (x.agent && x.agent !== "-") g.agents.add(x.kind === "tree" ? L("树", "tree") : x.agent);
    g.days.add(x.at.slice(0, 10)); g.turns += x.turns || 0; if ((x.end || x.at) > g.last) g.last = x.end || x.at; if (x.at < g.first) g.first = x.at;
    by.set(x.line, g);
  }
  const rows = [...by.values()].sort((a, b) => (a.last < b.last ? 1 : -1)), DAYS = 60, today = new Date(); today.setHours(0, 0, 0, 0);
  const col = (line) => { const m = T.lines[line] || {}; return m.kind === "single" ? "var(--dim)" : `hsl(${hueOf(line)} 55% 58%)`; };
  const strip = (g) => { let r = ""; for (const d of g.days) { const k = Math.round((today - new Date(d + "T00:00:00")) / 864e5); if (k >= 0 && k < DAYS) r += `<rect x="${DAYS - 1 - k}" y="0" width="1" height="4"/>`; }
    return `<svg class="strip" viewBox="0 0 ${DAYS} 4" preserveAspectRatio="none" style="fill:${col(g.id)}"><rect class="bg" x="0" y="1.6" width="${DAYS}" height=".8"/>${r}</svg>`; };
  const keep = $(".lrows", box)?.scrollTop, now = Date.now(), W = (g) => (T.lines[g.id] || {}).weight || 0;
  /* drawn like the time view: a dot (bigger = weightier), the title, one quiet line of facts, the strip of active days */
  const row = (g) => { const m = T.lines[g.id] || {}, r = Math.max(3.5, Math.min(8, 3 + W(g) * .9));
    const facts = [m.kind !== "single" ? L(...(LK[m.kind] || LK.single)) : "", L(`${g.items.size} 段`, `${g.items.size} conv.`), g.days.size > 1 ? L(`${g.days.size} 天`, `${g.days.size} days`) : "",
      m.chars ? L(`你写了 ${kfmt(m.chars)} 字`, `you wrote ${kfmt(m.chars)} chars`) : "", [...g.agents].slice(0, 2).join(", "), ago(g.last)].filter(Boolean).join(" · ");
    return `<div class="lrow ${S.tlLine === g.id ? "on" : ""}" data-tline="${esc(g.id)}"><svg class="ldot" width="18" height="18"><circle cx="9" cy="9" r="${r.toFixed(1)}" style="stroke:${col(g.id)}"/></svg>
      <div class="lbody"><div class="lt">${esc(m.title || "")}</div><div class="lm">${esc(facts)}</div>${g.days.size > 1 ? strip(g) : ""}</div></div>`; };
  const pins = T.pinned || [], rest = rows.filter((g) => !pins.includes(g.id)), P = pins.map((id) => rows.find((g) => g.id === id)).filter(Boolean);
  const long = rest.filter((g) => (T.lines[g.id] || {}).kind !== "single" && g.days.size >= 2).sort((a, b) => W(b) - W(a));
  const recent = rest.filter((g) => !long.includes(g) && now - new Date(g.last) < 7 * 864e5);
  const older = rest.filter((g) => !long.includes(g) && !recent.includes(g)).sort((a, b) => W(b) - W(a)), MORE = 6;
  const grp = (title, hint, xs) => (xs.length ? `<div class="lgrp">${title}<span>${hint}</span></div>${xs.map(row).join("")}` : "");
  box.innerHTML = tlHead() + `<div class="lrows">${grp(L("置顶", "Pinned"), "", P)}
    ${grp(L("长期的事", "Long-running"), L("按分量：持续多久、回来几天、你写了多少", "by weight: how long, how many days, how much you wrote"), long)}
    ${grp(L("最近 7 天", "Last 7 days"), "", recent)}
    ${older.length ? `<div class="lgrp">${L("更早的零散对话", "Older one-offs")}<span>${L("按分量", "by weight")}</span></div>${(S.showLoose ? older : older.slice(0, MORE)).map(row).join("")}
      ${older.length > MORE ? `<div class="lgrp fold" id="looseToggle">${S.showLoose ? L("收起", "Show fewer") : L(`还有 ${older.length - MORE} 段 ▾`, `${older.length - MORE} more ▾`)}</div>` : ""}` : ""}</div>
    <div class="tlfoot">${T.pending ? `<span>${L("正在整理…", "Tidying…")}</span>` : T.organized_at ? `<span>${L("上次整理 ", "Tidied ")}${esc(ago(T.organized_at))}</span>` : ""}<span class="dimt">${L(`细条：最近 ${DAYS} 天里活跃的日子`, `Strip: active days in the last ${DAYS}`)}</span>${nArch ? `<a href="#" id="archList">${L(`已归档 ${nArch}`, `${nArch} archived`)}</a>` : ""}</div>`;
  if (keep != null) $(".lrows", box).scrollTop = keep;
}
function renderTimeAxis() {
  const box = $("#clist"); if (!box) return;
  const T = S.tl, nArch = (S.allChats || []).filter((c) => c.archived).length + (T?.hidden || []).length;
  const head = tlHead();
  if (!T) { box.innerHTML = head + `<div class="empty">…</div>`; return; }
  if (!(T.sessions || []).length) { box.innerHTML = head + `<div class="empty" style="padding:20px 14px">${L("最近还没有对话。", "No conversations lately.")}</div>`; return; }
  const G = tlFolded() ? tlFoldLayout() : tlLayout(), W = Math.max(320, box.clientWidth || 360), LX = (l) => 22 + l * 18, labelX = LX(Math.min(G.lanes, 12)) + 10;
  const flip = S.dir !== "down", Y = (y) => (flip ? G.H - y : y), maxCh = Math.max(8, Math.floor((W - labelX - 14) / 12.5));
  const sel = S.tlSel, selLine = S.tlLine || (T.sessions.find((x) => x.item === sel) || {}).line, dimOf = (line) => (selLine ? (line === selLine ? "on" : "dim") : "");
  const col = (line) => { if (line === "__all__") return "var(--muted)"; const m = T.lines[line] || {}; return m.kind === "single" ? "var(--dim)" : `hsl(${hueOf(line)} 55% 58%)`; };
  let g = "";
  for (const r of G.rows) g += `<text class="tlday" x="${labelX}" y="${Y(r.y) + 4}">${esc(r.day.toLocaleDateString(EN ? "en-GB" : "zh-CN", { month: "short", day: "numeric", weekday: "short" }))}</text><line class="tlrule" x1="${labelX + 84}" x2="${W - 10}" y1="${Y(r.y)}" y2="${Y(r.y)}"/>`;
  let hits = "";                                                   // wide invisible strokes: a click on a line picks the line
  for (const sg of G.segs) { const at = `x1="${LX(sg.lane)}" x2="${LX(sg.lane)}" y1="${Y(sg.y1)}" y2="${Y(sg.y2)}"`;
    g += `<line class="tlseg ${G.folded ? "all" : dimOf(sg.line)}" data-lane="${sg.lane}" ${at} style="stroke:${col(sg.line)}"/>`;
    if (!G.folded) hits += `<line class="tlhit" data-tline="${esc(sg.line)}" ${at}><title>${esc(T.lines[sg.line]?.title || "")}</title></line>`; }
  for (const a of G.arcs) { const x1 = LX(a.from.lane), y1 = Y(a.from.y), x2 = LX(a.toLane), y2 = Y(a.toY), dy = (y2 - y1) * .5;
    const d = `M ${x1} ${y1} C ${x1 + 18} ${y1 + dy * .25}, ${x2 + 18} ${y2 - dy * .25}, ${x2} ${y2}`;
    g += `<path class="tlarc ${dimOf(a.line)}" data-lane="${a.toLane}" d="${d}" style="stroke:${col(a.line)}"/>`;
    hits += `<path class="tlhit" data-tline="${esc(a.line)}" d="${d}"><title>${esc(L("接着之前的对话：", "Picks up: ") + (T.lines[a.line]?.title || ""))}</title></path>`; }
  g += hits;
  for (const p of G.pts) {
    const x = p.s, r = Math.max(3.5, Math.min(7.5, 3 + Math.sqrt(x.turns || 1) * .7)), on = x.item === sel, line = T.lines[x.line] || {};
    const t = x.title || L("（没有标题）", "(untitled)"), short = t.length > maxCh ? t.slice(0, maxCh - 1) + "…" : t;
    const when2 = new Date(x.at).toLocaleTimeString(EN ? "en-GB" : "zh-CN", { hour: "2-digit", minute: "2-digit" });
    const meta = [when2, x.kind === "tree" ? L("树", "tree") : x.agent && x.agent !== "-" ? x.agent : "", line.kind !== "single" ? "· " + line.title : "", x.turns > 1 ? L(`${x.turns} 轮`, `${x.turns} turns`) : "",
      p.n > 1 ? L(`${p.n} 段`, `${p.n} stretches`) : ""].filter(Boolean).join(" ");
    g += `<g class="tlpt ${x.kind} ${on ? "on" : ""} ${selLine && x.line !== selLine && !G.folded ? "dim" : ""}" data-ts="${esc(x.id)}"><circle data-lane="${p.lane}" cx="${LX(p.lane)}" cy="${Y(p.y)}" r="${r.toFixed(1)}" style="${line.kind !== "single" ? `stroke:${col(x.line)}` : ""}"/>
      <text x="${labelX}" y="${Y(p.y) - 1}">${esc(short)}<tspan class="tm" x="${labelX}" dy="14">${esc(meta.length > maxCh * 1.4 ? meta.slice(0, Math.floor(maxCh * 1.4)) + "…" : meta)}</tspan></text></g>`;
  }
  const keep = $(".tlwrap", box)?.scrollTop;
  box.innerHTML = head + `<div class="tlwrap"><svg id="tlSvg" width="${W}" height="${G.H}" viewBox="0 0 ${W} ${G.H}">${g}</svg></div>`
    + `<div class="tlfoot">${T.pending ? `<span>${L("正在整理…", "Tidying…")}</span>` : T.organized_at ? `<span>${L("上次整理 ", "Tidied ")}${esc(ago(T.organized_at))}</span>` : ""}${nArch ? `<a href="#" id="archList">${L(`已归档 ${nArch}`, `${nArch} archived`)}</a>` : ""}</div>`;
  const w = $(".tlwrap", box);
  if (!S.tlScrolled) { S.tlScrolled = true; if (w) w.scrollTop = flip ? 0 : w.scrollHeight; } else if (w && keep != null) w.scrollTop = keep;
}
const tlSess = (id) => (S.tl?.sessions || []).find((x) => x.id === id);
function openSession(id) {
  const x = tlSess(id); if (!x) return;
  S.tlSel = x.item; S.tlLine = x.line; S.lineOpen = false; loadLine(x.line);
  const many = new Set((S.tl?.sessions || []).filter((y) => y.line === x.line).map((y) => y.item)).size > 1;
  if (many) { S.lineView = x.line; S.focusItem = x.item; S.focusDone = false; S.chat = null; S.imp = null; S.treeItem = null; renderTimeline(); renderChat(); return; }
  S.lineView = null;
  if (x.kind === "tree") { S.chat = null; S.imp = null; S.treeItem = x; renderTimeline(); renderChat(); return; }
  S.treeItem = null;
  if (x.kind === "chat") { S.imp = null; S.chat = x.item; history.replaceState(null, "", qs()); renderTimeline(); renderChat(); loadChat(S.chat); return; }
  S.chat = null; S.imp = { cid: x.ref.conversation, key: x.item, line: x.line }; renderTimeline(); renderChat(); loadImported(x.ref.conversation);
}
/* a click on a line: the line and all its points light up; the card shows the whole line, its latest conversation below */
function pickLine(id) {
  const xs = (S.tl?.sessions || []).filter((x) => x.line === id); if (!xs.length) return;
  openSession(xs[xs.length - 1].id);
  if (S.lineView === id) S.focusItem = "__end__";              // a whole line opens at its latest words
}
/* a whole line as one dialogue: its conversations in time order, a divider before each (which app, which day) */
S.impCache = {}; S.nodeNotes = {};
function itemNotes(x) {
  if (x.kind === "chat") { const t = S.chatTurns[x.key]; return t && t.flatMap((u) => u.role === "user" ? [{ agent: "you", kind: "question", text: u.text, at: u.at, data: {} }]
    : [{ agent: u.agent && u.agent !== "-" ? u.agent : "AI", kind: "answer", text: u.text || (u.error ? "⚠ " + u.error : ""), at: u.at, data: {} }]); }
  if (x.kind === "import") { const d = S.impCache[x.ref.conversation]; return d && [{ kind: "conversation", agent: d.agent, text: `${d.title}\n${d.excerpt}`, at: d.started_at || d.updated_at, data: { messages: d.messages, project: d.project } }]; }
  const d = S.nodeNotes[x.ref.node]; return d && (d.notes || []).slice(-30);
}
function loadLineItems(d) {
  const todo = d.items.filter((x) => itemNotes(x) == null && !x._loading); let i = 0;
  const next = async () => { const x = todo[i++]; if (!x) return; x._loading = true;
    try {
      if (x.kind === "chat") S.chatTurns[x.key] = (await api(`/v1/users/${S.uid}/chats/${encodeURIComponent(x.key)}`)).turns;
      else if (x.kind === "import") S.impCache[x.ref.conversation] = await api(`/v1/users/${S.uid}/imported/${x.ref.conversation}`);
      else S.nodeNotes[x.ref.node] = await api(`/v1/thought-nodes/${x.ref.node}?full=true`);
    } catch { if (x.kind === "chat") S.chatTurns[x.key] = []; else if (x.kind === "import") S.impCache[x.ref.conversation] = { title: x.title, excerpt: "", agent: x.agent }; else S.nodeNotes[x.ref.node] = { notes: [] }; }
    if (S.lineView === d.line) renderLineDialog(); return next(); };
  for (let k = 0; k < 4; k++) next();
}
/* a whole line as ONE dialogue, every message in time order whichever conversation it came from; a slim label marks
   where the speaker's conversation changes. Imported conversations only keep excerpts: their opening turns sit at the
   time they started, the closing ones at their last update. Click a label (or a message) to carry on that conversation. */
function lineEntries(d) {
  const out = [];
  d.items.forEach((x, n) => {
    if (x.kind === "chat") (S.chatTurns[x.key] || []).forEach((t, i) => out.push({ at: t.at || x.first, x, n, i, turn: t }));
    else if (x.kind === "import") {
      const c = S.impCache[x.ref.conversation]; if (!c) return;
      if ((c.turns || []).length) {               // read in full: every turn at its own time
        c.turns.filter((t) => t.role !== "aside").forEach((t, i) => out.push({ at: t.at || c.started_at || x.first, x, n, i, conv: { who: t.role === "user" ? "user" : "agent", text: t.text }, agent: c.agent }));
        return;
      }
      let late = false;
      PGATree.convTurns(c.excerpt || "").forEach((t, i) => { if (t.gap) { late = true; out.push({ at: c.updated_at || x.last, x, n, i, gap: t.gap }); return; }
        out.push({ at: late ? c.updated_at || x.last : c.started_at || x.first, x, n, i, conv: t, agent: c.agent }); });
    } else ((S.nodeNotes[x.ref.node] || {}).notes || []).slice(-30).forEach((m, i) => out.push({ at: m.at || x.first, x, n, i, note: m }));
  });
  return out.sort((a, b) => (a.at < b.at ? -1 : a.at > b.at ? 1 : a.n - b.n || a.i - b.i));
}
function renderLineDialog() {
  const id = S.lineView, d = S.lineD?.[id], m = S.tl?.lines?.[id] || {};
  $("#chead").innerHTML = `<span class="kind">${L(...(LK[m.kind] || LK.single))}</span><h1>${esc(m.title || d?.title || "")}</h1>${d ? `<span class="pill">${L(`${d.items.length} 段对话 · 按时间排`, `${d.items.length} conversations · by time`)}</span>` : ""}` + headActs();
  if (!d) { $("#cdlgIn").innerHTML = `<div class="empty">…</div>`; $("#ccomp").innerHTML = ""; return; }
  loadLineItems(d);
  const wrap = $("#cdlg"), keep = wrap.dataset.line === id ? wrap.scrollTop : null, loading = d.items.filter((x) => itemNotes(x) == null).length;
  if (!S.lineTarget || !d.items.some((x) => x.key === S.lineTarget)) S.lineTarget = d.items[d.items.length - 1].key;
  if (typeof chatChoiceRestore === "function") chatChoiceRestore(S.lineTarget);
  const es = lineEntries(d);
  let html = "", prev = null, buf = [];
  const flush = () => { if (!buf.length) return; const x = buf[0].x;
    if (x.kind === "chat") html += chatTurnsHtml(buf.map((e) => e.turn), x.key);
    else if (x.kind === "import") {             // one stretch at a time, so a time shows only where there was a pause
      let run = [];
      const put = () => { if (run.length) html += `<div style="display:contents" data-file-key="${esc(x.key)}">${PGATree.chat(run, { md, name: (m) => m.agent })}</div>`; run = []; };
      for (const e of buf) {
        if (e.gap) { put(); html += `<div class="ctime">${esc(e.gap)}</div>`; continue; }
        run.push(e.conv.who === "user" ? { agent: "you", kind: "question", text: e.conv.text, at: e.at, data: {} } : { agent: e.agent || "AI", kind: "answer", text: e.conv.text, at: e.at, data: {} });
      }
      put();
    }
    else html += PGATree.chat(buf.map((e) => e.note), { md });
    buf = []; };
  for (const e of es) {
    if (!prev || prev.x.key !== e.x.key || new Date(e.at) - new Date(prev.at) > 6 * 3600e3) {
      flush();
      const x = e.x, app = x.kind === "tree" ? L("树上的分支", "tree branch") : x.kind === "chat" ? "PGA" : x.agent, on = x.key === S.lineTarget;
      html += `<div class="lseg ${on ? "on" : ""}" data-ltarget="${esc(x.key)}" title="${L("点一下：接着这段对话说", "Click: carry on this conversation")}"><i style="background:hsl(${hueOf(x.key)} 55% 58%)"></i><b>${esc(x.title.slice(0, 60))}</b><span>${esc(app)} · ${esc(when(e.at))}</span><em>${on ? L("正在接着这段", "carrying on this one") : L("接着这段说", "carry on this one")}</em></div>`;
    }
    buf.push(e); prev = e;
  }
  flush();
  $("#cdlgIn").innerHTML = lineCard(true) + (loading ? `<div class="trnote">${L(`还在载入 ${loading} 段对话…`, `Loading ${loading} more conversations…`)}</div>` : "") + html + (S.sending ? workCard() : "");
  syncPageTranslation();
  wrap.dataset.line = id;
  if (!S.focusDone && !loading) { S.focusDone = true; const el = S.focusItem && S.focusItem !== "__end__" ? document.querySelector(`.lseg[data-ltarget="${CSS.escape(S.focusItem)}"]:last-of-type`) : null;
    requestAnimationFrame(() => wrap.scrollTo({ top: el ? el.getBoundingClientRect().top - wrap.getBoundingClientRect().top + wrap.scrollTop - 8 : wrap.scrollHeight })); }
  else if (S.scrollChat) { S.scrollChat = false; requestAnimationFrame(() => { wrap.scrollTop = wrap.scrollHeight; }); }
  else if (keep != null) wrap.scrollTop = keep;
  const tg = d.items.find((x) => x.key === S.lineTarget), box = $("#chatText"); if (box) S.chatDraft = box.value;
  if (tg.kind === "tree") { $("#ccomp").innerHTML = `<div class="inner" style="text-align:center"><button class="primary" data-opentree="${esc(tg.ref.tree)}" data-node="${esc(tg.ref.node)}">${L(`到树上接着「${esc(tg.title.slice(0, 16))}」说`, `Carry on “${esc(tg.title.slice(0, 20))}” on the tree`)}</button></div>`; return; }
  paintComposer(`<div class="inner">${envBar(tg.kind === "chat" ? tg.key : "", tg.kind === "chat" ? S.chatTurns[tg.key] || [] : [])}
    <div class="ltgt"><i style="background:hsl(${hueOf(tg.key)} 55% 58%)"></i>${L("接着：", "Carrying on: ")}<b>${esc(tg.title.slice(0, 40))}</b><span>${L("（点上面任意一段的标签可以换）", "(click any label above to switch)")}</span></div>
    ${followupHtml()}${attsHtml()}<div class="cbar">${composeTools()}<textarea id="chatText" rows="1" placeholder="${esc(L("你的回应、下一步计划，或者接着问…（Enter 发送，Shift+Enter 换行）", "Your response, next step, or a question… (Enter sends, Shift+Enter for a new line)"))}">${esc(S.chatDraft || "")}</textarea>
      <select id="chatAgent"><option value="auto">${L("自动", "Auto")}</option>${S.agents.map((a) => `<option value="${esc(a.name)}" ${a.name === S.chatAgent ? "selected" : ""}>${esc(agentLabel(a.name))}</option>`).join("")}</select>${effortSel(tg.key)}${branchCountTool()}${typeof knowledgeTool === "function" ? knowledgeTool() : ""}
      <button class="ghost" id="lineNote" ${S.sending ? "disabled" : ""} title="${L("只记下来，不问 agent：之后接着聊时 agent 会读到", "Just write it down, no agent: agents read it when the conversation goes on")}">${L("只记下来", "Just note")}</button>
      <button class="primary" id="lineSend">${S.sending || S.regenBusy ? L("排队发送", "Queue") : L("发送", "Send")}</button></div></div>`);
  autoGrow($("#chatText")); compactComposer();
}
async function lineSend(noteOnly) {
  if (!noteOnly && (S.sending || S.regenBusy)) return queueFollowup(true);
  if (composerBusy()) return;
  const d = S.lineD?.[S.lineView]; if (!d) return;
  const tg = d.items.find((x) => x.key === S.lineTarget) || d.items[d.items.length - 1], text = ($("#chatText")?.value || "").trim();
  if (!text) { toast(L("先写点什么", "Write something first")); return; }
  const line = S.lineView;
  if (noteOnly) {                                             // your own words, kept in that conversation; no agent
    const key = tg.kind === "chat" ? tg.key : null;
    try { const r = await api(`/v1/users/${S.uid}/chats/note`, { body: { conversation: key, text, line } }); S.chatDraft = ""; $("#chatText").value = ""; S.lineTarget = r.key;
      toast(L("记下了：之后接着这段聊时，agent 会读到", "Noted: agents read it when this goes on")); } catch (err) { toast(err.message); return; }
  } else if (tg.kind === "chat") { S.chat = tg.key; await chatSend(); }
  else if (tg.kind === "import") { S.impData = S.impCache[tg.ref.conversation] || await api(`/v1/users/${S.uid}/imported/${tg.ref.conversation}`); S.imp = { cid: tg.ref.conversation, key: tg.key, line }; S.lineView = null; await impSend(); S.lineTarget = S.chat; }
  S.lineView = line; S.chat = null; S.imp = null; S.scrollChat = true; await loadTimeline(); await loadLine(line); renderChat();
}
async function loadLine(id) {
  if (!id) return;
  try { S.lineD = { ...(S.lineD || {}), [id]: await api(`/v1/users/${S.uid}/timeline/line?id=${encodeURIComponent(id)}`) }; } catch { return; }
  if (S.tlLine === id && S.view === "chats") renderChat();
}
const LK = { tree: ["树", "Tree"], project: ["项目", "Project"], topic: ["话题", "Topic"], single: ["一段对话", "One conversation"] };
/* the whole line on top of the dialogue: what it was about (your conversation tree's summaries), its conversations, pull it out */
function lineCard(compact) {
  const id = S.tlLine, d = S.lineD?.[id]; if (!id || !d) return "";
  const many = d.items.length > 1 && !compact, aim = id.startsWith("aim:") ? id.slice(4) : id === "you" ? "you" : d.extracted;
  const span = d.first ? `${when(d.first)}${d.last && d.last.slice(0, 10) !== d.first.slice(0, 10) ? " – " + when(d.last) : ""}` : "";
  const sum = d.summary || (!many && d.items[0]?.summary) || "";
  return `<details class="lcard" ${S.lineOpen ? "open" : ""}><summary><span class="kind">${L(...(LK[d.kind] || LK.single))}</span><b>${esc(d.title)}</b><span class="dimt num">${esc(span)} · ${L(`${d.items.length} 段对话`, `${d.items.length} conversations`)}</span></summary>
    <div class="lsum">${sum ? PGATree.summary(sum) : `<span class="dimt">${L("还没有整条线的概括。", "No summary of the whole line yet.")}</span>`}</div>
    ${(d.steps || []).length ? `<div class="label" style="margin-top:12px">${L("一步一步", "Step by step")}${d.steps_at ? ` · ${esc(ago(d.steps_at))}` : ""}</div><ol class="steps">${d.steps.map((x) => `<li><b>${esc(x.title)}</b>${x.summary ? `<div class="ss">${esc(x.summary)}</div>` : ""}${(x.children || []).length ? `<ul>${x.children.map((c) => `<li><b>${esc(c.title)}</b>${c.summary ? ` · ${esc(c.summary)}` : ""}</li>`).join("")}</ul>` : ""}</li>`).join("")}</ol>` : ""}
    ${many ? `<div class="litems">${d.items.map((x, i) => `<div class="li ${x.key === S.tlSel ? "on" : ""}" data-litem="${esc(x.key)}"><span class="dimt num">${esc(when(x.first))}</span><span class="lt">${esc(x.title)}</span>${x.summary && x.summary !== d.items[i - 1]?.summary ? `<span class="ls">${esc(x.summary.replace(/\n+/g, " · ").slice(0, 140))}</span>` : ""}</div>`).join("")}</div>` : ""}
    <div class="lact"><button class="sm" id="lineSteps">${(d.steps || []).length ? L("重新压缩成步骤", "Redo the steps") : L("压缩成步骤", "Compress into steps")}</button>${many || !d.summary ? `<button class="sm" id="lineSum">${d.summary ? L("重新概括", "Summarize again") : L("概括这条线", "Summarize this line")}</button>` : ""}
      ${aim ? `<button class="sm primary" data-opentree="${esc(aim)}" data-node="${esc(S.treeItem?.ref?.node || "")}">${L("打开这棵树", "Open the tree")}</button>`
        : `<button class="sm primary" id="lineOut" title="${L("把这条线变成一棵自己的树：每段对话一个节点，按时间连起来；之后可以在树上分支、沉淀", "Turn this line into a tree of its own: one node per conversation, chained in time; then branch and distill on it")}">${L("抽离成一棵树", "Pull out as a tree")}</button>`}
      <span class="grow"></span>${compact ? "" : `<a href="#" id="lineClear" class="dimt" style="font-size:12px">${L("取消高亮", "Clear highlight")}</a>`}</div></details>`;
}
async function loadImported(cid) {
  try { S.impData = await api(`/v1/users/${S.uid}/imported/${cid}`); } catch (e) { S.impData = { error: e.message }; }
  if (S.imp?.cid === cid) renderChat();
}
function openTlCtx(x0, y0, id) {
  closeCtx(); const x = tlSess(id); if (!x) return;
  const line = S.tl.lines[x.line] || {}, m = document.createElement("div"); m.className = "ctx";
  m.innerHTML = `<div class="ch">${esc(x.title)}</div><button data-tx="open">${x.kind === "tree" ? L("打开这棵树", "Open the tree") : L("打开", "Open")}</button>
    ${x.kind !== "tree" ? `<hr><button data-tx="join">${L("接到另一条线上…", "Join another line…")}</button>${x.line !== x.item ? `<button data-tx="alone">${L("单独成一条线", "Put it on a line of its own")}</button>` : ""}` : ""}
    ${line.kind === "topic" || line.kind === "project" ? `<button data-tx="rename">${L(`重命名这条线「${esc(line.title.slice(0, 12))}」…`, `Rename the line “${esc(line.title.slice(0, 14))}”…`)}</button>` : ""}
    ${x.kind !== "tree" ? `<hr><button data-tx="hide">${x.kind === "chat" ? L("归档", "Archive") : L("从时间树里隐藏", "Hide from the time tree")}</button>` : ""}`;
  m.dataset.ts = id; document.body.appendChild(m);
  const r = m.getBoundingClientRect(); m.style.left = Math.min(x0, innerWidth - r.width - 8) + "px"; m.style.top = Math.min(y0, innerHeight - r.height - 8) + "px";
}
async function tlDo(op, id) {
  closeCtx(); const x = tlSess(id); if (!x) return;
  try {
    if (op === "open") { openSession(id); return; }
    if (op === "alone") { await api(`/v1/users/${S.uid}/timeline/items`, { method: "PUT", body: { key: x.item, line: x.item } }); }
    if (op === "rename") { const t = prompt(L("这条线叫什么？", "Name this line"), S.tl.lines[x.line]?.title || ""); if (!t) return; await api(`/v1/users/${S.uid}/timeline/lines`, { method: "PUT", body: { line: x.line, title: t } }); }
    if (op === "hide") { await api(`/v1/users/${S.uid}/chats/archive`, { body: { key: x.item, archived: true } }); toast(L("已收起：在左下角「已归档」里能找回", "Put away: find it under “archived” at the bottom")); await loadChats(); }
    if (op === "join") {
      const lines = Object.values(S.tl.lines).filter((l) => l.kind !== "single" && l.id !== x.line);
      const trees = (S.forest?.trees || []).filter((t) => !lines.some((l) => l.id === `aim:${t.id}`)).map((t) => ({ id: `aim:${t.id}`, title: t.text }));
      modal(`<h2>${L("接到哪条线上？", "Join which line?")}</h2><div class="muted" style="margin-bottom:12px">${esc(x.title)}</div>
        <select id="joinTo" style="width:100%;height:34px"><option value="">${L("选一条线…", "Pick a line…")}</option>${[...lines, ...trees].map((l) => `<option value="${esc(l.id)}">${esc(l.title.slice(0, 50))}</option>`).join("")}</select>
        <div class="form" style="border:0;background:none;padding:0"><div class="row"><button class="ghost" data-closemodal="1">${L("取消", "Cancel")}</button><button class="primary" id="joinGo" data-key="${esc(x.item)}">${L("接上", "Join")}</button></div></div>`);
      return;
    }
    await loadTimeline();
  } catch (err) { toast(err.message); }
}
function moveDialog(key, line) {
  const items = key ? [key] : [...new Set((S.tl?.sessions || []).filter((x) => x.line === line).map((x) => x.item))];
  const lines = Object.values(S.tl?.lines || {}).filter((l) => l.kind !== "single" && l.id !== line);
  const trees = (S.forest?.trees || []).filter((t) => !lines.some((l) => l.id === `aim:${t.id}`)).map((t) => ({ id: `aim:${t.id}`, title: t.text }));
  modal(`<h2>${key ? L("把这段对话放到哪条线上？", "Put this conversation on which line?") : L(`把这条线的 ${items.length} 段对话并到哪条线上？`, `Merge this line's ${items.length} conversations into which line?`)}</h2>
    <select id="joinTo" style="width:100%;height:34px;margin:10px 0"><option value="">${L("选一条线…", "Pick a line…")}</option>${[...lines, ...trees].map((l) => `<option value="${esc(l.id)}">${esc(l.title.slice(0, 50))}</option>`).join("")}</select>
    <div class="form" style="border:0;background:none;padding:0"><div class="row"><button class="ghost" data-closemodal="1">${L("取消", "Cancel")}</button><button class="primary" id="moveGo" data-keys="${esc(items.join("\n"))}">${L("放过去", "Move")}</button></div></div>`);
}
async function archiveHere(key, line) {
  const items = key ? [key] : [...new Set((S.tl?.sessions || []).filter((x) => x.line === line).map((x) => x.item))].filter((k) => !k.startsWith("n:"));
  if (!items.length) { toast(L("树上的对话不能归档，到树上去隐藏", "Conversations on a tree are hidden on the tree")); return; }
  if (items.length > 1 && !confirm(L(`归档这条线的 ${items.length} 段对话？在「已归档」里能找回。`, `Archive this line's ${items.length} conversations? You can bring them back from “archived”.`))) return;
  for (const k of items) await api(`/v1/users/${S.uid}/chats/archive`, { body: { key: k, archived: true } }).catch(() => {});
  toast(L("已归档", "Archived")); S.chat = null; S.imp = null; S.lineView = null; S.tlLine = null; S.tlSel = null;
  await loadChats(); await loadTimeline(); renderChat();
}
async function showImport() {
  const h = await api(`/v1/users/${S.uid}/hub`).catch(() => ({ agents: [] }));
  const T = S.tl || {};
  modal(`<h2>${L("导入与整理", "Import and tidy")}</h2>
    <div class="muted" style="margin-bottom:14px">${L("PGA 只读你本机上其他 AI 应用留下的对话记录（Claude Code、Codex、WorkBuddy、Hermes…），不改动它们。网页版 ChatGPT、Claude 的对话可以在「Agent 与连接」里上传导出文件。", "PGA only reads the conversation records other AI apps keep on this machine (Claude Code, Codex, WorkBuddy, Hermes…) and never changes them. ChatGPT and Claude web conversations can be uploaded as export files under “Agents and connections”.")}</div>
    <div class="label">${L("来源", "Sources")}</div>
    ${(h.agents || []).map((a) => `<div class="dim" style="grid-template-columns:150px 1fr 110px;cursor:default"><span class="k">${esc(a.name)}</span><span class="v">${L(`${a.conversation_count} 段对话 · ${a.message_count} 条消息`, `${a.conversation_count} conversations · ${a.message_count} messages`)}${a.last_activity_at ? L(" · 最近 ", " · latest ") + esc(ago(a.last_activity_at)) : ""}</span><span class="dimt" style="font-size:12px;text-align:right">${a.last_synced_at ? L("同步于 ", "synced ") + esc(ago(a.last_synced_at)) : L("还没同步", "not synced")}</span></div>`).join("") || `<div class="dimt">${L("还没有连接任何应用。", "No apps linked yet.")}</div>`}
    <div style="display:flex;gap:8px;margin:12px 0 22px"><button id="hubSync">${L("现在同步本机的对话", "Sync this machine's conversations now")}</button><a href="/agents${asq}"><button class="ghost">${L("上传导出文件 →", "Upload an export →")}</button></a></div>
    <div class="label">${L("整理", "Tidy")}</div>
    <div style="font-size:13.5px;line-height:1.75;margin:6px 0 10px">${L("把零散的对话整理到一条条线上：在同一个项目文件夹里的会话自动接到那个项目（和用这个文件夹的抱负）；标题相同的先合成一条；剩下的交给模型读标题和开头，判断哪些是在接着之前的工作，哪些属于同一个话题。拿不准的不动。整理的结果随时可以在时间树上右键改。", "Gathers loose conversations onto lines: sessions held in one project folder join that project (and the motivation using that folder); identical titles join at once; a model reads the rest (titles and openings) and decides which continue earlier work and which share a topic. Anything unclear is left alone. Right-click on the time tree to change any of it.")}</div>
    <div class="dimt" style="font-size:12.5px;margin-bottom:12px">${T.pending ? L("正在整理…", "Tidying…") : T.organized_at ? L("上次整理：", "Last tidied: ") + esc(ago(T.organized_at)) : L("还没整理过。", "Not tidied yet.")}</div>
    <div class="form" style="border:0;background:none;padding:0"><div class="row"><button class="ghost" data-closemodal="1">${L("关闭", "Close")}</button><button class="primary" id="tidyGo">${L("开始整理", "Tidy now")}</button></div></div>`);
}
function showArchived() {
  const xs = (S.allChats || []).filter((c) => c.archived), hid = S.tl?.hidden || [];
  modal(`<h2>${L("已归档", "Archived")}</h2>${xs.map((c) => `<div class="item"><div class="x">${esc(c.title || "")}<div class="s">${esc(ago(c.last_at))}</div></div><button class="sm" data-arch="${esc(c.key)}" data-to="0">${L("放回", "Restore")}</button></div>`).join("")}
    ${hid.length ? `<div class="item"><div class="x">${L(`${hid.length} 段从时间树里隐藏的导入对话`, `${hid.length} imported conversations hidden from the time tree`)}</div><button class="sm" id="unhideAll">${L("全部放回", "Restore all")}</button></div>` : ""}
    ${xs.length || hid.length ? "" : `<div class="dimt">${L("没有。", "Nothing.")}</div>`}`);
}
function renderImported() {
  const d = S.impData && S.impData.id === S.imp.cid ? S.impData : null, line = S.tl?.lines?.[S.imp.line];
  $("#chead").innerHTML = `<span class="kind">${L("导入的对话", "Imported")}</span><h1>${esc(d?.title || "…")}</h1>${line && line.kind !== "single" ? `<span class="pill">${esc(line.title.slice(0, 24))}</span>` : ""}` + headActs();
  $("#cdlgIn").innerHTML = lineCard() + (!d ? `<div class="empty">…</div>` : d.error ? `<div class="empty">${esc(d.error)}</div>`
    : `<div class="trnote">${esc([d.agent, d.model, d.project, d.started_at && when(d.started_at), d.updated_at && d.updated_at !== d.started_at && "→ " + when(d.updated_at)].filter(Boolean).join(" · "))}${(d.turns || []).length
        ? L(` · 共 ${d.messages} 条消息，从 ${esc(d.agent)} 的记录里完整读出`, ` · ${d.messages} messages, read in full from ${esc(d.agent)}'s own history`)
        : L(` · 共 ${d.messages} 条消息，PGA 保留了开头和结尾的摘录`, ` · ${d.messages} messages; PGA keeps excerpts from the start and the end`)}</div>`
      + ((d.turns || []).length ? impTurnsHtml(d)
        : PGATree.chat([{ kind: "conversation", agent: d.agent, text: `${d.title}\n${d.excerpt}`, at: d.started_at || d.updated_at, data: { messages: d.messages, project: d.project } }], { md })
          + `<div class="macts"><button class="txt" data-cbranch="all" data-ckey="imp:${esc(d.id)}" title="${L("带着这段摘录分出一段新对话", "Branch with this excerpt")}">${L("从这里继续", "Carry on here")}</button></div>`));
  paintComposer(`<div class="inner">${followupHtml()}${attsHtml()}<div class="cbar">${composeTools()}<textarea id="chatText" rows="1" placeholder="${L("在 PGA 里接着这段对话说…（Enter 发送，Shift+Enter 换行）", "Carry on this conversation in PGA… (Enter sends, Shift+Enter for a new line)")}"></textarea>
    <select id="chatAgent"><option value="auto">${L("自动", "Auto")}</option>${S.agents.map((a) => `<option value="${esc(a.name)}" ${a.name === S.chatAgent ? "selected" : ""}>${esc(agentLabel(a.name))}</option>`).join("")}</select>
    ${effortSel(S.imp.key)}${branchCountTool()}${typeof knowledgeTool === "function" ? knowledgeTool() : ""}<span class="sendg"><button class="ghost polishb" id="polishBtn" title="${L("润色：按你的用户画像改写成几个版本，挑一个再发", "Polish: rewritten a few ways with what PGA knows about you; pick one, then send")}">✨</button><button class="primary" id="impSend" ${S.sending ? "disabled" : ""}>${S.sending ? "…" : L("接着聊", "Carry on")}</button></span></div>
    ${d ? `<label class="impmode"><input type="checkbox" id="impResume" ${impResume(d) ? "checked" : ""}><b>${L(`续上原会话（${d.messages} 条消息）`, `Resume the session (${d.messages} messages)`)}</b>
      <span>${L("勾上：原会话还在就在它原来的文件夹里接着用（有缓存时更省）；不在了先读概括，没有概括读全文，之后一直保持这段会话 · 不勾：只带最后几轮", "On: the session itself, in its own folder, while it is still here (cached when warm); else its summary, or its whole text, read once, then kept going · Off: only the last turns")}</span></label>` : ""}</div>`);
  autoGrow($("#chatText")); compactComposer(); syncPageTranslation();
}
/* an imported conversation in full: your turns (with the pictures you sent), its answers, and above each answer how it got
   there — every tool call, its commentary and thinking, screenshots — folded like Claude Code's; time and tokens below */
function impTurnsHtml(d) {
  let out = "", aside = [], k = 0;                  // k: turns so far (yours and its answers): where 从这里继续 branches
  const carry = n => `<div class="macts"><button class="txt" data-cbranch="${n}" data-ckey="imp:${esc(d.id)}" title="${L("从这个回答之后分出一段新对话", "Branch after this answer")}">${L("从这里继续", "Carry on here")}</button></div>`;
  const src = { session: d.session, kind: d.source || "claude" };
  const flush = () => {
    if (!aside.length) return;
    out += `<details class="proc aside"><summary><span>💭</span>${L(`${esc(d.agent)} 的自言自语 · ${aside.length} 条`, `${esc(d.agent)} thinking aloud · ${aside.length}`)}</summary>
      <div class="asides">${aside.map((t) => `<div class="md">${md(t.text)}</div>`).join("")}</div></details>`;
    aside = [];
  };
  for (const t of d.turns) {
    if (t.role === "aside") { aside.push(t); continue; }
    flush();
    if (!(t.text || "").trim()) continue;            // as the branch counts them (pga.chats.imported_turns)
    k += 1;
    out += t.role === "user" ? PGATree.chat([{ agent: "you", kind: "question", text: t.text, at: t.at, data: {} }], { md, showTime: false }) + (d.session ? thumbs(src, t.images) : "") + `<div class="macts right">${questionBranchButton(k, "imp:" + d.id)}</div>`
      : (t.how && d.session ? howBlock(t.how, src) : "") + PGATree.chat([{ agent: d.agent, kind: "answer", text: t.text, at: t.at, data: {} }], { md, name: (x) => x.agent, showTime: false })
        + howMeta(t.how ? { ...t.how, at: t.how.at || t.at } : t) + carry(k);
  }
  flush();
  return `<div style="display:contents" data-file-key="imp:${esc(d.id)}">${out}</div>`;
}
/* carrying on an imported conversation: Codex / Claude Code resume the very session; others get its excerpt as history;
   the new chat goes on the same line, so the time tree draws the path from the old conversation to now */
/* carrying on keeps the old conversation going (its session where it is still here — and its cache — else its summary
   or whole text, read once); off: only its last turns as history */
const impResume = (d) => (S.impResumeOf?.[d.id] ?? true);
async function impSend() {
  if (composerBusy()) return;
  const text = ($("#chatText")?.value || "").trim(); if (!text) { toast(L("先写点什么", "Write something first")); return; }
  const d = S.impData, imp = S.imp; if (!d || !imp) return;
  const capture = typeof knowledgeEnabled === "function" && knowledgeEnabled();
  const agent = $("#chatAgent")?.value || "auto", name = agent !== "auto" ? agent : CONN[d.agent_type];
  let key = null;
  const resume = $("#impResume") ? $("#impResume").checked : impResume(d);
  if (name && resume) { try { key = (await api(`/v1/users/${S.uid}/agents/${encodeURIComponent(name)}/past/${d.id}/continue`, { method: "POST", body: { line: imp.line || "" } })).conversation; } catch {} }
  key = key || `chat:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
  const sourceKey = imp.key || `c:${imp.cid}`;
  try {
    const source = await api(`/v1/users/${S.uid}/access?key=${encodeURIComponent(sourceKey)}`);
    await api(`/v1/users/${S.uid}/access`, {method: "PUT", body: {key, ...source.current}});
  } catch (err) { toast(err.message); return; }
  await api(`/v1/users/${S.uid}/timeline/items`, { method: "PUT", body: { key, line: imp.line } }).catch(() => {});
  const turns = [];
  for (const line of String(d.excerpt || "").split("\n")) { const m = line.match(/^(User|Assistant)\s*:\s?(.*)$/); if (m) turns.push({ role: m[1] === "User" ? "user" : "agent", text: m[2] }); else if (turns.length) turns[turns.length - 1].text += "\n" + line; }
  if (composerBusy()) return;
  if (capture) knowledgeSet(true, key);
  S.chatTurns[key] = turns.slice(-6); S.chat = key; S.imp = null; S.tlSel = key;
  S.chatAgent = agent;
  const chosen = typeof chatChoiceRead === "function" ? chatChoiceRead(sourceKey) : null;
  if (chosen) {
    S.chatAgent = chosen.agent;
    S.chatModel = {...(S.chatModel || {}), [key]: chosen.model};
    S.chatEffort = {...(S.chatEffort || {}), [key]: chosen.effort};
  }
  if (typeof chatChoiceSave === "function") chatChoiceSave(key);
  renderChat(); $("#chatText").value = text; await chatSend(); S.chatTurns[key] = (S.chatTurns[key] || []);
}
function isQaFeed(key) { return /^chat:summary-[0-9a-f]{20}-(?:all|qa|execute)$/.test(key || ""); }

// A feed and its workers are different views of the same stored turns.
function taskFeedOf(key) {
  const worker = /^chat:mt-([0-9a-f]{20})-(all|qa|execute)-[0-9a-f]{32}$/.exec(key || '');
  return worker ? 'chat:summary-' + worker[1] + '-all' : null;
}
function unifiedFeedKey(key) {
  return key?.replace(/^(chat:summary-[0-9a-f]{20})-(qa|execute)$/, '$1-all');
}
function executionFeedOf(key) {
  return taskFeedOf(key);
}

// Keep task identity until presentation. A feed window and its worker window
// can both be open, and several workers can belong to a single feed.
function runningTasks(rows, uid) {
  const tasks = new Map(), prefix = uid + ':';
  for (const row of rows) {
    const tag = row.tags?.conversation;
    if (!row.running || !tag?.startsWith(prefix)) continue;
    const key = tag.slice(prefix.length);
    if (!key) continue;
    const at = Number(row.started) * 1000;
    const id = row.tags.manager_task_id || row.id || key;
    const old = tasks.get(id);
    if (old?.at && (!at || old.at <= at)) continue;
    const feed = taskFeedOf(key);
    tasks.set(id, {key, feed, title:row.tags.task_title || (feed ? row.prompt : '') || '', at:Number.isFinite(at) && at > 0 ? at : 0});
  }
  return [...tasks.values()].sort((a, b) => (a.at || Infinity) - (b.at || Infinity));
}

async function openSourceChat(key) {
  const stage = stageNodeOf(), uid = S.uid, task = !!executionFeedOf(key);
  let node;
  if (stage) {
    const taskTitle = task ? S.chatTurns?.[S.chat]?.find(t => t.thread === key && t.role === 'user')?.text?.slice(0, 60) : '';
    node = stage.P.stOpen(key, {win:stage.n.id, taskTitle, continueRight:true});
  } else openFound(key, key.startsWith('c:') ? key.slice(2) : null);
  if (!task || (stage && !node)) return;
  try {
    await pdWaitFor(() => {
      if (uid !== S.uid || (node ? stage.P.ST.focus !== node.id : S.chat !== key)) return true;
      return pdFocusComposer(node ? node.el?.querySelector('iframe')?.contentWindow : window, key, uid);
    });
  } catch (err) { toast(err.message); }
}
document.addEventListener('click', e => {
  const button = e.target.closest?.('[data-source-chat]');
  if (button) openSourceChat(button.dataset.sourceChat);
});

function executionWorkers(key, runs) {
  if (!isQaFeed(key)) return [];
  const feed = unifiedFeedKey(key), prefix = S.uid + ':';
  const active = new Map();
  for (const r of runs) {
    const tag = r.tags?.conversation || '';
    if (r.finished || !tag.startsWith(prefix)) continue;
    const thread = tag.slice(prefix.length);
    if ((taskFeedOf(thread) || unifiedFeedKey(thread)) === feed) active.set(tag, r);
  }
  return Array.from(active.values());
}
function executionChatButton(feed, run) {
  const thread = run.tags.conversation.slice(S.uid.length + 1);
  if (executionFeedOf(thread) !== unifiedFeedKey(feed)) return '';
  return `<button type="button" class="sm" data-source-chat="${esc(thread)}">${L('打开处理对话', 'Open task chat')}</button>`;
}
function executionBars(key, runs) {
  return executionWorkers(key, runs).map(r => {
    const title = r.tags.task_title || r.prompt || L("执行中", "Running");
    return `<div class="exec-run" title="${esc(title)}"><span class="spin"></span><span>${esc(title)}</span><small>${esc(r.agent || "")}</small>${r.started ? `<b class="st-run-time" data-runat="${Number(r.started) * 1000}">${stDur(Date.now() - r.started * 1000)}</b>` : ''}${executionChatButton(key, r)}</div>`;
  }).join("");
}
function paintExecutionMessages(key, runs, wasFollowing) {
  const list = document.getElementById('execMessages');
  if (!list || list.dataset.feed !== key) return;
  const dialog = document.getElementById('cdlg');
  const follow = wasFollowing ?? (dialog && dialog.scrollHeight - dialog.clientHeight - dialog.scrollTop < 80);
  const existing = new Map(Array.from(list.children, el => [el.dataset.run, el]));
  const workers = executionWorkers(key, runs);
  for (const run of workers) {
    let item = existing.get(run.id);
    existing.delete(run.id);
    if (!item) {
      item = document.createElement('section');
      item.dataset.run = run.id;
      item.innerHTML = `<div class="mine-q">${esc(run.tags.task_title || run.prompt || '')}</div>${executionChatButton(key, run)}<div class="work" id="exec-work-${esc(run.id)}"></div>`;
      list.append(item);
      item._watch = {t0:run.started * 1000};
    }
    item._watch.run = run;
    const card = item.lastElementChild;
    const version = liveContentVersion(run);
    if (item._watch.content !== version || item._watch.box !== card) {
      paintLiveCard(item._watch, card.id, card);
      item._watch.content = version;
    } else {
      const clock = card.querySelector('.wt');
      if (clock) clock.textContent = liveSecs(item._watch) + 's';
      paintWorkEta(item._watch, card.id);
    }
  }
  if (S.qaPending?.[key]?.some(p => p.taskIds?.length)) {
    const visible = new Set([...workers.map(r => r.tags.manager_task_id),
      ...(S.chatTurns[key] || []).map(t => t.manager_task_id)]);
    S.qaPending[key] = S.qaPending[key].filter(p => !p.taskIds?.some(id => visible.has(id)));
    if (!S.qaPending[key].length) delete S.qaPending[key];
  }
  for (const pending of S.qaPending?.[key] || []) {
    let item = existing.get(pending.id);
    existing.delete(pending.id);
    if (!item) {
      item = document.createElement('section');
      item.dataset.run = pending.id;
      item.innerHTML = `<div class="mine-q">${esc(pending.text)}</div><div class="work"><div class="workhd"><span class="spin"></span><span>${L("正在分配…", "Assigning…")}</span></div></div>`;
      list.append(item);
    }
  }
  for (const item of existing.values()) item.remove();
  if (follow && dialog) dialog.scrollTop = dialog.scrollHeight;
}
function qaComposer(key) {
  const reply = S.qaReply?.[key];
  return `<div class="inner"><div id="execRuns">${executionBars(key, S.executionRuns || [])}</div>${reply ? `<div class="atts"><span class="att"><span>${L("追问", "Follow up")} · ${esc(reply.title)}</span><button data-qa-clear aria-label="${L("取消追问", "Cancel follow-up")}">×</button></span></div>` : ""}
    ${attsHtml()}<div class="cbar">${composeTools()}<textarea id="chatText" rows="1" placeholder="${reply ? L("在这条回答的原对话中追问…", "Follow up in the original conversation…") : L("交给管理员分配…", "Ask the manager to assign a task…")}">${esc(S.chatDraft || "")}</textarea>
    ${effortSel(key)}<button class="primary" id="chatSend">${L("发送", "Send")}</button></div></div>`;
}
document.addEventListener("click", e => {
  const target = e.target.closest?.("[data-qa-reply], [data-qa-clear]");
  if (!target || !isQaFeed(S.chat)) return;
  S.qaReply ||= {};
  const run = target.dataset.qaReply;
  if (run) {
    const question = S.chatTurns[S.chat]?.find(t => t.role === "user" && t.run === run);
    S.qaReply[S.chat] = {run:target.dataset.qaVersion || run, title:(question?.text || "").slice(0, 60)};
  } else delete S.qaReply[S.chat];
  renderChat();
  $("#chatText")?.focus();
});

document.addEventListener("dblclick", e => {
  const title = e.target.closest("#chead h1");
  if (title && S.chat && !S.imp && !S.lineView && !S.treeItem && !isQaFeed(S.chat)) {
    e.preventDefault();
    void renameChat(S.chat, title.textContent);
  }
});
function renderChat() {
  if (typeof chatChoiceRestore === "function") chatChoiceRestore();
  queueMicrotask(() => { if (typeof renderAccTop === "function") renderAccTop(); });
  window.PGAShell?.setConversationArt(S.chat || S.imp?.key || S.treeItem?.item || S.lineView || Q.get('c') || Q.get('item'));
  const readingBox = $("#cdlg"), readingTop = readingBox?.scrollTop || 0;
  const following = !readingBox || readingBox.scrollHeight - readingTop - readingBox.clientHeight < 80;
  if (typeof readingLeave === 'function') readingLeave(S.imp || S.lineView || S.treeItem ? null : S.chat);
  if (!S.imp && !S.lineView && !S.treeItem && S.readings?.[S.chat] && typeof readingRender === 'function') { readingRender(S.readings[S.chat]); return; }
  if (S.lineView) { renderLineDialog(); return; }
  if (S.imp) { renderImported(); return; }
  if (S.treeItem) {
    const x = S.treeItem;
    $("#chead").innerHTML = `<span class="kind">${L("树上的对话", "On a tree")}</span><h1>${esc(x.title)}</h1>`;
    $("#cdlgIn").innerHTML = lineCard() + `<div class="chello" style="margin-top:6vh"><div>${L("这段对话长在一棵树上。", "This conversation grew on a tree.")}</div><button class="primary" style="margin-top:12px" data-opentree="${esc(x.ref.tree)}" data-node="${esc(x.ref.node)}">${L("到树上的这个节点", "Go to this node on the tree")}</button></div>`;
    $("#ccomp").innerHTML = ""; return;
  }
  const c = chatOf(S.chat), turns = S.chatTurns[S.chat] || [];
  const cc = (S.allChats || []).find((x) => x.key === S.chat);
  const taskTitle = executionFeedOf(S.chat) ? turns.find(t => t.role === 'user')?.text?.slice(0, 60) : '';
  const chatHeading = isQaFeed(S.chat) ? L("对话总集", "Conversations") : (cc?.title || S.chatTitles?.[S.chat] || S.chatCtx?.[S.chat]?.title || taskTitle || (S.chat ? L("新对话", "New chat") : L("和 agent 随便聊", "Talk to an agent")));
  $("#chead").innerHTML = `<span class="kind">${L("日常对话", "Everyday chat")}</span><h1>${esc(chatHeading)}</h1>${window === window.top && S.chat?.startsWith('chat:') ? `<button id="chatProject" title="Ctrl/⌘ + Shift + L">${L('指派分类','Assign category')}</button>` : ''}
`;
  $("#chead").innerHTML += headActs();
  const notes = turns;
  $("#cdlgIn").innerHTML = (S.chat ? lineCard() : "") + (typeof chatHistoryControls==='function'?chatHistoryControls(S.chat):'') + branchCtx(S.chat) + (!S.chat && !notes.length ? `<div class="chello"><h2>${L("问点什么", "Ask anything")}</h2><div>${L("一次性的、日常的问题在这里问：不会长成树。哪天它变成了一个长期的方向，再把它种成一棵树。", "Everyday, one-off questions go here and do not grow a tree. If one turns into a long-range direction, plant it as a tree.")}</div></div>`
    : (S.chatSplits?.[S.chat] ? splitHtml(turns) : chatTurnsHtml(turns)) + consolidatedSourcesHtml(S.chat) + (S.sending && S.view === "chats" && !S.chatSplits?.[S.chat] ? (S.multiWork?.key === S.chat ? multiWorkHtml() : workCard()) : ""));
  if (isQaFeed(S.chat)) {
    $("#cdlgIn").insertAdjacentHTML('beforeend', `<div id="execMessages" data-feed="${esc(S.chat)}"></div>`);
    paintExecutionMessages(S.chat, S.executionRuns || []);
  }
  const K = S.forest?.knowledge || [], box = $("#chatText"); if (box) S.chatDraft = box.value;
  paintComposer(isQaFeed(S.chat) ? qaComposer(S.chat) : `<div class="inner">${envBar(S.chat || "", turns)}<div class="refs">${S.chatRefs.map((id) => { const k = K.find((x) => x.id === id); return k ? `<span class="chip on">${esc(k.title.slice(0, 18))}&nbsp;<a href="#" data-chrefdel="${id}" style="color:inherit">×</a></span>` : ""; }).join("")}</div>
    ${followupHtml()}${attsHtml()}<div class="cbar"><select id="chrefAdd" class="kpick" title="${L("引用知识", "Use knowledge")}"><option value="">＋</option>${K.filter((k) => !S.chatRefs.includes(k.id)).map((k) => `<option value="${k.id}">${esc(sysName(k) + " · " + k.title)}</option>`).join("")}</select>
      ${composeTools()}<textarea id="chatText" rows="1" placeholder="${L("写点什么…（Enter 发送，Shift+Enter 换行）", "Write something… (Enter sends, Shift+Enter for a new line)")}">${esc(S.chatDraft || "")}</textarea>
      <select id="chatAgent"><option value="auto">${L("自动", "Auto")}</option>${S.agents.map((a) => `<option value="${esc(a.name)}" ${a.name === S.chatAgent ? "selected" : ""}>${esc(agentLabel(a.name))}</option>`).join("")}</select>${effortSel(S.chat || "")}${branchCountTool()}${typeof knowledgeTool === "function" ? knowledgeTool() : ""}
      <span class="sendg"><button class="ghost polishb" id="polishBtn" title="${L("润色：按你的用户画像改写成几个版本，挑一个再发", "Polish: rewritten a few ways with what PGA knows about you; pick one, then send")}">✨</button><button class="primary" id="chatSend">${S.sending || S.regenBusy ? L("排队发送", "Queue") : L("发送", "Send")}</button></span></div></div>`);
  autoGrow($("#chatText")); compactComposer(); syncPageTranslation();
  // A branch not talked in yet opens at the point it grew from, once; after that you read where you like.
  const forkView = !!S.chatCtx?.[S.chat]?.branch && !turns.length && !(S.forkSeen ||= {})[S.chat];
  if (forkView) S.forkSeen[S.chat] = true;
  const box2 = $("#cdlg"); if (S.scrollChat || forkView || ((S.sending || isQaFeed(S.chat)) && following)) { S.scrollChat = false; requestAnimationFrame(() => { box2.scrollTop = box2.scrollHeight; }); } else if (box2) box2.scrollTop = readingTop;
}
// A result can appear in its worker window and in a shared feed. Acknowledge
// the same durable run in either place, only while its result is being viewed.
const chatVisibleResults = new Set(), chatReadingResults = new Set();
function chatReadResult(el) {
  const {uid, run} = el.dataset;
  if (!chatVisibleResults.has(el) || uid !== S.uid || document.hidden || S.stageDormant || S.stageMotion || S.view !== 'chats') return;
  const stage = stageNodeOf();
  if (stage ? stage.n.mini || stage.n.small || stage.P.ST.focus !== stage.n.id || !stage.P.document.hasFocus() : !document.hasFocus()) return;
  if (chatReadingResults.has(run)) return;
  chatReadingResults.add(run);
  api(`/v1/users/${uid}/task-results/${run}/seen`, {method:'POST'}).then(() => {
    if (S.uid !== uid) return;
    for (const turns of Object.values(S.chatTurns || {})) {
      for (const t of turns) if (t.run === run) delete t.result_unread;
    }
    for (const item of chatVisibleResults) {
      if (item.dataset.run === run) item.stopObserving();
    }
  }).catch(() => {
    if (el.isConnected) setTimeout(() => { if (chatVisibleResults.has(el)) chatReadResult(el); }, 3000);
  }).finally(() => chatReadingResults.delete(run));
}
if (window.customElements && window.IntersectionObserver) {
  const observer = new IntersectionObserver(entries => {
    for (const {target, isIntersecting, intersectionRect} of entries) {
      if (!target.isConnected) continue;
      if (isIntersecting && intersectionRect.width && intersectionRect.height) {
        chatVisibleResults.add(target);
        // Let a newly opened feed jump to the requested task before recording a view.
        target.scheduleRead();
      } else {
        clearTimeout(target.readTimer);
        chatVisibleResults.delete(target);
      }
    }
  });
  customElements.define('pga-task-result', class extends HTMLElement {
    connectedCallback() { observer.observe(this); }
    disconnectedCallback() { this.stopObserving(); }
    scheduleRead() {
      clearTimeout(this.readTimer);
      this.readTimer = setTimeout(() => chatReadResult(this), 700);
    }
    stopObserving() {
      clearTimeout(this.readTimer);
      observer.unobserve(this);
      chatVisibleResults.delete(this);
    }
  });
  const readVisible = window.chatReadVisibleResults = () => chatVisibleResults.forEach(el => el.scheduleRead());
  window.addEventListener('focus', readVisible);
  document.addEventListener('visibilitychange', readVisible);
  document.addEventListener('pointerdown', e => {
    if (e.button === 0 && e.target.closest?.('#cdlg, #compose')) {
      chatVisibleResults.forEach(el => chatReadResult(el));
    }
  });
  document.addEventListener('pointerup', readVisible);
}
/* one turn at a time: the question, the answer (and who gave it, marked when the agent changes), then what you can do
   with the answer: a second opinion from another agent, or a branch from here */
function consolidatedSourcesHtml(key) {
  const sources = S.chatSources?.[key] || [];
  if (!sources.length) return "";
  return sources.map(source => `<div class="consolidated-source" id="source-${esc(source.key)}"><button class="ghost" data-source-chat="${esc(source.key)}">${esc(source.title || source.key)} ↗</button></div>`).join("");
}
function chatTurnsHtml(turns, key = S.chat) {
  let out = "", prevAgent = null;
  for (let i = 0; i < turns.length; i += 1) {
    const t = turns[i], actionKey = t.thread || key;
    if (t.inherited) {
      out += `<a class="tanchor" id="${t.role === 'user' ? 't' : 'a'}-${esc(t.branchPoint)}"></a>`;
      out += PGATree.chat([{agent:t.role === 'user' ? 'you' : agentLabel(t.agent || 'AI'),
        kind:t.role === 'user' ? 'question' : 'answer', text:t.text || '', data:{model:t.model}}], {md, name:x=>x.agent});
      if (t.role !== 'user') out += replyMeta(t) + `<div class="macts"><button class="txt" data-cbranch="${esc(t.branchPoint)}" data-ckey="${esc(key)}" title="${L('从这个回答之后分出一段新对话','Branch after this answer')}">${L('从这里继续','Carry on here')}</button></div>`;
      else if (!t.note) out += `<div class="macts right">${questionBranchButton(t.branchPoint, key)}</div>`;
      continue;
    }
    if (t.role === "user") {
      if (t.note) { out += `<div class="mynote"><span>${L("你记下的", "Your note")}</span><div class="md" data-trsrc="${esc(t.text || "")}">${md(t.text)}</div></div>`; continue; }
      if (S.editing && S.editing.run === t.run && S.editing.key === key) { out += editBox(t); continue; }
      out += (t.run ? `<a class="tanchor" id="t-${t.run}"></a>` : "") + PGATree.chat([{ agent: "you", kind: "question", text: String(t.text || "").split("\n\n[运行中补充]\n")[0], at: t.at, data: {} }], { md, showTime: false }) + (t.question_images?.length ? `<div class="thumbs">${t.question_images.map(url=>`<img loading="lazy" src="${esc(url)}" alt="${L("附图","Attached image")}">`).join("")}</div>` : "") + userActs(t, actionKey, turns[i - 1]?.thread === t.thread && turns[i - 1]?.role === "agent" ? turns[i - 1].run : "");
      const supplements = String(t.text || '').split('\n\n[运行中补充]\n').slice(1);
      if (supplements.length) out += `<div class="question-supplements">${supplements.map(text => `<div class="question-supplement"><span>${L('运行中补充', 'Added during task')}</span><div class="md" data-trsrc="${esc(text)}">${md(text)}</div></div>`).join('')}</div>`;
      continue;
    }
    const who = t.agent && t.agent !== "-" ? agentLabel(t.agent) : "AI";
    if (!t.thread && prevAgent && who !== prevAgent) out += `<div class="swap">${L(`换成 ${esc(who)}：它看得到前面的全部对话`, `Now ${esc(who)}: it sees the whole conversation so far`)}</div>`;
    prevAgent = who;
    if (t.run) out += `<a class="tanchor" id="a-${esc(t.run)}"></a>`;
    const paired = t.second || (t.run && S.secondBusy === t.run);
    const side = !paired && typeof sideOn === "function" && sideOn(t);
    if (!paired && !side) out += procBlock(t);
    const result = paired ? secondPairHtml(t)
      : side ? sideBySide(t)
      : PGATree.chat([{ agent: who, kind: "answer", text: t.text || (t.error ? "⚠ " + t.error : ""), at: t.at, data: {model: t.model} }], { md, name: (x) => x.agent, showTime: false });
    const answer = t.result_unread ? `<pga-task-result style="display:block" data-uid="${esc(S.uid)}" data-run="${esc(t.run)}">${result}</pga-task-result>` : result;
    out += isQaFeed(key) || taskFeedOf(key)
      ? `<div style="display:contents" data-preview-thread="${esc(t.thread || key)}">${answer}</div>`
      : answer;
    if (!t.run) { out += replyMeta(t); continue; }
    out += `<div class="reply-footer">${replyMeta(t)}${replyActs(t, actionKey)}</div>`;
    if (S.regenBusy === t.run) out += workCard();

  }
  return `<div style="display:contents" data-file-key="${esc(key || "")}">${out}</div>`;
}
function secondHtml(first, x) {
  return `<div class="second"><div class="sh"><b>${L("第二意见", "Second opinion")}</b> · ${esc(x.agent)}${x.model ? ` <span class="dimt">${esc(x.model)}</span>` : ""}</div>
    ${x.answer ? `<div class="sx"><div class="label">${L("合起来看", "Taken together")}</div><div class="ct md" data-i18n="1" data-trsrc="${esc(x.answer)}">${md(x.answer)}</div></div>` : ""}
    ${(x.agree || []).length ? `<div class="sx"><div class="label">${L("两边都同意", "Both agree")}</div><ul>${x.agree.map((a) => `<li>${esc(a)}</li>`).join("")}</ul></div>` : ""}
    ${(x.differ || []).length ? `<div class="sx"><div class="label">${L("不一样的地方", "Where they differ")}</div><table><tr><th></th><th>${esc(first)}</th><th>${esc(x.agent)}</th></tr>${x.differ.map((d) => `<tr><td>${esc(d.point)}</td><td>${esc(d.a)}</td><td>${esc(d.b)}</td></tr>`).join("")}</table></div>` : ""}
    <details><summary>${L(`${esc(x.agent)} 的原话`, `${esc(x.agent)}'s own answer`)}</summary><div class="ct md" data-i18n="1" data-trsrc="${esc(x.text)}">${md(x.text)}</div></details></div>`;
}
// What a branch grew from is shown as the conversation it is, not in a box to open: its turns, then a line where this
// one starts. The agent reads all of them; a very long past shows its latest turns.
const BRANCH_SHOWN = 40;
function branchCtx(key) {
  const c = S.chatCtx?.[key]; if (!c?.branch) return "";
  const parent = (S.allChats || []).find((x) => x.key === c.branch.from) || (c.parent_title ? { title: c.parent_title } : null);   // an imported one: its name from the server
  const name = esc(parent?.title || L("另一段对话", "another chat")), all = c.context || [], n = Math.floor(all.length / 2);
  const shown = all.slice(-BRANCH_SHOWN), earlier = Math.floor((all.length - shown.length) / 2);
  const turns = shown.map((t, i) => ({ role: t.role === "user" ? "user" : "agent", text: t.text, agent: t.agent, effort: t.effort,
    inherited:true, note: t.note ?? t.text?.startsWith("[the user's own note] "), branchPoint:`context:${all.length - shown.length + i + 1}` }));
  const line = c.branch.copy ? L(`以上 ${n} 轮复制自「${name}」 · 在这里接着聊，原来那段不动`, `Above: ${n} turns copied from “${name}” · carry on here; the original stays`)
    : L(`以上 ${n} 轮来自「${name}」 · 从这里接着聊`, `Above: ${n} turns from “${name}” · carry on from here`);
  return `<div class="bctxflat" style="display:contents">${earlier ? `<div class="bctxsep top"><span>${L(`更早的 ${earlier} 轮在「${name}」里，agent 也会读到`, `${earlier} earlier turns are in “${name}”; the agent reads them too`)}</span></div>` : ""}${chatTurnsHtml(turns, key)}<div class="bctxsep"><span>${line}</span></div></div>`;
}
function stageNodeOf() {                            // the stage page this conversation is shown in, when it is in one
  try { const P = window.parent; if (P === window) return null;
    const n = P.ST.nodes.find((w) => w.type === "win" && w.el?.querySelector("iframe")?.contentWindow === window); return n ? { P, n } : null; } catch { return null; }
}
/* Second opinion opens the agent chooser before creating a persistent split. */
async function secondOpinion(run, key, anchor) { return startSplit(run, key, null, anchor); }
function secondPairHtml(t) {
  const x = t.second;
  const column = (agent, model, text, effort) => `<section class="sbc"><div class="sbh"><b>${esc(agentLabel(agent || "AI"))}</b><span>${esc(runEffortLabel(effort))}</span>${model ? `<span>${esc(model)}</span>` : ""}</div><div class="ct md" data-trsrc="${esc(text || "")}">${md(text || "")}</div></section>`;
  return `<div class="sbs second-pair" style="--n:2">${column(t.agent, t.model, t.text || t.error, t.how?.effort || t.effort)}${x ? column(x.agent, x.model, x.text, x.effort) : `<section class="sbc" aria-live="polite"><div class="sbh"><b>${L("第二意见", "Second opinion")}</b></div><span class="spin"></span> ${L("另一个 agent 正在回答…", "Another agent is answering…")}</section>`}</div>`;
}
/* Whole-page one-way translation: Chinese stays untouched by default; only English messages translate to Chinese. */
function needsEnToZh(text) {
  const raw = String(text || "").trim();
  if (raw.length < 2) return false;
  const plain = raw.replace(/```[\s\S]*?```|`[^`\n]+`|https?:\/\/\S+/g, " ");
  if (!/[A-Za-z]{3,}/.test(plain)) return false;
  const cjk = (plain.match(/[㐀-䶿一-鿿豈-﫿]/g) || []).length;
  if (cjk === 0) return true;
  const words = (plain.match(/[A-Za-z]{2,}/g) || []).length;
  return words >= 8 && cjk / (cjk + words) < 0.12;
}
function splitTranslateChunks(text, limit = 4500) {
  const s = String(text || "");
  if (s.length <= limit) return [{ text: s, sep: "" }];
  const out = [];
  const push = (piece, sep) => {
    const last = out[out.length - 1];
    if (last && last.text.length + sep.length + piece.length <= limit) { last.text += sep + piece; return; }
    out.push({ text: piece, sep: out.length ? sep : "" });
  };
  const paras = s.split("\n\n");
  for (let i = 0; i < paras.length; i++) {
    const para = paras[i], psep = i ? "\n\n" : "";
    if (para.length <= limit) { push(para, psep); continue; }
    const lines = para.split("\n");
    for (let j = 0; j < lines.length; j++) {
      const line = lines[j], lsep = j ? "\n" : psep;
      if (line.length <= limit) { push(line, lsep); continue; }
      for (let k = 0; k < line.length; k += limit) push(line.slice(k, k + limit), k ? "" : lsep);
    }
  }
  return out;
}
function pageTrKey() {
  if (S.view === "tree") return "tree:" + (S.aim || "");
  return S.lineView ? "line:" + S.lineView : S.imp ? "imp:" + S.imp.cid : (S.chat || "new");
}
function pageTrRoot() {
  return S.view === "tree" ? $("#dlgIn") : $("#cdlgIn");
}
function pageTranslateOn(key = pageTrKey()) {
  return !!S.pageTr?.[key];
}
function pageTrButtonTitle(on = pageTranslateOn(), busy = !!S.pageTrBusy) {
  if (busy) return L("正在将本页英文翻译为中文（点击取消）", "Translating English on this page to Chinese (click to cancel)");
  return on ? L("已翻译整页英文（点击恢复原文）", "Showing Chinese translation for English messages (click to restore original)")
    : L("翻译整页（仅将英文译为中文，中文保持不变）", "Translate page (English to Chinese only; Chinese stays untouched)");
}
function pageTrButtonHtml() {
  const on = pageTranslateOn(), busy = !!S.pageTrBusy, title = esc(pageTrButtonTitle(on, busy));
  return `<button type="button" class="sm ghost page-tr-btn ${on ? "on" : ""} ${busy ? "busy" : ""}" data-page-tr aria-pressed="${on}" aria-label="${title}" title="${title}">${busy ? "译…" : "译"}</button>`;
}
function updatePageTranslateUi() {
  const on = pageTranslateOn(), busy = !!S.pageTrBusy, title = pageTrButtonTitle(on, busy), label = busy ? "译…" : "译";
  document.querySelectorAll("[data-page-tr]").forEach((btn) => {
    btn.classList.toggle("on", on);
    btn.classList.toggle("busy", busy);
    btn.setAttribute("aria-pressed", String(on));
    btn.setAttribute("aria-label", title);
    btn.title = title;
    btn.textContent = label;
  });
  window.dispatchEvent(new CustomEvent("pga:pagetr", { detail: { on, busy, title, label } }));
}
function restorePageTranslation() {
  const root = pageTrRoot();
  if (!root) return;
  root.querySelectorAll('[data-tr-applied="1"]').forEach((box) => {
    if (box.dataset.trOrig != null) box.innerHTML = box.dataset.trOrig;
    delete box.dataset.trApplied;
    delete box.dataset.trOrig;
  });
}
function applyCachedPageTranslation() {
  const root = pageTrRoot(), cache = S.pageTrCache;
  if (!root || !cache?.size) return;
  root.querySelectorAll("[data-trsrc]").forEach((box) => {
    const src = box.dataset.trsrc || "";
    if (!needsEnToZh(src)) return;
    const translated = cache.get(src);
    if (!translated || box.dataset.trApplied === "1") return;
    box.dataset.trOrig = box.innerHTML;
    box.innerHTML = box.classList.contains("md") ? md(translated) : esc(translated);
    box.dataset.trApplied = "1";
  });
}
async function applyPageTranslation(notifyIfNone = false) {
  const key = pageTrKey(), root = pageTrRoot();
  if (!root || !pageTranslateOn(key)) return;
  S.pageTrCache ||= new Map();
  S.pageTrInflight ||= new Set();
  applyCachedPageTranslation();
  const english = [];
  const seen = new Set();
  root.querySelectorAll("[data-trsrc]").forEach((box) => {
    const src = box.dataset.trsrc || "";
    if (!needsEnToZh(src)) return;
    english.push(src);
    seen.add(src);
  });
  if (!english.length) {
    if (notifyIfNone) toast(L("当前页面没有需要翻译的英文内容", "No English content to translate on this page"));
    return;
  }
  const missing = [...seen].filter((src) => !S.pageTrCache.has(src) && !S.pageTrInflight.has(src));
  if (!missing.length) return;
  const gen = S.pageTrGen = (S.pageTrGen || 0) + 1;
  const ctrl = S.pageTrAbort = new AbortController();
  missing.forEach((src) => S.pageTrInflight.add(src));
  S.pageTrBusy = true;
  updatePageTranslateUi();
  const entries = missing.map((src) => {
    const parts = splitTranslateChunks(src);
    return { src, parts, results: parts.map((p) => p.text) };
  });
  const jobs = [];
  entries.forEach((entry, ei) => {
    entry.parts.forEach((part, pi) => {
      if (needsEnToZh(part.text)) jobs.push({ ei, pi, text: part.text });
    });
  });
  const remaining = new Map(entries.map((entry, ei) => [ei, jobs.filter((j) => j.ei === ei).length]));
  let translatedCount = 0, failed = false;
  const finishEntry = (ei) => {
    const entry = entries[ei];
    const joined = entry.parts.map((p, pi) => p.sep + (entry.results[pi] || p.text)).join("");
    if (joined && joined.trim() !== entry.src.trim()) {
      S.pageTrCache.set(entry.src, joined);
      translatedCount += 1;
    }
  };
  try {
    let i = 0;
    while (i < jobs.length) {
      if (gen !== S.pageTrGen || !pageTranslateOn(key) || ctrl.signal.aborted) return;
      const batch = [];
      let chars = 0;
      while (i < jobs.length && batch.length < 16 && (batch.length === 0 || chars + jobs[i].text.length <= 8000)) {
        batch.push(jobs[i]);
        chars += jobs[i].text.length;
        i += 1;
      }
      const r = await api(`/v1/users/${S.uid}/i18n`, { body: { texts: batch.map((j) => j.text), lang: "zh" }, signal: ctrl.signal });
      if (gen !== S.pageTrGen || !pageTranslateOn(key) || ctrl.signal.aborted) return;
      const outs = r?.texts || [];
      let ready = false;
      batch.forEach((job, idx) => {
        if (outs[idx]) entries[job.ei].results[job.pi] = outs[idx];
        const left = (remaining.get(job.ei) || 1) - 1;
        remaining.set(job.ei, left);
        if (left === 0) { finishEntry(job.ei); ready = true; }
      });
      if (ready) applyCachedPageTranslation();
    }
  } catch (err) {
    if (err?.name !== "AbortError") { failed = true; toast(err.message || L("翻译失败", "Translation failed")); }
  } finally {
    missing.forEach((src) => S.pageTrInflight?.delete(src));
    if (S.pageTrAbort === ctrl) S.pageTrAbort = null;
    if (!S.pageTrInflight?.size) S.pageTrBusy = false;
    updatePageTranslateUi();
    if (notifyIfNone && !failed && !ctrl.signal.aborted && gen === S.pageTrGen && translatedCount === 0) {
      toast(L("翻译失败，请稍后重试", "Translation failed, please try again"));
    }
  }
}
function syncPageTranslation() {
  const key = pageTrKey();
  if (S.pageTrLastKey !== key) {
    S.pageTrLastKey = key;
    S.pageTrGen = (S.pageTrGen || 0) + 1;
    S.pageTrAbort?.abort();
    S.pageTrAbort = null;
    S.pageTrInflight?.clear();
    S.pageTrBusy = false;
  }
  updatePageTranslateUi();
  if (pageTranslateOn(key)) {
    applyCachedPageTranslation();
    applyPageTranslation(false);
  }
}
function togglePageTranslate() {
  const key = pageTrKey();
  S.pageTr ||= {};
  const next = !S.pageTr[key];
  S.pageTr[key] = next;
  S.pageTrGen = (S.pageTrGen || 0) + 1;
  S.pageTrAbort?.abort();
  S.pageTrAbort = null;
  S.pageTrInflight?.clear();
  S.pageTrBusy = false;
  if (!next) { restorePageTranslation(); updatePageTranslateUi(); return; }
  updatePageTranslateUi();
  return applyPageTranslation(true);
}
/* on the stage, 从这里继续 grows a branch window to the right of this one, in its tree (the stage makes it); elsewhere the
   page turns to the new branch */
function branchCountTool() {
  const active = !!S.chatSplits?.[S.chat];
  return `<button type="button" id="branchCount" class="ghost" aria-haspopup="dialog" ${active || S.splitStarting ? 'disabled' : ''} title="${L('选择两侧 Agent，开启分屏对话', 'Choose two agents and start a split conversation')}">${active ? L('已开启分屏', 'Split active') : L('分屏 / 第二意见', 'Split / second opinion')}</button>`;
}
async function branchCopies() { return startSplit(null, S.chat, null, $('#branchCount')); }
function stageBranch(from, upto) {
  try { const P = window.parent; if (P === window || typeof P.stBranchAt !== "function") return false;
    const n = P.ST.nodes.find((w) => w.type === "win" && w.el?.querySelector("iframe")?.contentWindow === window); if (!n) return false;
    P.stBranchAt(n, from, upto); return true; } catch { return false; }
}
// Record the successful fork on the source immediately, even when the child opens in another tab.
function chatBranchCreated(from, result, requestedPoint) {
  const child = {key:result.key, upto:String(result.upto ?? requestedPoint), title:result.title};
  S.chatKids ||= {};
  S.chatKids[from] = [...(S.chatKids[from] || []).filter(k => k.key !== child.key), child];
  if ((S.imp ? 'imp:' + S.imp.cid : S.chat) === from) {
    if (typeof convMap === 'function') convMap();
    if (typeof branchTree === 'function') branchTree();
  }
}
window.chatBranchCreated = chatBranchCreated;
async function chatBranch(run, from, tree = true) {
  if (stageBranch(from || S.chat, run)) return;
  const source = from || S.chat;
  const tab = window.open('about:blank', '_blank');
  if (!tab) { toast(L('请允许打开新标签页后重试', 'Allow a new tab and retry')); return; }
  try {
    const options = typeof branchOptions === 'function' ? branchOptions(window) : null;   // carry on with the agent, model and effort used here
    const r = await api(`/v1/users/${S.uid}/chats/branch`, {body:{from:source,upto:run,...(options ? {options} : {})}});
    if (r.replay) tab.sessionStorage.setItem(questionReplayKey(r.key), r.replay.text);
    chatBranchCreated(source, r, run);
    const url = new URL(location.href); url.searchParams.set('view','chats'); url.searchParams.set('c',r.key);
    for (const p of ['embed','manager','tree','node','imp','item','line']) url.searchParams.delete(p);
    tab.location.replace(url.href);
  } catch (err) { tab.close(); toast(err.message); }
}

// Group the existing controls without replacing their handlers or the draft textarea.
function compactComposer() {
  const bar=document.querySelector('#ccomp .cbar');
  if(!bar || bar.classList.contains('compact-composer'))return;
  const send=bar.querySelector('#chatSend, #lineSend, #impSend');if(!send)return;
  const text=bar.querySelector('textarea'), group=bar.querySelector('.sendg');
  if(group)group.replaceWith(...group.childNodes);
  const panel=document.createElement('div');panel.className='composer-options';
  for(const child of [...bar.children])if(child!==text&&child!==send)panel.append(child);
  bar.classList.add('compact-composer');bar.append(send,panel);
  const agent=panel.querySelector('#chatAgent');if(agent)agent.hidden=true;
  const iconize=(selector,icon,label)=>{const b=panel.querySelector(selector);if(!b)return;b.innerHTML=icon;b.classList.add('ctool');b.setAttribute('aria-label',label);b.title=label+(b.title?' · '+b.title:'');};
  iconize('#branchCount',CI.split,L('分屏对话 / 第二意见','Split conversation / second opinion'));
  const split=panel.querySelector('#branchCount');if(split)split.classList.toggle('on',!!S.chatSplits?.[S.chat]);
  iconize('[data-knowledge-toggle]',CI.knowledge,L('自动保存知识汇总','Capture knowledge automatically'));
  iconize('[data-knowledge-list]',CI.library,L('已保存的知识汇总','Saved knowledge notes'));
  iconize('#polishBtn',CI.polish,L('润色输入','Polish draft'));
  iconize('#lineNote',CI.note,L('只记下来','Save as a note'));
  const groups=[['composer-input-tools',L('输入工具','Input tools')],['composer-model-pair',L('模型与用量','Model and usage')],['composer-assist-tools',L('对话工具','Conversation tools')]].map(([name,label])=>{
    const el=document.createElement('div');el.className='composer-tool-group '+name;el.setAttribute('role','group');el.setAttribute('aria-label',label);return el;
  });
  for(const child of [...panel.children]) {
    if(child===agent)continue;
    if(child.matches('[data-manager-panel]')) { groups[0].prepend(child); continue; }
    const at=child.matches('#chrefAdd,[data-act="attach"],[data-act="mic"],[data-act="web"]')?0:child.matches('[data-model-picker],#chatModel,#chatEffort,[data-inline-usage],.composer-usage-wrap')?1:2;
    groups[at].append(child);
  }
  const usage=groups[1].querySelector('.composer-usage-wrap,[data-inline-usage]');if(usage)groups[1].append(usage);
  for(const group of groups)if(group.children.length)panel.append(group);
  styleComposerSelects(panel);
  if(typeof setupComposerOverflow==='function')setupComposerOverflow(bar);
}

let composerOverflowRO = null, composerOverflowBound = false;
function syncComposerOverflowActive(panel) {
  const st = panel?._composerOverflow; if (!st) return;
  const active = [...st.popover.children].some(el => !el.hidden && (el.matches?.('.on,.on2,[aria-pressed="true"],[aria-expanded="true"]') || el.querySelector?.('small')));
  st.trigger.classList.toggle('has-active', active);
}
function closeComposerOverflow(restoreFocus = false) {
  document.querySelectorAll('.composer-overflow-wrap.is-open').forEach(wrap => {
    const trigger = wrap.querySelector('[data-composer-overflow]'), popover = wrap.querySelector('[data-composer-overflow-panel]');
    if (popover) popover.hidden = true;
    if (trigger) trigger.setAttribute('aria-expanded', 'false');
    wrap.classList.remove('is-open');
    if (restoreFocus && trigger?.isConnected) trigger.focus();
  });
}
function fitComposerToolbar(bar = document.querySelector('#ccomp .cbar.compact-composer')) {
  const panel = bar?.querySelector('.composer-options'), st = panel?._composerOverflow;
  if (!panel || !st || !(panel.clientWidth > 0)) return;
  const wasOpen = st.wrap.classList.contains('is-open');
  const setEmpty = g => { if (g) g.classList.toggle('is-empty', ![...g.children].some(el => !el.hidden && el.tagName !== 'SELECT')); };
  for (const el of st.input) if (st.inputGroup) st.inputGroup.append(el);
  for (const el of st.assist) if (st.assistGroup) st.assistGroup.append(el);
  panel.classList.remove('composer-compact-quota', 'composer-compact-effort', 'composer-compact-model');
  setEmpty(st.inputGroup); setEmpty(st.assistGroup);
  st.wrap.hidden = true;
  const overflows = () => panel.scrollWidth > panel.clientWidth + 1;
  if (overflows()) {
    if (panel.querySelector('.composer-quota-summary')) panel.classList.add('composer-compact-quota');
    if (overflows()) {
      st.wrap.hidden = false;
      for (let i = st.assist.length - 1; i >= 0 && overflows(); i--) {
        if (st.assist[i].hidden) continue;
        st.popover.prepend(st.assist[i]);
        setEmpty(st.assistGroup);
      }
      if (overflows() && panel.querySelector('.composer-effort')) panel.classList.add('composer-compact-effort');
      if (overflows() && panel.querySelector('.composer-model-name')) panel.classList.add('composer-compact-model');
      for (let i = st.input.length - 1; i >= 0 && overflows(); i--) {
        if (st.input[i].hidden) continue;
        st.popover.prepend(st.input[i]);
        setEmpty(st.inputGroup);
      }
      if (!st.popover.children.length) st.wrap.hidden = true;
    }
  }
  syncComposerOverflowActive(panel);
  if (st.wrap.hidden) {
    st.popover.hidden = true; st.trigger.setAttribute('aria-expanded', 'false'); st.wrap.classList.remove('is-open');
  } else if (wasOpen) {
    st.popover.hidden = false; st.trigger.setAttribute('aria-expanded', 'true'); st.wrap.classList.add('is-open');
  }
}
function setupComposerOverflow(bar) {
  const panel = bar?.querySelector('.composer-options');
  if (!panel || panel._composerOverflow) return;
  const inputGroup = panel.querySelector('.composer-input-tools');
  const assistGroup = panel.querySelector('.composer-assist-tools');
  const wrap = document.createElement('span'); wrap.className = 'composer-overflow-wrap'; wrap.hidden = true;
  const trigger = document.createElement('button'); trigger.type = 'button'; trigger.className = 'ghost ctool composer-overflow-trigger';
  trigger.setAttribute('data-composer-overflow', ''); trigger.setAttribute('aria-haspopup', 'true'); trigger.setAttribute('aria-expanded', 'false');
  const label = L('更多工具', 'More tools'); trigger.setAttribute('aria-label', label); trigger.title = label;
  trigger.innerHTML = ICO('<circle cx="5" cy="12" r="1.6" fill="currentColor" stroke="none"/><circle cx="12" cy="12" r="1.6" fill="currentColor" stroke="none"/><circle cx="19" cy="12" r="1.6" fill="currentColor" stroke="none"/>');
  const popover = document.createElement('div'); popover.className = 'composer-overflow-popover';
  popover.setAttribute('data-composer-overflow-panel', ''); popover.setAttribute('role', 'toolbar'); popover.setAttribute('aria-label', label); popover.hidden = true;
  wrap.append(trigger, popover); panel.append(wrap);
  panel._composerOverflow = {
    wrap, trigger, popover, inputGroup, assistGroup,
    input: [...(inputGroup?.children || [])].filter(el => el.tagName !== 'SELECT'),
    assist: [...(assistGroup?.children || [])].filter(el => el.tagName !== 'SELECT'),
  };
  if (!composerOverflowBound && typeof document.addEventListener === 'function') {
    composerOverflowBound = true;
    document.addEventListener('click', e => {
      const btn = e.target.closest?.('[data-composer-overflow]');
      if (btn) {
        const w = btn.closest('.composer-overflow-wrap'), p = w?.querySelector('[data-composer-overflow-panel]');
        if (!w || !p) return;
        const open = !p.hidden;
        if (typeof closeInlineUsage === 'function') document.querySelectorAll('.composer-usage-wrap.is-open').forEach(x => closeInlineUsage(x));
        closeComposerOverflow();
        if (!open) { p.hidden = false; btn.setAttribute('aria-expanded', 'true'); w.classList.add('is-open'); }
        return;
      }
      const inPop = e.target.closest?.('.composer-overflow-popover button');
      if (inPop) {
        const owner = inPop.closest('.composer-options');
        setTimeout(() => { closeComposerOverflow(); syncComposerOverflowActive(owner); }, 0);
      }
    });
    document.addEventListener('pointerdown', e => {
      if (!e.target.closest?.('.composer-overflow-wrap, .pga-select-menu')) closeComposerOverflow();
    }, true);
    document.addEventListener('keydown', e => {
      if (e.key === 'Escape' && document.querySelector('.composer-overflow-wrap.is-open')) {
        closeComposerOverflow(true); e.preventDefault(); e.stopImmediatePropagation();
      }
    }, true);
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') window.addEventListener('blur', () => closeComposerOverflow());
  }
  if (typeof ResizeObserver === 'function') {
    if (composerOverflowRO) composerOverflowRO.disconnect();
    let width;
    composerOverflowRO = new ResizeObserver(([entry]) => {
      if (width === entry.contentRect.width) return;
      width = entry.contentRect.width;
      fitComposerToolbar(bar);
    });
    composerOverflowRO.observe(bar);
  }
  fitComposerToolbar(bar);
  if (typeof requestAnimationFrame === 'function') requestAnimationFrame(() => fitComposerToolbar(bar));
}
