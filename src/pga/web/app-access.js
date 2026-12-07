/* PGA app · what agents may do in a conversation, and its folder. Plain scripts sharing one global scope, loaded in order by app.html. */
/* ------------------------------------------------ what agents may do here: your control, per conversation (auto until you change it) */
const ACC = { read: ["只读", "Read only", "读文件、搜索、上网查；不改任何东西", "Reads, searches and looks things up; changes nothing"],
              auto: ["自动", "Auto", "可读写文件、运行命令；需要审批的操作会弹窗，等你同意后执行，可直接把本对话设为完全权限", "Reads and can write files and run commands. Operations requiring approval wait for your decision; the prompt can grant full access to this conversation"],
              full: ["完全批准", "Full approval", "所有操作都直接批准，不拦，像在终端里跳过全部权限检查；只在你信得过的文件夹里用", "Everything is approved without asking, like skipping every permission check in your terminal; use it only in a folder you trust"] };
S.acc = {};
const treeKey = () => `tree:${S.aim === "you" ? "you" : S.aim}`;
function accBtn(key) {
  const a = S.acc[key || "*new"];
  if (!a) { loadAcc(key).catch(() => {}); return `<button class="ghost acc" data-acc="${esc(key)}">…</button>`; }
  const fold = a.folder ? a.folder.split("/").filter(Boolean).pop() : "";
  return `<button class="ghost acc ${a.access}" data-acc="${esc(key)}" title="${esc(L(ACC[a.access][2], ACC[a.access][3]) + (a.folder ? " · " + a.folder : "") + (a.mcp ? " · MCP" : ""))}">${L(ACC[a.access][0], ACC[a.access][1])}${fold ? " · " + esc(fold) : ""}${a.mcp ? " · MCP" : ""}</button>`;
}
const accLoads = new Map();
async function loadAcc(key, force = false) {
  key = key || "";
  if (accLoads.has(key)) return accLoads.get(key);
  if (!force && S.acc[key || "*new"]) return;
  const before = S.acc[key || "*new"];
  const pending = (async () => {
    const r = await api(`/v1/users/${S.uid}/access?key=${encodeURIComponent(key)}`);
    // An older GET must not overwrite a permission change saved in the meantime.
    if (S.acc[key || "*new"] === before) S.acc[key || "*new"] = r.current;
    S.mcpServers = r.mcp_servers;
    document.querySelectorAll(`[data-acc="${CSS.escape(key)}"]`).forEach((b) => { b.outerHTML = accBtn(key); });
    const f = S.acc[key || "*new"]?.folder || S.acc[key || "*new"]?.resolved_folder;
    const remote = remoteFolderLabel(S.acc[key || "*new"]);
    if (remote || f) document.querySelectorAll(`[data-pickdir="${CSS.escape(key)}"]`).forEach((x) => { x.textContent = remote || f.split("/").filter(Boolean).pop() || f; x.title = remote || f; });
  })();
  accLoads.set(key, pending);
  try { await pending; } finally { accLoads.delete(key); }
}
function accCurrentKey() { return S.lineView ? S.lineTarget || "" : S.imp ? S.imp.key || `c:${S.imp.cid}` : S.chat || ""; }
function renderAccTop() {
  const host = document.querySelector('#accTop'); if (!host) return;
  const key = accCurrentKey();
  if (host.dataset.key !== key) host.innerHTML = '';
  host.dataset.key = key;
  let row = host.querySelector('.acc-top-row');
  if (!row) { row = document.createElement('div'); row.className = 'acc-top-row'; host.prepend(row); }
  row.innerHTML = key ? `<span class="acc-winno" title="${esc(L('对话 ID：', 'Conversation ID: ') + key)}">${esc(key)}</span>` : "";
}
async function showAcc(key, anchor) {
  key = key || "";
  try { await loadAcc(key, true); } catch (err) { toast(err.message); return; }
  const a = S.acc[key || "*new"] || { access: "auto", folder: "", mcp: false };
  document.querySelector('#accInline')?.remove();
  const host = anchor ? document.body : document.querySelector('#accTop') || document.querySelector('.cpane') || document.querySelector('#cont');
  if (!host) return;
  const panel = document.createElement('div'); panel.id = 'accInline'; panel.className = 'acc-inline' + (anchor ? ' pop' : '');
  host.appendChild(panel);
  panel.innerHTML = `<h2>${L("这里的 agent 能做什么", "What agents may do here")}</h2>
    <div class="muted" style="margin-bottom:12px">${key.startsWith("tree:") ? L("对这棵树上你发起的对话生效。", "For the conversations you start on this tree.") : key ? L("只对这段对话生效。", "For this conversation only.") : L("对这段新对话生效。", "For this new conversation.")} ${L("PGA 自己的长期运行不受影响，始终只读。", "PGA's own long-running work is not affected and stays read-only.")}</div>
    ${Object.entries(ACC).map(([k, v]) => `<label class="opt"><input type="radio" name="accLvl" value="${k}" ${a.access === k ? "checked" : ""}><span><b style="font-weight:500">${L(v[0], v[1])}</b><div class="d">${L(v[2], v[3])}</div></span></label>`).join("")}
    <div class="label" style="margin-top:12px">${L("工作文件夹", "Working folder")}</div>
    <div style="display:flex;gap:6px;margin:6px 0 4px"><input type="text" id="accFolder" style="flex:1" placeholder="${L("留空：这段对话自己的空文件夹（例如 ~/Documents/PGA/pga）", "Empty: this conversation's own empty folder (e.g. ~/Documents/PGA/pga)")}" value="${esc(a.folder || "")}"><button class="sm" id="accBrowse">${L("选择…", "Browse…")}</button></div><div id="dirBox"></div>
    <div class="dimt" style="font-size:12px;margin-bottom:10px">${L("在这个文件夹里，agent 能读到你的 CLAUDE.md 和项目配置。", "In this folder agents read your CLAUDE.md and project settings.")}</div>
    <label class="opt"><input type="checkbox" id="accMcp" ${a.mcp ? "checked" : ""}><span>${L("使用你自己的 MCP 工具", "Use your own MCP tools")}<div class="d">${(S.mcpServers || []).length ? esc(S.mcpServers.join(", ")) : L("你的 Claude Code 里没有配置 MCP 服务器（~/.claude.json）", "No MCP servers in your Claude Code config (~/.claude.json)")}${L(" · 目前对 Claude Code 生效", " · applies to Claude Code for now")}</div></span></label>
    <label class="opt"><input type="checkbox" id="accDef"><span>${L("也设为以后新对话的默认", "Also the default for new conversations")}</span></label>
    <div class="form" style="border:0;background:none;padding:0"><div class="row"><button class="ghost" data-acc-close="1">${L("收起", "Collapse")}</button><button class="primary" id="accSave" data-key="${esc(key)}">${L("保存", "Save")}</button></div></div>`;
  if (anchor) {                                      // opened from the composer: a popover just above the label you clicked
    const r = anchor.getBoundingClientRect(), h = panel.getBoundingClientRect();
    panel.style.left = Math.max(8, Math.min(r.left, innerWidth - h.width - 8)) + "px";
    panel.style.top = (r.top - h.height - 6 >= 8 ? r.top - h.height - 6 : Math.min(r.bottom + 6, innerHeight - h.height - 8)) + "px";
  }
}
/* the folder a conversation works in, straight from the composer: recent ones, browse, or none */
function remoteFolderLabel(acc) {
  const remote = acc?.remote_workspace;
  return remote ? remote.name + " · " + remote.path : "";
}
async function folderMenu(anchor, key) {
  document.querySelector(".fmenu")?.remove();
  const cur = (S.acc[key || "*new"] || {}).folder || "", xs = await api(`/v1/users/${S.uid}/dirs/recent`).catch(() => []);
  const m = document.createElement("div"); m.className = "ctx fmenu folder-picker"; m.dataset.key = key || "";
  m.innerHTML = `<div class="ch">${L("本地文件夹", "Local folders")}</div>
    ${xs.map((x) => `<button data-setdir="${esc(x.path)}" class="${x.path === cur ? "on" : ""}" title="${esc(x.path)}">${esc(x.name)}<kbd>${x.from === "project" ? L("项目", "project") : ""}</kbd></button>`).join("")}
    <hr><button data-browsedir="1">${L("浏览其它文件夹…", "Browse for another…")}</button><button data-setdir="">${L("不用文件夹（这段对话自己的空目录）", "No folder (this chat's own empty one)")}</button>`;
  const devices = document.createElement("div");
  const heading = document.createElement("div");
  heading.textContent = L("远程服务器", "Remote servers");
  heading.className = "connection-heading";
  const add = document.createElement("button");
  add.type = "button";
  add.textContent = L("＋ 添加连接", "＋ Add connection");
  add.onclick = () => { m.remove(); show("settings", {section: "devices"}); };
  heading.append(add);
  m.prepend(devices);
  m.prepend(heading);
  api("/v1/mesh/status").then(mesh => {
    if (!mesh.devices?.length) devices.textContent = L("暂无已配对设备", "No paired devices");
    for (const device of mesh.devices || []) {
      const button = document.createElement("button");
      const selected = S.acc[key || "*new"]?.remote_workspace;
      const homeKey = "pga:remote-home:" + S.uid + ":" + device.id;
      let home = store.get(homeKey) || "";
      const current = selected?.peer === device.id.slice(7) ? selected.path : "";
      const label = document.createElement("span");
      label.textContent = device.name + (current || home ? " · " + (current || home) : "");
      label.className = "folder-path";
      button.append(label);
      const signal = document.createElement("small");
      signal.className = "folder-signal";
      signal.setAttribute("role", "status");
      button.append(" ", signal);
      const browseButton = document.createElement("button");
      browseButton.textContent = L("浏览 ", "Browse ") + device.name + L(" 的其他目录…", " folders…");
      devices.append(button, browseButton);
      const url = "/v1/mesh/device-pages/" + device.id + "/dirs/" + S.uid;
      async function read(path) {
        const fetchDirs = () => api(url + "?path=" + encodeURIComponent(path), {method:"POST", body:{}});
        try { return await fetchDirs(); }
        catch (err) {
          if (!m.isConnected || !/超时|连接|读取对端|timeout|network/i.test(err.message)) throw err;
          status(L("正在重连", "Reconnecting"), "var(--accent)");
          return fetchDirs();
        }
      }
      let pending, root, request = 0;
      const listings = new Map();
      const choose = path => setFolder(key, "", {peer:device.id.slice(7), name:device.name, path});
      function status(text, color) {
        signal.textContent = text;
        signal.dataset.state = color === "var(--accent)" ? "pending" : color === "var(--green)" ? "online" : "offline";
        signal.style.color = color;
      }
      function probe() {
        status(L("连接中", "Connecting"), "var(--accent)");
        pending = read("").then(d => {
          root = d;
          home = d.path;
          store.set(homeKey, home);
          listings.set(d.path, d);
          label.textContent = device.name + " · " + (current || d.path);
          status(L("已连接", "Connected"), "var(--green)");
        }).catch(err => {
          root = null;
          status(L("目录暂不可达", "Folder unavailable"), "var(--red)");
          button.title = err.message;
        }).finally(() => { pending = null; });
        return pending;
      }
      async function browse(path) {
        const id = ++request;
        try {
          if (!path && !root) await (pending || probe());
          if (!path && !root) { toast(button.title); return; }
          if (path && !listings.has(path)) status(L("读取目录中", "Loading folder"), "var(--accent)");
          const d = path ? listings.get(path) || await read(path) : root;
          listings.set(d.path, d);
          if (id !== request || !m.isConnected) return;
          const header = document.createElement("div");
          header.className = "ch";
          header.append(device.name + " · ", signal);
          m.replaceChildren(header);
          status(L("已连接", "Connected"), "var(--green)");
          const add = (label, action) => {
            const b = document.createElement("button");
            b.textContent = label; b.onclick = action; m.append(b);
          };
          add(L("使用此目录 · ", "Use folder · ") + d.path, () =>
            choose(d.path));
          if (d.parent) add("↑ " + d.parent, () => browse(d.parent));
          for (const name of d.dirs) add("📁 " + name, () => browse(d.path + "/" + name));
        } catch (err) {
          root = null;
          status(L("目录暂不可达", "Folder unavailable"), "var(--red)");
          toast(err.message);
        }
      }
      button.onclick = async () => {
        if (!current && !home) await (pending || probe());
        if (!m.isConnected) return;
        if (current || home) await choose(current || home);
        else toast(button.title);
      };
      browseButton.onclick = () => browse(current || "");
      probe();
    }
  }).catch(() => { devices.textContent = L("无法读取设备列表", "Could not load devices"); });
  m.style.maxHeight = "55vh"; m.style.overflowY = "auto";
  document.body.appendChild(m);
  const r = anchor.getBoundingClientRect(), h = m.getBoundingClientRect();
  m.style.left = Math.max(8, Math.min(r.left, innerWidth - h.width - 8)) + "px";
  if (r.top > innerHeight / 2) m.style.bottom = (innerHeight - r.top + 6) + "px";
  else m.style.top = (r.bottom + 6) + "px";
}
async function setFolder(key, path, remote = null) {
  document.querySelector(".fmenu")?.remove();
  if (!key && S.view === "chats" && !S.lineView && !S.imp) { S.chat = `chat:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`; key = S.chat; history.replaceState(null, "", qs()); }
  const cur = S.acc[key || "*new"] || { access: "auto", mcp: false, imports: [] };
  try { const r = await api(`/v1/users/${S.uid}/access`, { method: "PUT", body: { key: key || undefined, access: cur.access || "auto", mcp: !!cur.mcp, folder: path, remote_workspace: remote, imports: cur.imports || [] } });
    S.acc[key || "*new"] = r; toast(remote ? remoteFolderLabel(r) : path ? L(`之后在 ${path.split("/").pop()} 里工作`, `Now working in ${path.split("/").pop()}`) : L("不用文件夹了", "No folder now"));
    if (S.view === "tree") renderCont(); else renderChat(); }
  catch (err) { toast(err.message); }
}
/* picking a folder: browse your home folder level by level */
async function browseDirs(path) {
  const box = $("#dirBox"); if (!box) return;
  const d = await api(`/v1/users/${S.uid}/dirs?path=${encodeURIComponent(path || "")}`).catch(() => null); if (!d) return;
  box.innerHTML = `<div class="dirs"><div class="dh"><b title="${esc(d.path)}">${esc(d.path.replace(d.home, "~") || "~")}</b>${d.git ? `<span class="pill">git</span>` : ""}${d.claude_md ? `<span class="pill">CLAUDE.md</span>` : ""}<span class="grow"></span><button class="sm primary" data-usedir="${esc(d.path)}">${L("用这个文件夹", "Use this folder")}</button></div>
    ${d.parent ? `<div class="dr" data-dir="${esc(d.parent)}">↑ ${L("上一级", "Up")}</div>` : ""}${d.dirs.map((x) => `<div class="dr" data-dir="${esc(d.path + "/" + x)}">📁 ${esc(x)}</div>`).join("") || `<div class="dimt" style="padding:6px">${L("这里没有子文件夹", "No folders inside")}</div>`}</div>`;
}
async function saveAcc(key) {
  if (!key && S.view === "chats" && !S.lineView && !S.imp) { S.chat = `chat:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`; key = S.chat; }
  const cur = S.acc[key || "*new"] || {};
  const body = { key: key || undefined, access: document.querySelector('input[name=accLvl]:checked')?.value || "auto", folder: $("#accFolder").value.trim(), ...($("#accFolder").value.trim() ? {remote_workspace:null} : {}), mcp: $("#accMcp").checked, imports: cur.imports || [], as_default: $("#accDef").checked };
  try { const r = await api(`/v1/users/${S.uid}/access`, { method: "PUT", body }); S.acc[key || "*new"] = r; if (body.as_default) S.acc["*new"] = r;
    document.querySelector("#accInline")?.remove(); toast(L(`已设为「${ACC[r.access][0]}」，下一次发送生效`, `Set to “${ACC[r.access][1]}”; applies to the next message`));
    if (S.view === "tree") renderCont(); else { renderAccTop(); renderChat(); } }
  catch (err) { toast(err.message); }
}


