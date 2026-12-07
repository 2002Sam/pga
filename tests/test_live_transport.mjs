import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import fs from 'node:fs';
const code=fs.readFileSync(new URL('../src/pga/web/app-live-transport.js',import.meta.url),'utf8');
test('multiple frames share one socket and receive fresh deltas without HTTP',async()=>{
 let sockets=0,requests=0;
 const host={location:{protocol:'http:',host:'localhost'},WebSocket:class{constructor(){sockets++}close(){this.onclose()}}};
 const make=()=>{const c=vm.createContext({window:{top:host},api:async()=>{requests++;return []}});host.document={};vm.runInContext(code,c);return c};
 const a=make(),b=make();await Promise.all([a.liveSnap(),b.liveSnap()]);
 assert.equal(sockets,1);assert.equal(requests,1);
 host.__pgaLive.socket.onmessage({data:JSON.stringify([{id:'r',text:'new'}])});
 assert.equal((await b.liveSnap())[0].text,'new');assert.equal(requests,1);
 host.__pgaLive.socket.onclose();assert.equal(host.__pgaLive.received,0);assert.ok(host.__pgaLive.retryAt>Date.now());
});
test('slow fallback request is not duplicated after cache expiry',async()=>{
 let resolve,calls=0,now=10000;const host={};host.top=host;
 const c=vm.createContext({window:host,Date:{now:()=>now},api:()=>{calls++;return new Promise(r=>resolve=r)}});vm.runInContext(code,c);
 const first=c.liveSnap();now+=5000;const second=c.liveSnap();assert.equal(calls,1);assert.equal(first,second);resolve([]);await first;
});
test('malformed websocket message leaves last valid progress intact',async()=>{
 const host={location:{protocol:'https:',host:'local'},WebSocket:class{}};host.top=host;
 const c=vm.createContext({window:host,api:async()=>[]});vm.runInContext(code,c);await c.liveSnap();
 host.__pgaLive.socket.onmessage({data:'[{"text":"kept"}]'});
 host.__pgaLive.socket.onmessage({data:'broken'});assert.equal((await c.liveSnap())[0].text,'kept');
});
test('incremental snapshots replace changed runs, remove expired runs, and reconnect from a full snapshot',async()=>{
 const sockets=[];let now=10000;
 const host={location:{protocol:'http:',host:'local'},WebSocket:class{constructor(url){this.url=url;sockets.push(this);}}};host.top=host;
 const c=vm.createContext({window:host,Date:{now:()=>now},api:async()=>[]});vm.runInContext(code,c);await c.liveSnap();
 const emit=(socket,data)=>socket.onmessage({data:JSON.stringify(data)}),first=sockets[0];
 assert.match(first.url,/delta=1/);
 emit(first,[{id:'a',started:1,revision:1,text:'first'},{id:'b',started:2,revision:1,text:'second'}]);
 const b=(await c.liveSnap())[1];
 emit(first,{type:'live_delta',runs:[{id:'a',started:1,revision:2,text:'updated'}],removed:[]});
 assert.equal((await c.liveSnap())[0].text,'updated');assert.equal((await c.liveSnap())[1],b);
 emit(first,{type:'live_delta',runs:[],removed:['a']});assert.equal((await c.liveSnap()).length,1);
 first.onclose();now+=6000;await c.liveSnap();const second=sockets[1];
 emit(second,{type:'live_delta',runs:[],removed:['b']});assert.equal(host.__pgaLive.received,0);
 emit(second,[{id:'new',started:3}]);emit(first,[{id:'stale'}]);
 assert.equal((await c.liveSnap())[0].id,'new');
});
test('reloadable chat frames delegate the shared request to the durable top window',async()=>{
 let resolve,topCalls=0,frameCalls=0;
 const top={document:{}};top.top=top;
 const root=vm.createContext({window:top,api:()=>{topCalls++;return new Promise(r=>resolve=r)}});
 vm.runInContext(code,root);top.liveSnap=root.liveSnap;
 const frame=vm.createContext({window:{top},api:()=>{frameCalls++;throw Error('frame request would be lost on reload')}});
 vm.runInContext(code,frame);
 const first=frame.liveSnap();assert.equal(topCalls,1);assert.equal(frameCalls,0);
 const replacement=vm.createContext({window:{top},api:()=>{throw Error('must use stage')}});vm.runInContext(code,replacement);
 const second=replacement.liveSnap();assert.equal(first,second);resolve([{id:'preserved'}]);
 assert.equal((await second)[0].id,'preserved');assert.equal(top.__pgaLive.pending,false);
});
test('single-chat polls read their bucket and follow retags, removal and HTTP fallback',async()=>{
 const tag='u:chat:one', other='u:chat:two', host={location:{protocol:'http:',host:'local'},WebSocket:class{}};
 host.top=host;
 const row=(id,conversation,started=1)=>({id,started,tags:{conversation}});
 const all=[row('a',tag,2),row('b',other),row('c',tag,1)];
 const c=vm.createContext({window:host,api:async()=>all});vm.runInContext(code,c);
 assert.deepEqual(Array.from(await c.liveSnap(tag),r=>r.id),['a','c']);
 const emit=data=>host.__pgaLive.socket.onmessage({data:JSON.stringify(data)});
 emit(all);
 assert.deepEqual(Array.from(await c.liveSnap(tag),r=>r.id),['c','a']);
 emit({type:'live_delta',runs:[row('a',other,2)],removed:['c']});
 assert.equal((await c.liveSnap(tag)).length,0);
 assert.deepEqual(Array.from(await c.liveSnap(other),r=>r.id),['b','a']);
 assert.equal(host.__pgaLive.data,null,'reading one chat does not materialize the global list');
 assert.deepEqual(Array.from(await c.liveSnap(),r=>r.id),['b','a']);
});

