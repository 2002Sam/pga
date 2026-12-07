import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const treeSrc = fs.readFileSync(new URL('../src/pga/web/tree.js', import.meta.url), 'utf8');
const chatsSrc = fs.readFileSync(new URL('../src/pga/web/app-chats.js', import.meta.url), 'utf8');
const liveSrc = fs.readFileSync(new URL('../src/pga/web/app-live.js', import.meta.url), 'utf8');

function makeElement(tag, { classes = [], dataset = {}, innerHTML = '' } = {}) {
  const cls = new Set(classes);
  const attrs = new Map();
  return {
    tagName: tag.toUpperCase(),
    dataset: { ...dataset },
    innerHTML,
    textContent: '',
    title: '',
    classList: {
      contains: (c) => cls.has(c),
      toggle: (c, force) => { const on = force === undefined ? !cls.has(c) : !!force; if (on) cls.add(c); else cls.delete(c); return on; },
      add: (...cs) => cs.forEach((c) => cls.add(c)),
      remove: (...cs) => cs.forEach((c) => cls.delete(c)),
    },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: (k) => attrs.get(k),
  };
}

function loadTree() {
  const ctx = vm.createContext({
    window: {},
    document: {
      getElementById: () => null,
      createElement: () => ({ id: '', textContent: '' }),
      head: { appendChild: () => {} },
    },
  });
  vm.runInContext(treeSrc, ctx);
  return ctx.window.PGATree;
}

function loadPageTranslate(boxes, apiImpl) {
  const toasts = [];
  const events = [];
  const headerBtn = makeElement('button', { classes: ['page-tr-btn'] });
  const root = {
    querySelectorAll(sel) {
      if (sel === '[data-trsrc]') return boxes.filter((b) => 'trsrc' in b.dataset);
      if (sel === '[data-tr-applied="1"]') return boxes.filter((b) => b.dataset.trApplied === '1');
      return [];
    },
  };
  const start = chatsSrc.indexOf('function secondHtml(');
  const end = chatsSrc.indexOf('/* on the stage,');
  const snippet = chatsSrc.slice(start, end);
  const ctx = vm.createContext({
    S: { uid: 'u1', view: 'chats', chat: 'chat:test' },
    L: (zh) => zh,
    esc: (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
    md: (s) => `<p>${s}</p>`,
    agentLabel: (a) => a,
    runEffortLabel: (e) => e || '',
    $: (sel) => (sel === '#cdlgIn' ? root : null),
    api: apiImpl,
    toast: (m) => toasts.push(m),
    AbortController,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
    document: {
      querySelectorAll: (sel) => (sel === '[data-page-tr]' ? [headerBtn] : []),
    },
    window: {
      dispatchEvent: (e) => events.push(e),
    },
  });
  vm.runInContext(snippet, ctx);
  return { ctx, toasts, events, headerBtn };
}

test('chat messages omit per-message 译 buttons and retain data-trsrc on content boxes', () => {
  const PGATree = loadTree();
  const html = PGATree.chat([
    { agent: 'you', kind: 'question', text: '你是什么模型？' },
    { agent: 'antigravity', kind: 'answer', text: '⚠ antigravity: invalid model selection', data: { model: 'gemini-4-neon-low' } },
    { agent: 'lead', kind: 'insight', text: 'Key finding in English' },
  ]);
  assert.doesNotMatch(html, /class="trbtn"/);
  assert.doesNotMatch(html, />译<\/button>/);
  assert.match(html, /class="ct md" data-i18n="1" data-trsrc="你是什么模型？"/);
  assert.match(html, /class="ct md" data-i18n="1" data-trsrc="⚠ antigravity: invalid model selection"/);

  const { ctx } = loadPageTranslate([], async () => ({ texts: [] }));
  const second = ctx.secondHtml('claude', { agent: 'codex', answer: 'Combined English answer', text: 'Original English text' });
  assert.doesNotMatch(second, /class="trbtn"/);
  assert.doesNotMatch(second, />译<\/button>/);
  assert.match(second, /data-trsrc="Combined English answer"/);
  assert.match(second, /data-trsrc="Original English text"/);
  assert.match(liveSrc, /pageTrButtonHtml/);
});

test('one-way EN->ZH detection skips Chinese and translates only English', () => {
  const { ctx } = loadPageTranslate([], async () => ({ texts: [] }));
  assert.equal(ctx.needsEnToZh('你是什么模型？'), false);
  assert.equal(ctx.needsEnToZh('我是 Google 打造的 Gemini 4 Neon 大语言模型。有什么我可以帮你的？'), false);
  assert.equal(ctx.needsEnToZh('用 PostgreSQL 做 source of truth'), false);
  assert.equal(ctx.needsEnToZh('这里是修复方案：\n```python\ndef calculate_total_price(items):\n    return sum(items)\n```'), false);
  assert.equal(ctx.needsEnToZh('```js\nconsole.log("hello world")\n```'), false);
  assert.equal(ctx.needsEnToZh('https://example.com/english/path'), false);

  assert.equal(ctx.needsEnToZh('⚠ antigravity: invalid model selection (--model "gemini-pro-orchestrator-neon" --effort "high"): --effort is not supported'), true);
  assert.equal(ctx.needsEnToZh('Hello, how can I help you today?'), true);
  assert.equal(ctx.needsEnToZh('Removed the "译" button from each message and added a page-level translation toggle.'), true);
});

test('whole-page translate toggles all English messages simultaneously, preserves Chinese, and caches', async () => {
  const zhQ = makeElement('div', { classes: ['ct', 'md'], dataset: { trsrc: '你是什么模型？' }, innerHTML: '<p>你是什么模型？</p>' });
  const zhA = makeElement('div', { classes: ['ct', 'md'], dataset: { trsrc: '我是 Google 打造的 Gemini 4 Neon 大语言模型。' }, innerHTML: '<p>我是 Google 打造的 Gemini 4 Neon 大语言模型。</p>' });
  const en1 = makeElement('div', { classes: ['ct', 'md'], dataset: { trsrc: 'Invalid model selection error.' }, innerHTML: '<p>Invalid model selection error.</p>' });
  const en2 = makeElement('div', { classes: ['ct', 'md'], dataset: { trsrc: 'Second English reply on the same page.' }, innerHTML: '<p>Second English reply on the same page.</p>' });
  const calls = [];
  const { ctx, headerBtn, events } = loadPageTranslate([zhQ, zhA, en1, en2], async (path, opts) => {
    calls.push({ path, body: opts.body });
    return { texts: opts.body.texts.map((t) => `中译：${t}`) };
  });

  await ctx.togglePageTranslate();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].body.lang, 'zh');
  assert.deepEqual(Array.from(calls[0].body.texts), ['Invalid model selection error.', 'Second English reply on the same page.']);
  assert.equal(zhQ.innerHTML, '<p>你是什么模型？</p>');
  assert.equal(zhA.innerHTML, '<p>我是 Google 打造的 Gemini 4 Neon 大语言模型。</p>');
  assert.equal(en1.innerHTML, '<p>中译：Invalid model selection error.</p>');
  assert.equal(en2.innerHTML, '<p>中译：Second English reply on the same page.</p>');
  assert.equal(headerBtn.classList.contains('on'), true);
  assert.equal(events.at(-1)?.detail.on, true);

  // Toggle OFF restores all translated messages immediately
  await ctx.togglePageTranslate();
  assert.equal(en1.innerHTML, '<p>Invalid model selection error.</p>');
  assert.equal(en2.innerHTML, '<p>Second English reply on the same page.</p>');
  assert.equal(headerBtn.classList.contains('on'), false);
  assert.equal(calls.length, 1);

  // Toggle ON again uses in-memory cache with zero new API calls
  await ctx.togglePageTranslate();
  assert.equal(calls.length, 1);
  assert.equal(en1.innerHTML, '<p>中译：Invalid model selection error.</p>');
  assert.equal(en2.innerHTML, '<p>中译：Second English reply on the same page.</p>');
});

