import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../src/pga/web/app-pmdoc.js', import.meta.url), 'utf8');
function page(storage = new Map(), chat = 'chat:pm-pga', uid = 'user') {
  const context = {
    S: {uid, chat}, document: {addEventListener() {}}, L: zh => zh, esc: s => s,
    localStorage: {getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value)},
  };
  vm.createContext(context);
  vm.runInContext(source.slice(source.indexOf('const pdEffortChoices'), source.indexOf('const PD_MARK')) + '\nconst pdKey = () => S.chat;', context);
  context.select = value => context.pdEffortSet({querySelector: selector => selector === 'output' ? {} : {setAttribute() {}}}, value);
  return context;
}

test('fast tier sits immediately before the lowest thinking intensity and defaults model to DeepSeek', () => {
  const storage = new Map(), ui = page(storage);
  assert.deepEqual(Array.from(ui.pdEfforts(), e => e[0]).slice(0, 3), ['', 'fast', 'low']);
  ui.select(1);
  assert.equal(ui.pdSelectedEffort(), 'fast');
  assert.equal(ui.pdChosenModel()?.agent, 'deepseek');
  assert.equal(ui.pdChosenModel()?.id, 'deepseek-chat');
  assert.match(ui.pdEffortControl(), /<output>快速<\/output>/);
  // Dragging away from fast restores the previous model (Auto model) and keeps full slider scale.
  ui.select(3);
  assert.equal(ui.pdSelectedEffort(), 'medium');
  assert.equal(ui.pdChosenModel(), null);
});

test('selecting fast from a manual model defaults to DeepSeek and restores on exit', () => {
  const storage = new Map(), ui = page(storage);
  const gpt = {agent: 'chatgpt', id: 'gpt-6.2-astra', label: 'GPT-6.2-Astra', efforts: [{id: 'low'}, {id: 'high'}]};
  ui.pdSaveModel('user:chat:pm-pga', gpt);
  ui.select(3);
  assert.equal(ui.pdSelectedEffort(), 'high');
  ui.select(1);
  assert.equal(ui.pdSelectedEffort(), 'fast');
  assert.equal(ui.pdChosenModel()?.agent, 'deepseek');
  ui.select(0);
  assert.equal(ui.pdSelectedEffort(), '');
  assert.equal(ui.pdChosenModel()?.id, 'gpt-6.2-astra');
});

test('medium survives document redraw and a fresh page, including submitted selection', () => {
  const storage = new Map(), first = page(storage);
  first.select(3.1);
  assert.equal(first.pdSelectedEffort(), 'medium');
  assert.match(first.pdEffortControl(), /<output>中<\/output>/);
  const reloaded = page(storage);
  assert.equal(reloaded.pdSelectedEffort(), 'medium');
  assert.match(reloaded.pdEffortControl(), /value="3"/);
});

test('auto selection is saved and managers/users have separate preferences', () => {
  const storage = new Map(), first = page(storage);
  first.select(3);
  assert.equal(page(storage, 'chat:pm-other').pdSelectedEffort(), '');
  assert.equal(page(storage, 'chat:pm-pga', 'other-user').pdSelectedEffort(), '');
  first.select(0);
  assert.equal(page(storage).pdSelectedEffort(), '');
});

test('saved effort uses its ID across different model slider options', () => {
  const storage = new Map(), first = page(storage);
  vm.runInContext("pdModels.set(pdChoiceKey(), {efforts:[{id:'medium'}, {id:'high'}]})", first);
  first.select(2);
  assert.equal(first.pdSelectedEffort(), 'medium');
  assert.equal(page(storage).pdSelectedEffort(), 'medium');
});

test('invalid saved values and unavailable storage do not break the composer', () => {
  const context = page(new Map([['pga_manager_effort:user:chat:pm-pga', 'invalid']]));
  assert.equal(context.pdSelectedEffort(), '');
  context.localStorage.getItem = context.localStorage.setItem = () => { throw Error('unavailable'); };
  context.select(3);
  assert.equal(context.pdSelectedEffort(), 'medium');
});

test('switching provider keeps the effort id and exposes model-specific levels', () => {
  const ui = page();
  const model = levels => ui.pdSaveModel('user:chat:pm-pga', {agent:'channel', id:'model', efforts:levels.map(id => ({id}))});
  model(['off','low','high','max']);
  ui.select(4);
  assert.equal(ui.pdSelectedEffort(), 'high');
  model(['minimal','medium','extra','high','xhigh','ultra']);
  assert.equal(ui.pdSelectedEffort(), 'high');
  assert.deepEqual(Array.from(ui.pdEfforts(), e => e[0]), ['', 'fast', 'minimal','medium','high','xhigh','ultra','extra']);
  model(['none','on']);
  assert.equal(ui.pdSelectedEffort(), '');
  ui.select(2);
  assert.equal(ui.pdSelectedEffort(), 'none');
});
