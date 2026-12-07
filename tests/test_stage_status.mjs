import test from 'node:test';import assert from 'node:assert/strict';import fs from 'node:fs';import vm from 'node:vm';
const src=fs.readFileSync(new URL('../src/pga/web/app-stage.js',import.meta.url),'utf8');
const chats=fs.readFileSync(new URL('../src/pga/web/app-chats.js',import.meta.url),'utf8');
const feedCode=chats.slice(chats.indexOf('function taskFeedOf('),chats.indexOf('async function openSourceChat('));
test('backend live state survives missing iframe state, isolates users, and keeps an active run until all concurrent runs finish',()=>{
 const ctx={ST:{},S:{uid:'u'},setInterval(){}};ctx.window=ctx;vm.createContext(ctx);
 vm.runInContext(feedCode+src.slice(src.indexOf('const stBusy ='),src.indexOf('function stSeen('))+'\nthis.busy=stBusy;',ctx);
 ctx.stApplyLive([{tags:{conversation:'u:chat:a'},started:10,running:true},{tags:{conversation:'foreign:chat:b'},started:30,running:true}]);
 assert(ctx.busy({key:'chat:a'}));assert(!ctx.busy({key:'chat:b'}));
 ctx.stApplyLive([{tags:{conversation:'u:chat:a'},started:20,running:false},{tags:{conversation:'u:chat:a'},started:10,running:true}]);assert(ctx.busy({key:'chat:a'}));
 ctx.stApplyLive([{tags:{conversation:'u:chat:a'},started:20,running:false}]);assert(!ctx.busy({key:'chat:a'}));
});
test('unread numbers are newest first and renumber after reading',()=>{
 const nodes=[{id:'a',key:'chat:a',done:100},{id:'b',key:'chat:b',done:300},{id:'c',key:'chat:c',done:200},{id:'d',key:'chat:d',run:true,runAt:400}];
 const ctx={stWins:()=>nodes};vm.createContext(ctx);vm.runInContext(src.slice(src.indexOf('function stStat()'),src.indexOf('function stTalkOrder(')),ctx);
 let s=ctx.stStat();assert.equal(s.get('b').num,1);assert.equal(s.get('c').num,2);assert.equal(s.get('a').num,3);assert(s.get('d').run);
 delete nodes[1].done;s=ctx.stStat();assert.equal(s.get('c').num,1);assert.equal(s.get('a').num,2);
});

test('three workers in one open feed count once each, including when a worker has its own window',()=>{
 const ctx={};vm.createContext(ctx);vm.runInContext(feedCode+src.slice(src.indexOf('function stMapRunningTasks('),src.indexOf('function stMap()')),ctx);
 const feed='chat:summary-'+'a'.repeat(20)+'-execute', worker=i=>'chat:mt-'+'a'.repeat(20)+'-execute-'+String(i).repeat(32);
 const row=(i,started)=>({id:'r'+i,tags:{conversation:'u:'+worker(i),task_title:'Task '+i},started,running:true});
 const rows=[row(1,30),row(2,10),row(3,20),{...row(4,1),running:false},{...row(5,1),tags:{conversation:'other:x'}}];
 const nodes=[{key:feed,run:true},{key:worker(1),run:true}];
 const tasks=ctx.stMapRunningTasks(nodes,ctx.runningTasks(rows,'u'));
 assert.deepEqual(Array.from(tasks,t=>t.at),[10000,20000,30000]);
 ctx.esc=String;ctx.stDur=String;
 const html=ctx.stRunClocks(tasks,String);
 assert.match(html, /<strong>3<.strong>/);assert.deepEqual(Array.from(html.matchAll(/data-runat="(\d+)"/g),m=>+m[1]),[10000,20000]);
 rows[1].running=false;
 assert.deepEqual(Array.from(ctx.stMapRunningTasks(nodes,ctx.runningTasks(rows,'u')),t=>t.at),[20000,30000]);
});
