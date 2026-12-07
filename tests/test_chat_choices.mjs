import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const core = fs.readFileSync('src/pga/web/app-core.js', 'utf8');
const code = core.slice(core.indexOf('function chatChoiceKey('), core.indexOf('window.S = S;'));
function setup(values = new Map()) {
  const S = {uid:'user',chat:'a',chatAgent:'auto',chatModel:{},chatEffort:{}};
  const c = vm.createContext({S,store:{get:k=>values.get(k),set:(k,v)=>values.set(k,v)}});
  vm.runInContext(code,c);
  return {S,c,values,run:s=>vm.runInContext(s,c)};
}
test('a fresh window ignores legacy agent, effort and branch preferences',()=>{
  const h=setup(new Map([['pga_chat_agent','claude'], ['pga_chat_choice:user:a',JSON.stringify({agent:'codex',model:'old',effort:'high'})]]));
  h.S.chatLoadedChoices={a:{agent:'claude',model:'saved',effort:'high'}};
  h.run('chatChoiceRestore()');
  assert.deepEqual({...h.run('chatChoiceRead("a")')},{agent:'auto',model:'',effort:''});
});
test('manual selections survive redraws, and opening another composer starts on auto',()=>{
  const h=setup(); h.run('chatChoiceRestore()');
  h.S.chatAgent='codex'; h.S.chatModel.a='picked'; h.S.chatEffort.a='high';
  h.run('chatChoiceSave(); chatChoiceRestore()');
  assert.equal(h.S.chatEffort.a,'high');
  for (const key of ['b','a','']) {
    h.S.chat=key; h.run('chatChoiceRestore()');
    assert.deepEqual({...h.run('chatChoiceRead(chatChoiceKey())')},{agent:'auto',model:'',effort:''});
  }
});

test('assignment, actual routing and manual choice share a window without pinning auto',()=>{
  const h=setup();
  h.run('chatChoiceRestore()');
  h.S.chatAssignments={a:{agent:'codex',model:'a',effort:'high'}};
  assert.deepEqual({...h.run('chatShownChoice("a")')},{agent:'codex',model:'a',effort:'high'});
  h.S.chatTurns={a:[{role:'agent',run:'1',agent:'gemini',model:'neon',how:{effort:'low'}}]};
  assert.deepEqual({...h.run('chatShownChoice("a")')},{agent:'gemini',model:'neon',effort:'low'});
  assert.equal(h.run('chatChoiceRead("a").agent'),'auto');
  h.S.chatAgent='codex'; h.S.chatModel.a='b'; h.run('chatChoiceSave()');
  assert.deepEqual({...h.run('chatShownChoice("a")')},{agent:'codex',model:'b',effort:''});
});

test('a new running Neon medium turn supersedes the previous XHigh selection',()=>{
  const h=setup(); h.run('chatChoiceRestore()');
  h.S.chatAgent='antigravity'; h.S.chatModel.a='gemini-4-neon-xhigh'; h.run('chatChoiceSave()');
  h.S.live={key:'a',run:{id:'new',agent:'antigravity',env:{model:'gemini-4-neon-medium',effort:'medium'}}};
  assert.deepEqual({...h.run('chatShownChoice("a")')},{agent:'antigravity',model:'gemini-4-neon-medium',effort:'medium'});
});