test('the worker parses shared deltas and returns only the requested chat, status, or screenshots', async () => {
  const messages = [];
  const host = {location:{protocol:'http:',host:'localhost'}, postMessage:m=>messages.push(m), WebSocket:class{}};
  const worker = vm.createContext({self:host,api:async()=>[]});
  vm.runInContext(code,worker);
  const read = async (id, conversation, summary) => {
    await host.onmessage({data:{id,conversation,summary}});
    return messages.pop().rows;
  };
  await read(1);
  const run = {id:'a',running:true,tags:{conversation:'u:chat:a'},text:'answer',steps:[{tool:'shell'}, {images:['image-ref']}]};
  const socket = host.__pgaLive.socket;
  socket.onmessage({data:JSON.stringify([run, {...run,id:'b',tags:{conversation:'u:chat:b'}}])});
  assert.equal((await read(2,'u:chat:a'))[0].text,'answer');
  assert.equal((await read(5,['u:chat:a','u:chat:b'])).length,2);
  assert.equal((await read(6,{contains:':chat:b'}))[0].id,'b');
  const status = await read(3,undefined,true);
  assert.equal(status.length,2);
  assert.equal(status[0].text,undefined);
  assert.equal(status[0].steps,undefined);
  assert.equal((await read(4,undefined,'screens'))[0].steps.length,1);
  socket.onmessage({data:JSON.stringify({type:'mesh_revision',revision:2})});
  assert.equal(messages.pop().mesh,true);
});

test('worker startup failure releases simultaneous readers through the shared fallback', async () => {
  let http = 0, workers = 0;
  const host = {document:{}, Worker:class {
    constructor() { workers++; }
    postMessage() {}
    terminate() {}
  }};
  host.top=host;
  const ctx=vm.createContext({window:host,api:async()=>{http++;return [{id:'r',tags:{conversation:'u:c'}}];}});
  vm.runInContext(code,ctx);
  const all=ctx.liveSnap(), single=ctx.liveSnap('u:c');
  host.__pgaLive.worker.onerror();
  assert.equal((await all).length,1);
  assert.equal((await single)[0].id,'r');
  assert.equal(workers,1);
  assert.equal(http,1);
});