test('toggling translation on a Chinese-only page makes no API call and informs the user', async () => {
  const zhOnly = makeElement('div', { classes: ['ct', 'md'], dataset: { trsrc: '今天天气不错，我们测试一下 Gemini 模型。' }, innerHTML: '<p>今天天气不错，我们测试一下 Gemini 模型。</p>' });
  let apiCalls = 0;
  const { ctx, toasts } = loadPageTranslate([zhOnly], async () => { apiCalls += 1; return { texts: [] }; });
  await ctx.togglePageTranslate();
  assert.equal(apiCalls, 0);
  assert.equal(toasts.length, 1);
  assert.match(toasts[0], /没有需要翻译的英文/);
});

test('splitTranslateChunks splits long English messages losslessly', () => {
  const { ctx } = loadPageTranslate([], async () => ({ texts: [] }));
  const longText = `${'Alpha sentence. '.repeat(200)}\n\n${'Beta paragraph. '.repeat(200)}`;
  const chunks = ctx.splitTranslateChunks(longText, 1200);
  assert.ok(chunks.length >= 2);
  assert.ok(chunks.every((c) => c.text.length <= 1200));
  assert.equal(chunks.map((c) => c.sep + c.text).join(''), longText);
});

test('syncPageTranslation auto-translates newly rendered English messages when page translation is active', async () => {
  const en1 = makeElement('div', { classes: ['ct', 'md'], dataset: { trsrc: 'First English message' }, innerHTML: '<p>First English message</p>' });
  const boxes = [en1];
  const calls = [];
  const { ctx } = loadPageTranslate(boxes, async (path, opts) => {
    calls.push(Array.from(opts.body.texts));
    return { texts: opts.body.texts.map((t) => `译文:${t}`) };
  });
  await ctx.togglePageTranslate();
  assert.equal(en1.innerHTML, '<p>译文:First English message</p>');

  // Simulate re-render with original HTML + a newly arrived English reply + Chinese reply
  const en1Fresh = makeElement('div', { classes: ['ct', 'md'], dataset: { trsrc: 'First English message' }, innerHTML: '<p>First English message</p>' });
  const zhNew = makeElement('div', { classes: ['ct', 'md'], dataset: { trsrc: '这是新的中文回复' }, innerHTML: '<p>这是新的中文回复</p>' });
  const en2 = makeElement('div', { classes: ['ct', 'md'], dataset: { trsrc: 'Second English reply' }, innerHTML: '<p>Second English reply</p>' });
  boxes.splice(0, boxes.length, en1Fresh, zhNew, en2);
  ctx.syncPageTranslation();
  // Cached message updates synchronously on re-render
  assert.equal(en1Fresh.innerHTML, '<p>译文:First English message</p>');
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(calls, [['First English message'], ['Second English reply']]);
  assert.equal(zhNew.innerHTML, '<p>这是新的中文回复</p>');
  assert.equal(en2.innerHTML, '<p>译文:Second English reply</p>');
});
