import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import { webcrypto } from 'node:crypto';

const source = fs.readFileSync(new URL('../src/pga/web/app-pages.js', import.meta.url), 'utf8');
async function boot(ua, rows, prefs = new Map(), endpoint = 'a'.repeat(64)) {
  const PG = {}, loads = [];
  const ctx = vm.createContext({
    PG, S:{uid:'owner'}, ST:{nodes:[],ws:{}}, navigator:{userAgent:ua},
    URLSearchParams, location:{hostname:'127.0.0.1'},
    document:{createElement:()=>({style:{},append(){},showModal(){this.isConnected=true},remove(){this.isConnected=false}}),body:{append(){}}}, crypto:webcrypto, L:s=>s,
    store:{get:k=>prefs.get(k),set:(k,v)=>prefs.set(k,v)},
    localStorage:{getItem:k=>prefs.get(k),removeItem:k=>prefs.delete(k)}, sessionStorage:{getItem:()=>null},
    pgUrl:id=>id || 'pages',
    api:async id=>id==='/v1/mesh/status'?{iroh_endpoint_id:endpoint}:id==='pages'?[...rows.values()]:rows.get(id),
    pgPut:async(id,body)=>{const p={id,snap:{nodes:[]},...body};rows.set(id,p);PG.list.push(p);},
    pgApply:s=>loads.push(s), pgSnap:()=>({nodes:[],ws:{}}), stWins:()=>[],
    pgKick(){},pgBtn(){},pgPanelDraw(){},pgLocalKey(){},toast:assert.fail,
  });
  await vm.runInContext(source.slice(source.indexOf('const pgSelectionKey'),source.indexOf('// Only opening the stage'))+'\npgInit()',ctx);
  return {id:PG.cur,loads};
}

test('July starts blank even when its browser previously shared the Mac page; switching is remembered',async()=>{
  const mac={id:'old',name:'工作',snap:{nodes:[{id:'conversation'}]}};
  const rows=new Map([['old',mac]]), prefs=new Map([['pga_page_cur','old']]);
  const win=await boot('Windows NT',rows,prefs);
  assert.equal(rows.get(win.id).name,'Windows'); assert.equal(win.loads[0].nodes.length,0);
  assert.equal((await boot('Windows NT',rows,new Map())).id,win.id);
  assert.equal((await boot('Macintosh',rows,new Map([['pga_page_cur','old']]))).id,'old');
  prefs.set('pga:page:selected:owner','old');
  assert.equal((await boot('Windows NT',rows,prefs)).id,'old');
  assert.equal(mac.snap.nodes.length,1);
});
test('a second Windows node and two phones have separate pages; the same phone reopens its page',async()=>{
  const rows=new Map(), phone=new Map();
  const a=await boot('Windows NT',rows);
  const b=await boot('Windows NT',rows,new Map(),'b'.repeat(64));
  const i=await boot('iPhone',rows,phone);
  assert.equal((await boot('iPhone',rows,phone)).id,i.id);
  assert.equal(new Set([a.id,b.id,i.id,(await boot('iPhone',rows)).id]).size,4);
});

test('a paired device page opens the remote PGA origin and fails closed when offline', async () => {
  const id = 'device-' + 'b'.repeat(32);
  for (const online of [true, false]) {
    const calls = [], notices = [], mounted = [];
    const ctx = {
      PG:{list:[{id,name:'Windows'}]}, S:{uid:'owner'}, store:{get:()=>null},
      URL,URLSearchParams,L:s=>s, toast:s=>notices.push(s), document:{
        body:{append:el=>mounted.push(el)},
        createElement:tag=>({tag,style:{},append(...children){this.children=children},focus(){},remove(){mounted.splice(mounted.indexOf(this),1)}})
      },
      api:async(path, opts)=>{
        calls.push(path);
        if (!opts) return {iroh_endpoint_id:'a'.repeat(64)};
        if (!online) throw Error('offline');
        return {origin:'http://127.0.0.1:9001'};
      }
    };
    const route = vm.runInNewContext(source.slice(source.indexOf('async function pgRouteDevice'),source.indexOf('async function pgInit'))+'\npgRouteDevice',ctx);
    assert.equal(await route(id),true);
    assert.deepEqual(calls,['/v1/mesh/status','/v1/mesh/device-pages/'+id+'/open']);
    assert.equal(mounted.length, online ? 1 : 0);
    if (online) {
      const [back, frame] = mounted[0].children;
      assert.equal(frame.tag, 'iframe');
      assert.equal(frame.src, 'http://127.0.0.1:9001/?as=owner&view=stage&devicePage='+id);
      back.onclick();
      assert.equal(mounted.length, 0);
    }
    assert.equal(notices.length, online ? 0 : 1);
  }
});

test('the device composer binds history and each command to the selected iroh device', async () => {
  const id = 'device-' + 'b'.repeat(32), key = 'chat:' + id + '-codex';
  const calls = [], elements = [];
  const ctx = {
    PG:{}, S:{uid:'owner'}, store:{get:()=>null}, L:s=>s,
    document:{body:{append(){}},createElement(tag) {
      const el = {tag,style:{},append(){},setAttribute(){},showModal(){this.isConnected=true}};
      elements.push(el);
      return el;
    }},
    async api(path, opts) {
      calls.push({path,opts});
      if (path === '/v1/mesh/status') return {node:'Mac',iroh_endpoint_id:'a'.repeat(64),devices:[{id,name:'Windows'}]};
      return opts ? {error:'target offline'} : {turns:[]};
    },
  };
  const composer = vm.runInNewContext(source.slice(source.indexOf('function pgWorkspaceChat'),source.indexOf('async function pgInit'))+'\npgWorkspaceChat',ctx);
  composer(id,'Mac','Windows');
  await new Promise(resolve => setImmediate(resolve));
  assert.match(elements.find(el=>el.tag==='label').textContent, /Mac.*Windows/);
  elements.find(el=>el.tag==='textarea').value = 'pwd';
  await elements.find(el=>el.tag==='form').onsubmit({preventDefault(){}});
  assert.deepEqual(calls.map(c=>c.path), ['/v1/users/owner/chats/'+encodeURIComponent(key)+'?limit=25','/v1/users/owner/agents/ask']);
  assert.deepEqual({...calls[1].opts.body}, {agent:'codex',conversation:key,text:'pwd',mcp:false});
});
