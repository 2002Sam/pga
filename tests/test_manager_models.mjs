import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../src/pga/web/app-pmdoc.js', import.meta.url), 'utf8');
const body = source.slice(source.indexOf('const pdEffortChoices'), source.indexOf('const PD_MARK'));
function page({agents = [], serverAgents = agents, options = {}, fail = []} = {}) {
  const calls = [];
  const context = {
    S: {uid: 'user', chat: 'chat:pm-pga', agents},
    L: zh => zh,
    document: {addEventListener() {}},
    localStorage: {getItem: () => null, setItem() {}},
    api: async url => {
      calls.push(url);
      if (url === "/v1/agents") return {agents:Object.fromEntries(serverAgents.map(a => [a.name, a]))};
      const name = decodeURIComponent(url.split('/agents/')[1].split('/')[0]);
      if (fail.includes(name)) throw Error('offline');
      return options[name] || {models: []};
    },
  };
  vm.createContext(context);
  vm.runInContext(body + '\nconst pdKey = () => S.chat;', context);
  return {context, calls};
}

test('the manager model menu lists advertised models from available agents', async () => {
  const {context} = page({
    agents: [{name: 'deepseek'}, {name: 'claude'}, {name: 'workbuddy'}, {name: 'gemini', available: false}],
    options: {
      deepseek: {models: [{id: 'deepseek-chat', label: 'DeepSeek Chat', efforts: []}]},
      claude: {models: [{id: 'opus', label: 'Claude Opus', efforts: [{id: 'high'}]}]},
      workbuddy: {models: []},
      gemini: {models: [{id: 'gemini-2.5-pro', label: 'Gemini 2.5 Pro', efforts: []}]},
    },
  });
  const groups = await context.pdModelGroups();
  assert.deepEqual([...groups.map(g => g.models[0].id)], ['deepseek-chat', 'opus']);
});

test('an agent that cannot list models is left out instead of breaking the menu', async () => {
  const {context} = page({
    agents: [{name: 'codex'}, {name: 'hermes'}, {name: 'antigravity'}],
    options: {
      codex: {models: [{id: 'gpt-6.2-astra', label: 'GPT-6.2-Astra', efforts: [{id: 'high'}]}]},
      hermes: {models: [{id: '', label: 'Hermes 默认模型', efforts: [{id: 'high'}]}]},
      antigravity: {models: [{id: 'gemini-4-neon-high', label: 'Neon High', efforts: []}]},
    },
    fail: ['hermes'],
  });
  const groups = await context.pdModelGroups();
  assert.deepEqual([...groups.map(g => g.agent)], ['codex', 'antigravity']);
  assert.equal(groups[0].models[0].id, 'gpt-6.2-astra');
});

test('without a local snapshot the menu discovers all connected agents', async () => {
  const {context} = page({
    serverAgents: [{name:'codex'}, {name:'claude'}, {name:'disabled', enabled:false}],
    options: {codex: {models: [{id: 'gpt-6.2-astra', efforts: []}]}, claude:{models:[{id:'opus', efforts:[]}]}, disabled:{models:[{id:'hidden'}]}},
  });
  const groups = await context.pdModelGroups();
  assert.deepEqual([...groups.map(g => g.agent)], ['codex', 'claude']);
});

test('manager shows one Neon model and sends the selected advertised variant', async () => {
  const base = 'gemini-4-neon';
  const {context} = page({agents:[{name:'antigravity'}], options:{antigravity:{
    models:['low','high','xhigh'].map(level => ({id:base + '-' + level})),
    default_model:base + '-low',
  }}});
  const [{models}] = await context.pdModelGroups();
  assert.equal(models.length, 1);
  assert.equal(models[0].label, 'Gemini 4 Neon');
  assert.deepEqual(Array.from(models[0].efforts, e => e.id), ['low','high','xhigh']);
  assert.equal(context.pdRequestModel(models[0], 'xhigh'), base + '-xhigh');
  assert.equal(context.pdRequestModel(models[0], ''), base + '-low');
});

test('a saved Orchestrator Neon choice drops obsolete manual strengths', () => {
  const {context} = page();
  context.pdChosenModel = () => ({id:'gemini-pro-orchestrator-neon', efforts:[{id:'high'}]});
  assert.deepEqual(Array.from(context.pdEfforts(), ([id]) => id), ['', 'fast']);
});
