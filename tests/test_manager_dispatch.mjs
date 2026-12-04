import test from 'node:test';import assert from 'node:assert/strict';import fs from 'node:fs';import vm from 'node:vm';
const src=fs.readFileSync(new URL('../src/pga/web/app-pmdoc.js',import.meta.url),'utf8');
const efforts = ['', 'fast', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'];
for (const project of ['Test', '']) for (const effort of efforts) for (const separate of [false,true]) test(`project ${project} effort ${effort}: separate=${separate}`,async()=>{
 const calls=[],opened=[];const host={ST:{nodes:[{key:'chat:pm-a',id:'manager'}]},stOpen:(key,at)=>{opened.push({key,at});return {key,id:'new'}}};
 const c={S:{uid:'u',chat:'chat:pm-a',chatTurns:{},dispatchLive:{}},PM:{name:project},window:{},chatSend(){},document:{querySelector:()=>null,querySelectorAll:()=>[],addEventListener(){}},setInterval(){},setTimeout,clearTimeout,L:a=>a,loadChat:async()=>{},boardRefresh(){},pmHost:()=>host,toast(){},notice(){assert.fail("dispatch must start immediately")},
 api:async(url,options)=>{calls.push({url,body:options?.body});return {ok:true,entry:{tasks:[{key:'chat:new',agent:'deepseek'}]}};}};
 c.window=c;vm.createContext(c);vm.runInContext(src,c);const slider={value:'0',setAttribute(){}}, output={};
 const position = Math.max(0, efforts.indexOf(effort) - 0.23);
 c.pdEffortSet({querySelector:s=>s==='output'?output:slider},position);
 assert.equal(Number(slider.value),position);
 if(separate) c.pdConversationSet(true);
 await c.pdSend('测试');
 assert.equal(calls.length,1,'server owns execution, no duplicate browser requests');
 assert.ok(calls[0].url.endsWith('/manager-submit'));
 assert.equal(calls[0].body.conversation,'chat:pm-a');
 assert.equal(calls[0].body.new_worker_full_access,undefined);
 assert.equal(calls[0].body.create_conversations,undefined);
 assert.equal(calls[0].body.effort,effort || 'auto');
 assert.equal(opened.length,0);
 await c.pdSend('下一条');
 assert.equal(calls[1].body.effort,effort || 'auto');
});

test('manager shows failure cause, replacement and durable retry result', () => {
 const c={S:{},PM:{},window:{},chatSend(){},document:{addEventListener(){}},setInterval(){},L:a=>a,agentLabel:a=>a};
 c.window=c; vm.createContext(c); vm.runInContext(src,c);
 const activity={status:'SUCCEEDED',agent:'codex',dispatch_reports:[{agent:'claude',error:'401 unauthorized',to:'codex'}],start_check:{message:'已开始执行'}};
 const note=c.pdTaskNote({id:'d'},{key:'chat:test',agent:'claude',title:'task'},0,new Map(),new Map(),activity);
 assert.match(note.report,/401 unauthorized/);
 assert.match(note.report,/已切换 codex/);
 assert.match(note.report,/替换后已完成/);
 assert.match(note.report,/10 秒回查/);
 assert.equal(note.agent,'codex');
});


test('a committed assignment is visible while history is still loading', async () => {
 const key='chat:pm-test', entry={id:'d',run:'run',at:'2026-01-01',tasks:[
   {task_id:'t',key:'chat:worker',agent:'codex',text:'修改按钮',title:'修改按钮'}]};
 let releaseHistory, visible;
 const c={notice:o=>o.onChoice(true),S:{uid:'u',chat:key,chatTurns:{},dispatchLive:{}},PM:{},window:{},chatSend(){},
   document:{querySelector:()=>null,querySelectorAll:()=>[],addEventListener(){}},setInterval(){},L:a=>a,
   loadChat:()=>new Promise(resolve=>{releaseHistory=resolve}),boardRefresh(){},api:async()=>({entry})};
 c.window=c;vm.createContext(c);vm.runInContext(src,c);
 c.pdRender=()=>{visible=c.pdModel().some(row=>row.notes.some(n=>n.agent==='codex'))};
 const sent=c.pdSend('修改按钮');
 await new Promise(resolve=>setImmediate(resolve));
 assert.equal(visible,true);
 releaseHistory();await sent;
 assert.equal(c.S.chatTurns[key].length,1);
});

test('retrying a failed assignment uses the currently selected model and effort', async () => {
 const key='chat:pm-retry', calls=[];
 const c={notice:o=>o.onChoice(true),S:{uid:'u',chat:key,chatTurns:{},dispatchLive:{}},PM:{},window:{},chatSend(){},
   document:{querySelector:()=>null,querySelectorAll:()=>[],addEventListener(){}},setInterval(){},L:a=>a,
   loadChat:async()=>{},boardRefresh(){},pdRender(){},
   api:async(url,options)=>{
     calls.push(options?.body);
     if(calls.length===1) throw new Error('所选模型不支持这个思考强度');
     return {ok:true,entry:{id:'d',run:'run',at:'2026-01-01',tasks:[{task_id:'t',key:'chat:worker',agent:'antigravity',text:'重试'}]}};
   }};
 c.window=c;vm.createContext(c);vm.runInContext(src,c);
 const choiceKey = 'u:' + key;
 c.pdSaveModel(choiceKey, {agent:'antigravity', id:'gemini-4-neon-high', label:'Gemini 4 Neon', efforts:[{id:'medium'},{id:'high'}]});
 c.pdSaveEffort(2, {autoSwitch:false}); // medium
 await c.pdSend('重试');
 const pending = vm.runInContext('PD.pending', c);
 assert.equal(pending.length, 1);
 assert.equal(calls[0].manager_model, 'gemini-4-neon-high');
 assert.equal(calls[0].effort, 'medium');
 // User switches to grouped variant model before clicking retry.
 c.pdSaveModel(choiceKey, {agent:'antigravity', id:'gemini-4-neon', label:'Gemini 4 Neon',
   efforts:[{id:'low'},{id:'medium'},{id:'high'}],
   variants:{low:'gemini-4-neon-low', medium:'gemini-4-neon-medium', high:'gemini-4-neon-high'},
   defaultId:'gemini-4-neon-high'});
 await c.pdRetry(pending[0].id);
 assert.equal(calls.length, 2);
 assert.equal(calls[1].manager_agent, 'antigravity');
 assert.equal(calls[1].manager_model, 'gemini-4-neon-medium');
 assert.equal(calls[1].effort, 'medium');
 assert.equal(vm.runInContext('PD.pending.length', c), 0);
});
