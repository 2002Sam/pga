import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const treeSrc = fs.readFileSync('src/pga/web/tree.js', 'utf8');
const liveSrc = fs.readFileSync('src/pga/web/app-live.js', 'utf8');
const chatsSrc = fs.readFileSync('src/pga/web/app-chats.js', 'utf8');

function loadTree() {
  const window = {};
  const ctx = vm.createContext({
    window,
    document: { getElementById: () => null, createElement: () => ({}), head: { appendChild() {} } },
  });
  vm.runInContext(treeSrc, ctx);
  return window.PGATree;
}

function loadLive(PGATree) {
  const ctx = vm.createContext({
    S: {},
    L: (zh) => zh,
    esc: (s) => String(s ?? ''),
    md: (s) => String(s ?? ''),
    kfmt: (n) => String(n),
    dur: (s) => `${s}s`,
    document: { getElementById: () => null, addEventListener() {} },
    window: {},
    setInterval() {},
    liveSecs: () => '1.0',
    ...(PGATree ? { PGATree } : {}),
  });
  vm.runInContext(liveSrc, ctx);
  return ctx;
}

test('chatTime formats dates within a week as weekday and older dates as month/day', () => {
  const PGATree = loadTree();
  const now = new Date(2026, 10, 27, 13, 48, 0).getTime(); // 2026-11-27 (Fri)
  const mk = (y, m, d, h, min) => new Date(y, m - 1, d, h, min, 0).toISOString();

  assert.equal(PGATree.chatTime(mk(2026, 11, 27, 10, 19), now), '星期五 10:19');
  assert.equal(PGATree.chatTime(mk(2026, 11, 26, 9, 5), now), '星期四 09:05');
  assert.equal(PGATree.chatTime(mk(2026, 11, 21, 22, 30), now), '星期六 22:30');
  assert.equal(PGATree.chatTime(mk(2026, 11, 20, 10, 19), now), '11月20日 10:19');
  assert.equal(PGATree.chatTime(mk(2025, 11, 15, 8, 3), now), '2025年11月15日 08:03');
  assert.equal(PGATree.chatTime('', now), '');
  assert.equal(PGATree.chatTime('1970-01-01T00:00:00Z', now), '');

  PGATree.setLang('en');
  assert.equal(PGATree.chatTime(mk(2026, 11, 27, 10, 19), now), 'Fri 10:19');
  assert.match(PGATree.chatTime(mk(2026, 11, 20, 10, 19), now), /20 Nov.*10:19/);
});

test('chatTurnsHtml omits top .ctime and places formatted time inside .rmeta', () => {
  const PGATree = loadTree();
  const live = loadLive(PGATree);
  const realChatTime = PGATree.chatTime;
  const fixedNow = new Date(2026, 10, 27, 13, 48, 0).getTime();
  PGATree.chatTime = (iso) => realChatTime(iso, fixedNow);

  const recentAt = new Date(2026, 10, 27, 10, 19, 0).toISOString();
  const oldAt = new Date(2026, 10, 18, 9, 5, 0).toISOString();

  // PGATree.chat respects showTime: false
  const noTime = PGATree.chat([{ agent: 'codex', kind: 'answer', text: 'hi', at: recentAt, data: { model: 'gpt-6.2-astra' } }], { showTime: false });
  assert.doesNotMatch(noTime, /class="ctime"/);
  const withTime = PGATree.chat([{ agent: 'codex', kind: 'answer', text: 'hi', at: recentAt, data: { model: 'gpt-6.2-astra' } }]);
  assert.match(withTime, /<div class="ctime">星期五 10:19<\/div>/);

  // replyMeta and howMeta put time on the .rmeta line
  const rmetaRecent = live.replyMeta({ at: recentAt, model: 'gpt-6.2-astra', how: { effort: 'low', seconds: 12.9 } });
  assert.match(rmetaRecent, /<div class="rmeta" data-time="星期五 10:19">星期五 10:19 · gpt-6\.2-astra · 推理强度：low · 12\.9s<\/div>/);
  const rmetaOld = live.replyMeta({ at: oldAt, model: 'gpt-6.2-astra', how: { effort: 'low' } });
  assert.match(rmetaOld, /<div class="rmeta" data-time="11月18日 09:05">11月18日 09:05 · gpt-6\.2-astra/);
  const hmetaOld = live.howMeta({ at: oldAt, model: 'claude', effort: 'high' });
  assert.match(hmetaOld, /<div class="rmeta" data-time="11月18日 09:05">11月18日 09:05 · claude/);

  // chatTurnsHtml renders turns without .ctime above messages and includes time in .rmeta
  const chatsCtx = vm.createContext({
    S: {},
    L: (zh) => zh,
    esc: (s) => String(s ?? ''),
    md: (s) => `<p>${s}</p>`,
    agentLabel: (x) => x,
    isQaFeed: () => false,
    taskFeedOf: () => null,
    userActs: () => '',
    replyActs: () => '',
    procBlock: () => '',
    replyMeta: live.replyMeta,
    PGATree,
  });
  vm.runInContext(chatsSrc.slice(chatsSrc.indexOf('function chatTurnsHtml('), chatsSrc.indexOf('function secondHtml(')), chatsCtx);
  const html = chatsCtx.chatTurnsHtml([
    { role: 'user', text: 'hello', at: recentAt, run: 'r1' },
    { role: 'agent', agent: 'codex', model: 'gpt-6.2-astra', text: 'world', at: recentAt, run: 'r1', how: { effort: 'low', seconds: 12.9 } },
  ], 'chat:1');
  assert.doesNotMatch(html, /class="ctime"/);
  assert.match(html, /class="rmeta" data-time="星期五 10:19">星期五 10:19 · gpt-6\.2-astra/);
});