/* One approval surface for all workers, even while another conversation or dialog is open. */
function approvalHost() {
  let host = document.getElementById('approvalNotices');
  if (!host) {
    host = document.createElement('aside');
    host.id = 'approvalNotices';
    host.setAttribute('aria-label', L('待处理的请求', 'Pending requests'));
    host.setAttribute('aria-live', 'polite');
    document.body.append(host);
  }
  return host;
}

function requestManagerFolder(detail, uid) {
  // The stage owns the card even if its composer lives in a narrow iframe.
  if (pgaTop !== window) return pgaTop.requestManagerFolder(detail, uid);
  return new Promise((resolve, reject) => {
    const card = document.createElement('form');
    card.className = 'approval-card';
    card.dataset.owner = uid;
    card.innerHTML = `<strong>${L('这项任务在哪个文件夹执行？', 'Which folder should this task use?')}</strong>
      <div class="approval-task">${esc(detail.task)}</div>
      <label>${L('项目文件夹', 'Project folder')}<input required name="folder" placeholder="${esc(L('输入文件夹路径', 'Enter the folder path'))}"></label>
      <div class="approval-projects"></div><div class="approval-actions">
      <button type="button" data-cancel>${L('取消', 'Cancel')}</button>
      <button type="button" data-scratch>${L('使用独立目录', 'Use a separate folder')}</button>
      <button class="primary">${L('使用此目录', 'Use folder')}</button></div>`;
    const finish = value => {
      card.remove();
      if (value === null || S.uid !== uid) reject(new Error(L('已取消选择工作目录', 'Folder selection cancelled')));
      else resolve(value);
    };
    for (const project of detail.projects || []) {
      const b = document.createElement('button');
      b.type = 'button'; b.textContent = project.name; b.title = project.path;
      b.onclick = () => finish(project.path); card.querySelector('.approval-projects').append(b);
    }
    card.onsubmit = e => { e.preventDefault(); const path = card.elements.folder.value.trim(); if (path) finish(path); };
    card.querySelector('[data-cancel]').onclick = () => finish(null);
    card.querySelector('[data-scratch]').onclick = () => finish('');
    approvalHost().append(card);
  });
}

