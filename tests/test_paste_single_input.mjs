import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const padSrc = fs.readFileSync(new URL('../src/pga/web/app-pad.js', import.meta.url), 'utf8');
const memoSrc = fs.readFileSync(new URL('../src/pga/web/app-memo.js', import.meta.url), 'utf8');
const pmdocSrc = fs.readFileSync(new URL('../src/pga/web/app-pmdoc.js', import.meta.url), 'utf8');

function makeTextarea(initial = '') {
  const listeners = {};
  const ta = {
    value: initial,
    selectionStart: initial.length,
    selectionEnd: initial.length,
    scrollTop: 0,
    hidden: false,
    dataset: {},
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    dispatchEvent(ev) {
      for (const fn of listeners[ev.type] || []) fn(ev);
    },
    setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
    setRangeText(text, start, end) {
      this.value = this.value.slice(0, start) + text + this.value.slice(end);
      this.selectionStart = this.selectionEnd = start + text.length;
    },
    focus() {},
    matches(sel) { return sel.includes('#pdDraft'); },
  };
  return { ta, listeners };
}

function padHarness() {
  const { ta } = makeTextarea('');
  const els = {
    '#padText': ta,
    '#padBg': { innerHTML: '', scrollTop: 0 },
    '#padList': { innerHTML: '' },
    '#padSend': { textContent: '', title: '', addEventListener() {} },
    '#padAgent': { innerHTML: '', addEventListener() {} },
    '#padGrip': { addEventListener() {} },
    '#padFold': { textContent: '' },
    '#padSt': { textContent: '', title: '' },
    '.app': { style: { setProperty() {} }, classList: { toggle() {}, add() {}, remove() {} } },
    '#pad': null,
    '#padhold': { insertAdjacentHTML() {} },
  };
  const asked = [];
  const toasts = [];
  const ctx = vm.createContext({
    S: { uid: 'u1', agents: [], view: 'stage', acc: {} },
    $: (s) => els[s] || null,
    L: (zh) => zh,
    esc: (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
    toast: (m) => toasts.push(m),
    api: async () => ({ rev: 1, text: ta.value, sent: [] }),
    stAsk: async (text) => { asked.push(text); return { key: 'chat:pad-' + asked.length }; },
    stOpen() {},
    show() {},
    setMini() {},
    agentLabel: (n) => n,
    localStorage: { getItem: () => null, setItem() {} },
    setInterval: () => 0,
    clearInterval() {},
    setTimeout,
    clearTimeout,
    document: {
      documentElement: { classList: { contains: () => false } },
      body: { insertAdjacentHTML() {} },
      querySelector: () => null,
      addEventListener() {},
    },
    window: { addEventListener() {} },
  });
  vm.runInContext(padSrc, ctx);
  return { ctx, ta, els, asked, toasts };
}

function memoHarness() {
  const asked = [];
  const host = {
    ST: { nodes: [], positionMarks: {}, groupColors: new Map(), focus: null },
    MM: { titles: {} },
    S: { uid: 'u1', view: 'stage', chats: [] },
    stAsk: async (text) => { asked.push(text); return { key: 'chat:memo-' + asked.length }; },
  };
  const ctx = vm.createContext({
    S: host.S,
    ST: host.ST,
    L: (zh) => zh,
    esc: (s) => String(s ?? ''),
    toast() {},
    localStorage: { getItem: () => null, setItem() {} },
    document: {
      documentElement: { classList: { contains: () => false } },
      addEventListener() {},
      querySelector: () => null,
      querySelectorAll: () => [],
    },
    window: null,
  });
  ctx.window = ctx;
  ctx.window.parent = ctx.window;
  ctx.window.top = host;
  Object.assign(ctx, host);
  ctx.window.addEventListener = () => {};
  vm.runInContext(memoSrc, ctx);
  return { ctx, asked };
}

function pmdocHarness() {
  const submitted = [];
  const host = { ST: { nodes: [{ key: 'chat:pm-a', id: 'manager' }] }, stOpen: (k) => ({ key: k, id: k }) };
  const ctx = vm.createContext({
    S: { uid: 'u1', chat: 'chat:pm-a', chatTurns: {}, dispatchLive: {}, att: [] },
    PM: { name: 'Test' },
    window: {},
    chatSend() {},
    document: { querySelector: () => null, querySelectorAll: () => [], addEventListener() {} },
    setInterval() {},
    setTimeout,
    clearTimeout,
    Event: class Event { constructor(type) { this.type = type; } },
    localStorage: { getItem: () => null, setItem() {} },
    L: (a) => a,
    loadChat: async () => {},
    boardRefresh() {},
    dispatchWindowRefresh() {},
    pmHost: () => host,
    toast() {},
    notice() {},
    rerenderComposer() {},
    api: async (url, opts) => {
      if (url.endsWith('/manager-submit')) submitted.push(opts.body.text);
      return { ok: true, entry: { tasks: [] } };
    },
  });
  ctx.window = ctx;
  vm.runInContext(pmdocSrc, ctx);
  return { ctx, submitted };
}

test('Pad: pasting multi-paragraph text wraps into a single indivisible block and unwraps on send', async () => {
  const { ctx, ta, els, asked, toasts } = padHarness();
  let prevented = false;
  ta.dispatchEvent({
    type: 'paste',
    clipboardData: { getData: (t) => (t === 'text/plain' ? '第一段背景\n\n第二段要求\n\n第三段细节' : '') },
    preventDefault() { prevented = true; },
  });
  assert.equal(prevented, true);
  assert.equal(ta.value, '<<<\n第一段背景\n\n第二段要求\n\n第三段细节\n>>>');
  assert.equal(ctx.paraRanges(ta.value).length, 1);
  assert.equal(toasts.length, 1);
  assert.ok(!els['#padList'].innerHTML.includes('&lt;&lt;&lt;'));

  ta.setSelectionRange(ta.value.length, ta.value.length);
  await ctx.padSend();
  assert.deepEqual(asked, ['第一段背景\n\n第二段要求\n\n第三段细节']);
});

test('Pad: single-paragraph paste, nested >>> lines, inside-fence paste, and Markdown code blocks behave cleanly', () => {
  const { ctx } = padHarness();
  assert.equal(ctx.padWrapPastedText('单段\n只有单换行', '', 0, 0), null);
  assert.equal(ctx.padWrapPastedText('```js\nconst a = 1;\n\nconst b = 2;\n```', '', 0, 0), null);

  const nested = ctx.padWrapPastedText('一段\n>>>\n\n二段', '', 0, 0);
  assert.equal(nested, '<<<<\n一段\n>>>\n\n二段\n>>>>');
  assert.equal(ctx.paraRanges(nested).length, 1);
  assert.equal(ctx.padUnwrapPasteFences(nested), '一段\n>>>\n\n二段');

  const inside = '<<<\n已有内容\n>>>';
  assert.equal(ctx.padWrapPastedText('甲\n\n乙', inside, 7, 7), null);

  const codeDoc = '看代码：\n```py\ndef a():\n    pass\n\ndef b():\n    pass\n```\n\n下一个想法';
  const ranges = ctx.paraRanges(codeDoc);
  assert.equal(ranges.length, 2);
  assert.equal(ctx.padUnwrapPasteFences(ranges[0].text), '看代码：\n```py\ndef a():\n    pass\n\ndef b():\n    pass\n```');
  assert.equal(ranges[1].text, '下一个想法');
});

test('Pad: selecting across multiple paragraphs sends the entire selection as one input', async () => {
  const { ctx, ta, els, asked } = padHarness();
  ta.value = '第一段想法\n\n第二段想法\n\n第三段想法';
  ta.dispatchEvent({ type: 'input' });
  ta.setSelectionRange(0, '第一段想法\n\n第二段想法'.length);
  ctx.padPaint();
  assert.equal(els['#padSend'].textContent, '发送选中内容 ▸');

  await ctx.padSend();
  assert.deepEqual(asked, ['第一段想法\n\n第二段想法']);
  const padState = vm.runInContext('PAD', ctx);
  assert.equal(padState.sent.length, 1);
  assert.equal(padState.sent[0].custom, true);
  // Custom selection must not be fuzzy-matched to a single paragraph as edited.
  assert.equal(ctx.padMatch().of.size, 0);
});

test('Memo: fenced paste stays one paragraph and selection overrides paragraph split on send', async () => {
  const { ctx, asked } = memoHarness();
  const wrapped = ctx.mmWrapPastedText('背景\n\n问题一\n\n问题二', '', 0, 0);
  assert.equal(wrapped, '<<<\n背景\n\n问题一\n\n问题二\n>>>');

  const doc = wrapped + '\n\n另一条备忘';
  assert.equal(ctx.mmParaAt(doc, 10), wrapped);
  assert.equal(ctx.mmParaAt(doc, doc.length - 1), '另一条备忘');

  const dummyEl = {
    querySelector: (s) => s === '.memob'
      ? { innerHTML: '', querySelectorAll: () => [], querySelector: () => null }
      : null,
    querySelectorAll: () => [],
  };
  const w = { id: 'm1', blocks: [{ t: 'text', v: doc }], el: dummyEl };
  await ctx.memoAskAt(w, 0, 10);
  assert.deepEqual(asked, ['背景\n\n问题一\n\n问题二']);

  // Selection across multiple paragraphs sends the entire selected text as one conversation.
  const multi = '段落A\n\n段落B\n\n段落C';
  const w2 = { id: 'm2', blocks: [{ t: 'text', v: multi }], el: dummyEl };
  await ctx.memoAskAt(w2, 0, 0, '段落A\n\n段落B');
  assert.deepEqual(asked[1], '段落A\n\n段落B');
});

test('Manager Doc: paste event wraps multi-paragraph text, Enter sends whole block, and selection sends whole selection', async () => {
  const { ctx, submitted } = pmdocHarness();
  const { ta } = makeTextarea('');
  const boxListeners = {};
  const box = {
    querySelector: (s) => (s === '#pdDraft' ? ta : null),
    addEventListener(type, fn) { (boxListeners[type] ||= []).push(fn); },
  };
  ctx.pdWire(ta);
  ctx.pdAttWire(box);

  let prevented = false;
  for (const fn of boxListeners.paste || []) {
    fn({
      target: ta,
      clipboardData: { files: [], getData: (t) => (t === 'text/plain' ? '长文本第一段\n\n长文本第二段' : '') },
      preventDefault() { prevented = true; },
    });
  }
  assert.equal(prevented, true);
  assert.equal(ta.value, '<<<\n长文本第一段\n\n长文本第二段\n>>>');

  const wrapped = ta.value;
  ta.value = wrapped + '\n\n独立后续任务';
  ta.setSelectionRange(wrapped.length, wrapped.length);

  // Enter sends the entire pasted block cleanly unwrapped, leaving the independent task.
  ta.dispatchEvent({ type: 'keydown', key: 'Enter', preventDefault() {} });
  assert.deepEqual(submitted, ['长文本第一段\n\n长文本第二段']);
  assert.equal(ta.value, '独立后续任务');

  // pdSplitByBlankGaps keeps fenced block as 1 chunk for attachment parts.
  assert.equal(ctx.pdSplitByBlankGaps(wrapped).chunks.length, 1);
  assert.equal(ctx.pdSplitByBlankGaps(wrapped + '\n\n另一段').chunks.length, 2);

  // Selection across multiple manual paragraphs sends the whole selection on Enter.
  ta.value = '需求1\n\n需求2\n\n需求3';
  ta.setSelectionRange(0, '需求1\n\n需求2'.length);
  ta.dispatchEvent({ type: 'keydown', key: 'Enter', preventDefault() {} });
  assert.equal(submitted[1], '需求1\n\n需求2');
  assert.equal(ta.value, '需求3');
});
