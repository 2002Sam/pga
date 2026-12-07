import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const core=fs.readFileSync('src/pga/web/app-core.js','utf8');
const choices=core.slice(core.indexOf('function chatReportedChoice('),core.indexOf('function chatChoiceSave('));
const src = fs.readFileSync(new URL('../src/pga/web/app-more.js', import.meta.url),'utf8');
function render(defaultEffort, selected='model', chosen='') {
  const c={S:{chatAgent:'cx',chatModel:{key:selected},chatEffort:{key:chosen},agentOpts:{cx:{default_model:'model',default_effort:defaultEffort,models:[{id:'model',label:'Model Label',default_effort:'high',efforts:[{id:'low',label:'低'},{id:'high',label:'高'}]}]}}},L:x=>x,esc:String,agentLabel:x=>x==='cx'?'Agent Label':x,CI:{model:'<svg class="model-icon"></svg>'},inlineModelUsage:()=>'',EFF_ZH:{}};
  vm.createContext(c);vm.runInContext(choices,c);vm.runInContext(src.slice(src.indexOf('function effortSel('),src.indexOf('const EFF_ZH')),c);
  return c.effortSel('key');
}
test('automatic effort is selected even when model has a default',()=>assert.match(render(null),/value="" selected>自动/));
test('unsupported configured default does not silently select first effort',()=>assert.match(render('ultra'),/value="" selected>自动/));
test('explicit effort wins',()=>assert.match(render('high','model','low'),/value="low" selected/));
test('unknown model does not borrow another model efforts',()=>assert(!render(null,'unknown').includes('id="chatEffort"')));
test('fast tier appears right before the lowest effort option',()=>{
  const html=render(null);
  assert.match(html,/value="" selected>自动<\/option><option value="fast" >快速<\/option><option value="low"/);
  assert.match(render('high','model','fast'),/value="fast" selected>快速/);
});
test('fast tier keeps effort selector visible when auto-switched to DeepSeek with no extra effort levels',()=>{
  const c={S:{chatAgent:'deepseek',chatModel:{key:'deepseek-chat'},chatEffort:{key:'fast'},chatFastPrev:{key:{agent:'cx',model:'model'}},agentOpts:{deepseek:{default_model:'deepseek-chat',models:[{id:'deepseek-chat',label:'DeepSeek Chat',efforts:[]}]},cx:{default_model:'model',models:[{id:'model',label:'Model Label',efforts:[{id:'low',label:'低'},{id:'high',label:'高'}]}]}}},L:x=>x,esc:String,agentLabel:x=>x==='deepseek'?'DeepSeek':x,CI:{model:'<svg class="model-icon"></svg>'},inlineModelUsage:()=>'',EFF_ZH:{}};
  vm.createContext(c);vm.runInContext(choices,c);vm.runInContext(src.slice(src.indexOf('function effortSel('),src.indexOf('const EFF_ZH')),c);
  const html=c.effortSel('key');
  assert.match(html,/DeepSeek Chat/);
  assert.match(html,/id="chatEffort"/);
  assert.match(html,/value="fast" selected>快速<\/option><option value="low"/);
});
test('model control exposes the agent label and model name accessibly with its icon',()=>{
  const html=render(null);
  assert.match(html,/aria-label="选择模型：Agent Label · Model Label"/);
  assert.match(html,/<svg class="model-icon"><\/svg><span class="composer-model-name">Model Label<\/span>/);
});
test('对话总集 exposes full manager efforts for auto and keeps fast on fixed-effort models',()=>{
  const feed='chat:summary-0123456789abcdef0123-all';
  const c={S:{chatAgent:'auto',chatModel:{},chatEffort:{[feed]:'xhigh'},agentOpts:{}},L:x=>x,esc:String,agentLabel:x=>x,CI:{model:''},inlineModelUsage:()=>'',isQaFeed:k=>k===feed,EFF_ZH:{low:'低',medium:'中',high:'高',xhigh:'很高',max:'最高',ultra:'极限'}};
  vm.createContext(c);vm.runInContext(choices,c);vm.runInContext(src.slice(src.indexOf('function effortSel('),src.indexOf('const EFF_ZH')),c);
  const autoHtml=c.effortSel(feed);
  for(const id of ['fast','low','medium','high','xhigh','max','ultra']) assert.match(autoHtml,new RegExp(`value="${id}"`));
  c.S.chatAgent='deepseek';
  c.S.agentOpts={deepseek:{default_model:'deepseek-chat',models:[{id:'deepseek-chat',label:'DeepSeek Chat',efforts:[]}]}};
  c.S.chatModel={[feed]:'deepseek-chat'};
  c.S.chatEffort={[feed]:'fast'};
  const fixedHtml=c.effortSel(feed);
  assert.match(fixedHtml,/value="" >自动<\/option><option value="fast" selected>快速<\/option>/);
});