const settledApprovals = new Set();
function renderApprovalNotices(rows, uid) {
  const pending = new Map();
  for (const row of rows) {
    const a = row.approval;
    if (row.running && a?.id && a.conversation?.startsWith(uid + ':')) pending.set(a.id, row);
  }
  for (const card of document.querySelectorAll('[data-approval-id]')) {
    if (card.dataset.owner !== uid || !pending.has(card.dataset.approvalId)) card.remove();
  }
  for (const id of settledApprovals) if (!pending.has(id)) settledApprovals.delete(id);
  for (const [id, row] of pending) {
    if (settledApprovals.has(id) || document.getElementById('approval-' + id)) continue;
    const card = document.createElement('section');
    card.className = 'ntc nt-warn nt-approval'; card.id = 'approval-' + id; card.dataset.approvalId = id; card.dataset.owner = uid;
    card.setAttribute('aria-label', L('需要你的授权', 'Approval required'));
    const key = row.approval.conversation.slice(uid.length + 1);
    const title = row.tags?.task_title || S.chats?.find(c => c.key === key)?.title || key;
    card.innerHTML = `<button type="button" class="approval-open"></button>
      <div class="approval-actions"><button data-tool-approval="deny">${L('拒绝','Deny')}</button>
      <button data-tool-approval="full">${L('本对话完全批准','Full access for this chat')}</button>
      <button class="primary" data-tool-approval="allow">${L('允许这次','Allow once')}</button></div>
      <div data-approval-status role="status"></div>`;
    const link = card.querySelector('.approval-open');
    link.textContent = title + ' ↗';
    link.title = L('查看对话', 'Open conversation') + ' · ' + title;
    link.onclick = async () => {
      if (S.uid !== uid) return;
      try { await stOpenCompleted(key); } catch (err) { toast(err.message); }
    };
    noticeHost().prepend(card);
  }
}
let accApprovalPolling = false;
setInterval(async () => {
  if (pgaTop !== window || accApprovalPolling) return;
  const uid = S.uid;
  for (const card of document.querySelectorAll('#approvalNotices [data-owner], #ntbox [data-approval-id]')) {
    if (card.dataset.owner !== uid) { const cancel = card.querySelector('[data-cancel]'); if (cancel) cancel.click(); else card.remove(); }
  }
  if (!uid || (window.PGA_NATIVE?.approvalNotifications && window.PGA_NATIVE.uid === uid)) return;
  accApprovalPolling = true;
  try {
    const rows = await liveSnap();
    if (uid === S.uid && Array.isArray(rows)) renderApprovalNotices(rows, uid);
  } catch (err) { console.warn('approval poll', err); }
  finally { accApprovalPolling = false; }
}, 1000);
document.addEventListener('pointerdown', e => {    // a press elsewhere closes the permissions / import popovers
  const pop = document.querySelector('#accInline.pop');
  if (pop && !pop.contains(e.target) && !e.target.closest('[data-accedit]')) pop.remove();
  const imp = document.querySelector('.impmenu');
  if (imp && !imp.contains(e.target) && !e.target.closest('[data-impcat]')) imp.remove();
}, true);

