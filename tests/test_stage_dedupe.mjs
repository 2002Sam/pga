import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const stageSrc = fs.readFileSync(new URL('../src/pga/web/app-stage.js', import.meta.url), 'utf8');
const chatsSrc = fs.readFileSync(new URL('../src/pga/web/app-chats.js', import.meta.url), 'utf8');
const feedCode = chatsSrc.slice(chatsSrc.indexOf('function isQaFeed('), chatsSrc.indexOf('async function openSourceChat('));
const normCode = stageSrc.slice(stageSrc.indexOf('function stCanonicalChatKey('), stageSrc.indexOf('function showStage('));

function makeCtx() {
  const ctx = {};
  vm.createContext(ctx);
  vm.runInContext(feedCode + '\n' + normCode, ctx);
  return ctx;
}

test('stNormalizeStageNodes merges legacy -qa/-execute/-all feed windows into one canonical -all window and remaps references', () => {
  const ctx = makeCtx();
  const hash = '0123456789abcdef0123';
  const nodes = [
    { id: 'w-qa', type: 'win', key: `chat:summary-${hash}-qa`, lastUsedAt: 100, prog: { draft: '未发送草稿' }, kids: ['kid1'] },
    { id: 'w-exec', type: 'win', key: `chat:summary-${hash}-execute`, lastUsedAt: 200 },
    { id: 'w-all', type: 'win', key: `chat:summary-${hash}-all`, mini: true, lastUsedAt: 300 },
    { id: 'kid1', type: 'win', key: 'chat:branch-1', par: 'w-qa', from: `chat:summary-${hash}-qa` },
    { id: 'mgr', type: 'win', key: 'chat:pm-pga', managerProject: 'PGA', managerBeside: 'w-qa' },
    { id: 'world', type: 'world', win: 'w-qa' },
    { id: 'card', type: 'conv', key: `chat:summary-${hash}-execute`, win: 'w-qa' },
  ];

  const { changed, remap } = ctx.stNormalizeStageNodes(nodes, 'w-qa');
  assert.equal(changed, true);

  const feedWins = nodes.filter(n => n.type === 'win' && n.key === `chat:summary-${hash}-all`);
  assert.equal(feedWins.length, 1);
  // Expanded + focused w-qa beats minimized w-all and unfocused w-exec
  assert.equal(feedWins[0].id, 'w-qa');
  assert.equal(feedWins[0].prog?.draft, '未发送草稿');
  assert.equal(remap.get('w-exec'), 'w-qa');
  assert.equal(remap.get('w-all'), 'w-qa');
  // Duplicate conv card for an already-open window is dropped
  assert.equal(nodes.some(n => n.id === 'card'), false);
  // References and origin keys are remapped/normalized
  assert.equal(nodes.find(n => n.id === 'kid1').from, `chat:summary-${hash}-all`);
  assert.equal(nodes.find(n => n.id === 'mgr').managerBeside, 'w-qa');
  assert.equal(nodes.find(n => n.id === 'world').win, 'w-qa');
});

test('stNormalizeStageNodes preserves draft from dropped duplicate when kept window has no draft', () => {
  const ctx = makeCtx();
  const hash = 'abcdef0123456789abcd';
  const nodes = [
    { id: 'w-old', type: 'win', key: `chat:summary-${hash}-qa`, lastUsedAt: 100, prog: { draft: '保留我' } },
    { id: 'w-new', type: 'win', key: `chat:summary-${hash}-all`, lastUsedAt: 500 },
    { id: 'mgr', type: 'win', key: 'chat:pm-pga', managerProject: 'PGA', managerBeside: 'w-old' },
  ];

  const { changed, remap } = ctx.stNormalizeStageNodes(nodes, 'w-new');
  assert.equal(changed, true);
  assert.equal(nodes.filter(n => n.type === 'win' && n.key === `chat:summary-${hash}-all`).length, 1);
  const kept = nodes.find(n => n.id === 'w-new');
  assert.ok(kept);
  assert.equal(kept.prog?.draft, '保留我');
  assert.equal(remap.get('w-old'), 'w-new');
  assert.equal(nodes.find(n => n.id === 'mgr').managerBeside, 'w-new');
});

test('stCanonicalChatKey maps legacy feed keys to -all and leaves regular chats untouched', () => {
  const ctx = makeCtx();
  const hash = '0123456789abcdef0123';
  assert.equal(ctx.stCanonicalChatKey(`chat:summary-${hash}-qa`), `chat:summary-${hash}-all`);
  assert.equal(ctx.stCanonicalChatKey(`chat:summary-${hash}-execute`), `chat:summary-${hash}-all`);
  assert.equal(ctx.stCanonicalChatKey(`chat:summary-${hash}-all`), `chat:summary-${hash}-all`);
  assert.equal(ctx.stCanonicalChatKey('chat:pm-pga'), 'chat:pm-pga');
  assert.equal(ctx.stCanonicalChatKey('chat:abc'), 'chat:abc');
});

test('restoring the default manager keeps its conversation and draft after the category rename', () => {
  const manager = {id:'mgr', type:'win', key:'chat:pm-old', managerProject:'日常对话', prog:{draft:'继续'}};
  const chat = {id:'chat', type:'win', key:'chat:old', creationGroup:{id:'pj:日常对话', name:'日常对话'}};
  const ctx = makeCtx();
  assert.ok(ctx.stNormalizeStageNodes([manager, chat], manager.id).changed);
  assert.equal(manager.managerProject, '默认');
  assert.equal(chat.creationGroup.id, 'pj:默认');
  assert.equal(manager.key, 'chat:pm-old');
  assert.equal(manager.prog.draft, '继续');
  assert.equal(ctx.stNormalizeStageNodes([manager, chat], manager.id).changed, false);
});
