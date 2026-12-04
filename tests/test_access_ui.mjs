import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
let getResolve, calls = 0, fail = false;
const fields = {'#accFolder': {value: '/project'}, '#accMcp': {checked: false}, '#accDef': {checked: false}};
const ctx = vm.createContext({S: {uid: 'u', view: 'chats'}, Map, CSS: {escape: x => x},
  setInterval() {}, toast() {}, renderChat() {}, L: a => a,
  $: key => fields[key],
  document: {addEventListener() {}, querySelectorAll: () => [], querySelector: sel => sel.includes('accLvl') ? {value: 'full'} : null},
  api: async (url, opts) => {
    calls++;
    if (opts?.method === 'PUT') return {access: opts.body.access, folder: opts.body.folder, mcp: false};
    if (fail) throw Error('offline');
    return new Promise(resolve => { getResolve = resolve; });
  }});
vm.runInContext(fs.readFileSync('src/pga/web/app-access.js', 'utf8'), ctx);
const pending = ctx.loadAcc('chat:a');
await ctx.saveAcc('chat:a');
getResolve({current: {access: 'read', folder: ''}, mcp_servers: []});
await pending;
assert.equal(ctx.S.acc['chat:a'].access, 'full', 'a delayed GET cannot undo a saved permission');
const refreshed = ctx.loadAcc('chat:a', true);
getResolve({current: {access: 'auto', folder: '/new'}, mcp_servers: []});
await refreshed;
assert.equal(ctx.S.acc['chat:a'].access, 'auto', 'opening settings refreshes stale cached permissions');
fail = true;
await assert.rejects(ctx.loadAcc('chat:b'));
fail = false;
const retried = ctx.loadAcc('chat:b');
getResolve({current: {access: 'auto', folder: ''}, mcp_servers: []});
await retried;
assert.equal(ctx.S.acc['chat:b'].access, 'auto', 'failed loads can be retried');
console.log('Permission UI: stale GET, refresh and retry passed');

// Select a paired home from the composer even if a later probe is still pending.
const children = [];
function element() {
  return {style: {}, dataset: {}, children: [], isConnected: true, addEventListener(type, fn) { (this[type] ||= []).push(fn); }, setAttribute() {},
    append(...items) { this.children.push(...items); }, prepend(item) { this.children.unshift(item); },
    replaceChildren(...items) { this.children = items; }, getBoundingClientRect() { return {width: 200, left: 0, top: 80, bottom: 100}; }};
}
const homeCache = new Map();
ctx.store = {get: k => homeCache.get(k), set: (k,v) => homeCache.set(k,v)};
Object.assign(ctx, {innerWidth: 800, innerHeight: 600, esc: x => x});
Object.assign(ctx.document, {createElement: element, body: {appendChild: el => children.push(el)}});
const device = {id: 'device-' + 'a'.repeat(32), name: 'July'};
let offline = false;
ctx.api = async (url, opts) => {
  if (url.endsWith('/recent')) return [];
  if (url.endsWith('/mesh/status')) return {devices:[device]};
  if (url.includes('/device-pages/')) {
    if (offline) throw Error('offline');
    return {path:'/home/sam', dirs:['PGA']};
  }
  assert.equal(opts.method, 'PUT');
  return opts.body;
};
await ctx.folderMenu(element(), 'chat:a');
await new Promise(resolve => setImmediate(resolve));
const heading = children.at(-1).children[0];
assert.equal(heading.children[0].type, 'button');
assert.equal(children.at(-1).children[1].children[0].children.at(-1).dataset.state, 'online');
await children.at(-1).children[1].children[0].onclick();
assert.equal(ctx.remoteFolderLabel(ctx.S.acc['chat:a']), 'July · /home/sam');
offline = true;
await ctx.folderMenu(element(), 'chat:b');
await new Promise(resolve => setImmediate(resolve));
assert.equal(children.at(-1).children[1].children[0].children.at(-1).dataset.state, 'offline');
await children.at(-1).children[1].children[0].onclick();
assert.equal(ctx.remoteFolderLabel(ctx.S.acc['chat:b']), 'July · /home/sam');