async function saveImportCats(key, nextImports) {
  if (!key && S.view === "chats" && !S.lineView && !S.imp) {
    S.chat = `chat:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
    key = S.chat;
    history.replaceState(null, "", qs());
  }
  const cur = S.acc[key || "*new"] || { access: "auto", folder: "", mcp: false, imports: [] };
  try {
    const r = await api(`/v1/users/${S.uid}/access`, {
      method: "PUT",
      body: { key: key || undefined, access: cur.access || "auto", folder: cur.folder || "", mcp: !!cur.mcp, imports: nextImports }
    });
    S.acc[key || "*new"] = { ...cur, ...r };
    if (S.view === "tree") renderCont(); else renderChat();
    return S.acc[key || "*new"];
  } catch (err) {
    toast(err.message);
    return null;
  }
}

async function importCatMenu(anchor, key) {
  const existing = document.querySelector(".impmenu");
  if (existing && existing.dataset.key === (key || "")) { existing.remove(); return; }
  existing?.remove();
  key = key || "";
  try { await loadAcc(key); } catch {}
  let data;
  try {
    data = await api(`/v1/users/${S.uid}/project-context/importable?key=${encodeURIComponent(key)}`);
  } catch (err) {
    toast(L("分类列表加载失败", "Could not load categories") + " · " + err.message);
    return;
  }
  const cats = (data.categories || []).filter((c) => !c.current);
  const selected = new Set((S.acc[key || "*new"] || {}).imports || []);
  const m = document.createElement("div");
  m.className = "ctx impmenu";
  m.dataset.key = key;
  const renderRows = (q = "") => {
    const needle = q.trim().toLowerCase();
    const rows = cats.filter((c) => !needle || c.name.toLowerCase().includes(needle) || (c.description || "").toLowerCase().includes(needle) || (c.folder || "").toLowerCase().includes(needle));
    if (!rows.length) return `<div class="imp-empty">${cats.length ? L("没有匹配的分类", "No matching categories") : L("暂无可导入的其他分类", "No other categories available")}</div>`;
    return rows.map((c) => {
      const checked = selected.has(c.name);
      const foldName = c.folder ? c.folder.split("/").filter(Boolean).pop() || c.folder : "";
      const meta = [
        foldName ? `📁 ${esc(foldName)} (${L("只读", "RO")})` : "",
        c.has_instructions || c.has_memory || c.has_resources ? L("全局描述", "Description") : "",
        c.members ? L(`${c.members} 条对话可检索`, `${c.members} chats searchable`) : ""
      ].filter(Boolean).join(" · ");
      return `<label class="imp-item${checked ? " on" : ""}" data-imp-row="${esc(c.name)}">
        <input type="checkbox" value="${esc(c.name)}" ${checked ? "checked" : ""}>
        <span class="imp-body">
          <span class="imp-name">${esc(c.name)}</span>
          ${meta ? `<span class="imp-meta">${meta}</span>` : ""}
          ${c.description ? `<span class="imp-desc">${esc(c.description)}</span>` : ""}
        </span>
      </label>`;
    }).join("");
  };
  m.innerHTML = `<div class="imp-head">
      <div><b>${L("导入分类上下文", "Import category context")}</b><div class="imp-sub">${L("提供只读文件权限、全局描述与检索信息", "Grants read-only file access, global description & retrieval")}</div></div>
      ${selected.size ? `<button type="button" class="ghost sm" data-imp-clear="1">${L("清空", "Clear")}</button>` : ""}
    </div>
    <input type="search" class="imp-search" placeholder="${L("搜索分类名称或描述…", "Search categories…")}">
    <div class="imp-list">${renderRows()}</div>`;
  document.body.appendChild(m);
  const pos = () => {
    const r = anchor.getBoundingClientRect(), h = m.getBoundingClientRect();
    m.style.left = Math.max(8, Math.min(r.left, innerWidth - h.width - 8)) + "px";
    m.style.top = (r.top - h.height - 6 >= 8 ? r.top - h.height - 6 : Math.min(r.bottom + 6, innerHeight - h.height - 8)) + "px";
  };
  pos();
  const searchEl = m.querySelector(".imp-search");
  const listEl = m.querySelector(".imp-list");
  searchEl?.addEventListener("input", () => { listEl.innerHTML = renderRows(searchEl.value); });
  m.addEventListener("change", async (ev) => {
    const cb = ev.target.closest('input[type="checkbox"]'); if (!cb) return;
    const name = cb.value;
    if (cb.checked) selected.add(name); else selected.delete(name);
    cb.closest(".imp-item")?.classList.toggle("on", cb.checked);
    await saveImportCats(key, [...selected]);
  });
  m.addEventListener("click", async (ev) => {
    if (!ev.target.closest('[data-imp-clear]')) return;
    selected.clear();
    listEl.innerHTML = renderRows(searchEl?.value || "");
    await saveImportCats(key, []);
    m.remove();
  });
  searchEl?.focus();
}
document.addEventListener('click', async e => {
  if (e.target.closest('[data-acc-close]')) { document.querySelector('#accInline')?.remove(); return; }
  const b = e.target.closest('[data-tool-approval]'); if (!b || b.disabled) return;
  const box = b.closest('[data-approval-id]'), uid = S.uid;
  if (!box || box.dataset.owner !== uid) return;
  const id = box.dataset.approvalId;
  box.querySelectorAll('[data-tool-approval]').forEach(x => x.disabled = true);
  const status = box?.querySelector('[data-approval-status]');
  if (status) status.textContent = L('正在处理，请稍候…', 'Processing, please wait…');
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 15000);
  try {
    const r = await api(`/v1/users/${uid}/approvals/${encodeURIComponent(id)}`, {method:'POST', body:{decision:b.dataset.toolApproval}, signal:controller.signal});
    if (uid !== S.uid) return;
    settledApprovals.add(id);
    if (r.access) S.acc[r.key] = r.access;
    box?.remove();
    if (r.access) document.querySelectorAll('[data-acc]').forEach(x => { if (x.dataset.acc === r.key) x.outerHTML = accBtn(r.key); });
  } catch (err) {
    const message = controller.signal.aborted
      ? L('审批请求超时，尚未确认结果。若仍在等待，可以重试。', 'Approval timed out. If it is still pending, retry.')
      : err.message;
    if (status) status.textContent = message;
    box?.querySelectorAll('[data-tool-approval]').forEach(x => x.disabled = false);
  } finally { clearTimeout(timeout); }
});
