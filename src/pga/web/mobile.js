/* One origin per node, one persistent draft per user. A reload never submits a chat turn. */
const el = id => document.getElementById(id);
const uuid = /^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/i;
let uid = new URLSearchParams(location.search).get('as') || localStorage.getItem('pga.mobile.uid') || '';
if (!uuid.test(uid)) uid = '';
let busy = false, saveTimer, rendered = null;
const key = name => 'pga.mobile.' + uid + '.' + name;
function read(name, fallback) {
  try { return JSON.parse(localStorage.getItem(key(name))) ?? fallback; }
  catch { return fallback; }
}
function save(name, data) {
  try { localStorage.setItem(key(name), JSON.stringify(data)); }
  catch { throw Error('本机存储空间不足，当前内容尚未保存'); }
}
function endpoint(path) { return '/v1/users/' + encodeURIComponent(uid) + path; }
async function request(url, options = {}) {
  const r = await fetch(url, {cache:'no-store', signal:AbortSignal.timeout(12000), ...options});
  if (!r.ok) throw Object.assign(Error('HTTP ' + r.status), {status:r.status});
  return r.json();
}
function showPad() {
  const d = read('pad', {});
  const field = el('draft');
  field.disabled = !uid;
  if (field.value !== (d.text ?? '')) field.value = d.text ?? '';
  el('draft-state').textContent = d.conflict ? '两个版本都已保留，请选择要使用的版本。'
    : d.dirty ? '修改已保存到本机，等待同步。' : d.rev != null ? '已同步 · 版本 ' + d.rev : '等待首次同步';
  el('conflict').hidden = !d.conflict;
  el('remote').textContent = d.conflict?.text || '';
}
async function syncPad() {
  let d = read('pad', {});
  if (d.conflict) return;
  if (!d.dirty || d.rev == null) {
    const remote = await request(endpoint('/pad'));
    d = read('pad', {}); // the user may have typed during the request
    if (!d.dirty || d.text === remote.text) {
      save('pad', {text:remote.text, rev:remote.rev});
    } else if (d.rev == null && remote.text) {
      save('pad', {...d, conflict:remote});
    } else if (d.rev == null) {
      save('pad', {...d, rev:remote.rev});
    }
    showPad();
  }
  const sent = read('pad', {});
  if (!sent.dirty || sent.conflict || sent.rev == null) return;
  try {
    const result = await request(endpoint('/pad'), {method:'PUT', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({text:sent.text, rev:sent.rev})});
    const current = read('pad', {});
    save('pad', {...current, rev:result.rev, dirty:current.text !== sent.text});
  } catch (e) {
    if (e.status !== 409) throw e;
    const remote = await request(endpoint('/pad'));
    const current = read('pad', {});
    // A lost acknowledgement is safe to reconcile if the submitted text arrived intact.
    if (remote.text === current.text || remote.text === sent.text) {
      save('pad', {...current, rev:remote.rev, dirty:remote.text !== current.text});
    } else save('pad', {...current, conflict:remote});
  }
  showPad();
}
function render(chats) {
  const signature = JSON.stringify(chats);
  if (signature === rendered) return;
  rendered = signature;
  const list = el('chats');
  list.replaceChildren();
  if (!chats.length) list.textContent = '暂无已缓存的对话';
  for (const chat of chats) {
    const item = document.createElement('article'), link = document.createElement('a');
    link.href = '/?' + new URLSearchParams({view:'chats', c:chat.key, as:uid});
    link.textContent = chat.title || chat.key;
    const excerpt = document.createElement('p');
    excerpt.textContent = chat.last || '';
    const button = document.createElement('button'), transcript = document.createElement('div');
    button.textContent = '查看并缓存最近记录';
    transcript.className = 'transcript';
    button.onclick = async () => {
      const name = 'chat.' + chat.key;
      let turns = read(name, []);
      try {
        const data = await request(endpoint('/chats/' + encodeURIComponent(chat.key) + '?limit=50'));
        turns = data.turns.map(t => ({role:t.role, text:t.text || ''}));
        save(name, turns);
      } catch (e) { el('status').textContent = e.message; }
      transcript.textContent = turns.map(t => (t.role === 'user' ? '我' : 'Agent') + '\n' + t.text).join('\n\n') || '暂无记录';
    };
    item.append(link, excerpt, button, transcript);
    list.append(item);
  }
}
async function refresh() {
  if (busy) return;
  busy = true;
  try {
    if (!uid) {
      const health = await request('/healthz');
      if (!uuid.test(health.owner || '')) throw Error('请先在完整工作区建立用户');
      uid = health.owner;
    }
    localStorage.setItem('pga.mobile.uid', uid);
    el('uid').value = uid;
    el('workspace').href = '/?as=' + encodeURIComponent(uid);
    await syncPad();
    const chats = await request(endpoint('/chats?limit=50'));
    save('chats', chats);
    render(chats);
    el('status').textContent = '在线 · ' + new Date().toLocaleTimeString();
  } catch (e) {
    el('status').textContent = e.status ? e.message : navigator.onLine ? e.message : '离线 · 使用本机副本';
  } finally {
    busy = false;
    showPad();
  }
}
el('draft').oninput = () => {
  try {
    save('pad', {...read('pad', {}), text:el('draft').value, dirty:true});
    showPad();
    clearTimeout(saveTimer);
    saveTimer = setTimeout(refresh, 600);
  } catch (e) { el('draft-state').textContent = e.message; }
};
function resolveConflict(keep) {
  const d = read('pad', {});
  if (!d.conflict) return;
  save('pad', {rev:d.conflict.rev, text:keep ? d.text : d.conflict.text, dirty:keep});
  showPad();
  void refresh();
}
el('keep').onclick = () => resolveConflict(true);
el('accept').onclick = () => resolveConflict(false);
el('refresh').onclick = refresh;
el('base').value = location.origin;
el('uid').value = uid;
el('settings').onsubmit = e => {
  e.preventDefault();
  const target = new URL(el('base').value);
  if (target.protocol !== 'https:' && target.origin !== location.origin) {
    el('status').textContent = '请输入节点的 HTTPS 地址';
    return;
  }
  const user = el('uid').value.trim();
  if (user && !uuid.test(user)) { el('status').textContent = '用户 UUID 格式有误'; return; }
  if (!user && target.origin === location.origin) localStorage.removeItem('pga.mobile.uid');
  const page = new URL('/mobile/', target.origin);
  if (user) page.searchParams.set('as', user);
  location.assign(page.href);
};
if ('serviceWorker' in navigator) navigator.serviceWorker.register('/mobile/mobile-sw.js');
showPad();
render(read('chats', []));
void refresh();
addEventListener('online', refresh);
addEventListener('pageshow', refresh);
setInterval(() => { if (!document.hidden && navigator.onLine) void refresh(); }, 2500);
