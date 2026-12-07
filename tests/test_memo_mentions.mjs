import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const stageSrc = fs.readFileSync(new URL('../src/pga/web/app-stage.js', import.meta.url), 'utf8');
const memoSrc = fs.readFileSync(new URL('../src/pga/web/app-memo.js', import.meta.url), 'utf8');

function stageHarness() {
  const arena = { scrollLeft: 0, clientWidth: 1000 };
  const nodes = [
    { type: 'win', id: 'w1', key: 'chat:resume', title: '简历投递', ord: 0 },
    { type: 'win', id: 'w2', key: 'chat:pm-job', managerProject: '秋招', title: '秋招 · 管理员', ord: 1, managerParked: true },
    { type: 'win', id: 'w3', file: { path: '/tmp/req.pdf', uid: 'u1', web: false }, title: '申请要求.pdf', ord: 2 },
    { type: 'win', id: 'memo-m1', memo: 'm1', ord: 3 },
  ];
  const pos = new Map([
    ['w1', { x: 100, w: 500, y: 0 }],
    ['w3', { x: 700, w: 500, y: 0 }],
  ]);
  const ST = { nodes, pos, focus: 'w1', markOwner: 'u1', positionMarks: {}, markHistory: [], markIndex: -1, groupColors: new Map([['pj:秋招', '#e0954a']]) };
  let mapCalls = 0, saveCalls = 0;
  const ctx = vm.createContext({
    ST, PG: { cur: 'p1' }, S: { uid: 'u1', view: 'stage' },
    $: s => (s === '#starena' ? arena : null),
    clearTimeout() {}, stSavePositionMarks() { saveCalls++; }, stMap() { mapCalls++; },
    pgMarkReading: () => null, stNodeTitle: n => n.title || n.key || n.id,
    toast() {}, L: (zh) => zh, stId: () => 'gen1',
    localStorage: { getItem: () => null, setItem() {} },
    window: {},
  });
  vm.runInContext(stageSrc.slice(stageSrc.indexOf('const ST_AUTO_MARKS'), stageSrc.indexOf('function stReorderStop(')), ctx);
  return { ctx, ST, nodes, get mapCalls() { return mapCalls; }, get saveCalls() { return saveCalls; } };
}

function memoHarness(stageOverrides = {}) {
  const host = {
    ST: {
      nodes: [
        { type: 'win', id: 'w1', key: 'chat:resume', title: '简历投递', ord: 0, run: true },
        { type: 'win', id: 'w2', key: 'chat:pm-job', managerProject: '秋招', title: '秋招 · 管理员', ord: 1, managerParked: true },
        { type: 'win', id: 'w3', file: { path: '/docs/req.pdf', uid: 'u1', web: false }, title: '申请要求.pdf', ord: 2 },
        { type: 'win', id: 'memo-self', memo: 'self', ord: 3 },
        { type: 'win', id: 'memo-other', memo: 'other', ord: 4 },
        { type: 'win', id: 'pad', pad: true, ord: 5 },
      ],
      positionMarks: {
        '1': { digit: '1', id: 'w1', key: 'chat:resume', page: 'p1', title: '简历投递' },
      },
      groupColors: new Map([['pj:秋招', '#e0954a'], ['pj:PGA', '#5b8def']]),
      focus: 'w1',
    },
    MM: { titles: { other: '其他备忘' } },
    PJ: { catalog: { names: ['秋招', 'PGA'] } },
    S: { uid: 'u1', view: 'stage', chats: [{ key: 'chat:linux', title: 'PGA Linux 启动排查', project: 'PGA' }] },
    recentItems: () => [{ item: 'chat:linux', title: 'PGA Linux 启动排查', project: 'PGA' }],
    stPmCats: () => [{ id: 'pj:秋招', name: '秋招' }, { id: 'pj:PGA', name: 'PGA' }],
    stGroupOf: n => (n.key === 'chat:resume' ? { id: 'pj:秋招', name: '秋招', c: '#e0954a' } : null),
    stNodeTitle: n => n.title || n.key,
    stTitle: k => k,
    stBusy: n => !!n.run,
    stFindMark: target => {
      const marks = Object.values(host.ST.positionMarks);
      if (target?.type === 'win') return marks.find(m => m.id === target.id || (target.key && m.key === target.key)) || null;
      if (target?.kind === 'conv') return marks.find(m => m.key === target.key) || null;
      if (target?.kind === 'mgr') return marks.find(m => m.managerProject === target.project) || null;
      return null;
    },
    stEnsureMark: () => ({ mark: { digit: '2' }, created: true, full: false }),
    stReturnToMark: () => {},
    stOpen: () => {},
    mgOpen: () => {},
    stAsk: async () => ({ key: 'chat:new1' }),
    pmResolveManager: async (name) => ({ project: name, manager: `chat:pm-${name}` }),
    ...stageOverrides,
  };
  const listeners = {};
  const ctx = vm.createContext({
    S: host.S, ST: host.ST,
    L: (zh) => zh,
    esc: s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
    toast() {},
    localStorage: { getItem: () => null, setItem() {} },
    document: {
      documentElement: { classList: { contains: () => false } },
      addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
      querySelector: () => null,
      querySelectorAll: () => [],
    },
    window: null,
  });
  ctx.window = ctx;
  ctx.window.parent = ctx.window;
  ctx.window.top = host;
  // Make mmStageHost pick our mock host
  Object.assign(ctx, host);
  ctx.window.addEventListener = () => {};
  vm.runInContext(memoSrc, ctx);
  return { ctx, host };
}

test('stEnsureMark assigns marks for open conversations, parked managers, files, and unopened managers without duplicates', () => {
  const { ctx, ST, nodes } = stageHarness();
  const r1 = ctx.stEnsureMark(nodes[0]);
  assert.equal(r1.created, true);
  assert.equal(r1.mark.digit, '1');
  assert.equal(ST.positionMarks['1'].key, 'chat:resume');

  // Re-mentioning the same conversation reuses mark 1.
  const r1Again = ctx.stEnsureMark({ kind: 'conv', key: 'chat:resume', title: '简历投递' });
  assert.equal(r1Again.created, false);
  assert.equal(r1Again.mark.digit, '1');

  // Parked manager gets mark 2 with managerProject preserved.
  const r2 = ctx.stEnsureMark(nodes[1]);
  assert.equal(r2.created, true);
  assert.equal(r2.mark.digit, '2');
  assert.equal(ST.positionMarks['2'].managerProject, '秋招');
  assert.equal(ctx.stFindMark({ kind: 'mgr', project: '秋招' }).digit, '2');

  // Open file gets mark 3 with resource.file preserved.
  const r3 = ctx.stEnsureMark(nodes[2]);
  assert.equal(r3.created, true);
  assert.equal(r3.mark.digit, '3');
  assert.equal(ST.positionMarks['3'].resource.file.path, '/tmp/req.pdf');

  // Unopened category manager gets mark 4.
  const r4 = ctx.stEnsureMark({ kind: 'mgr', key: 'chat:pm-pga', project: 'PGA', title: 'PGA · 管理员' });
  assert.equal(r4.created, true);
  assert.equal(r4.mark.digit, '4');
  assert.equal(ST.positionMarks['4'].managerProject, 'PGA');

  // Deleting mark 2 frees digit 2 cleanly.
  assert.equal(ctx.stDeleteMark(ST.positionMarks['2']), true);
  assert.equal(ST.positionMarks['2'], undefined);
  const r5 = ctx.stEnsureMark({ kind: 'conv', key: 'chat:extra', title: 'Extra' });
  assert.equal(r5.mark.digit, '2');
});

test('stEnsureMark evicts the oldest mark when marks 1-5 are occupied', () => {
  const { ctx, ST } = stageHarness();
  for (let i = 1; i <= 5; i++) {
    ST.positionMarks[String(i)] = {
      digit: String(i), id: 'x' + i, key: 'chat:' + i, page: 'p1',
      markedAt: i === 3 ? 100 : 200 + i,
    };
  }
  const r = ctx.stEnsureMark({ kind: 'conv', key: 'chat:10', title: 'Tenth' });
  assert.equal(r.full, false);
  assert.equal(r.created, true);
  assert.equal(r.mark.digit, '3');
  assert.equal(r.mark.key, 'chat:10');
  assert.equal(r.evicted.id, 'x3');
  assert.equal(Object.keys(ST.positionMarks).length, 5);
});

test('mmRenderEditableHtml and mmReadEditable round-trip checkboxes, inline mentions, and browser newlines', () => {
  const { ctx } = memoHarness();
  const html = ctx.mmRenderEditableHtml('11.25\n- [ ] 1. 简历投递 [[ref:conv:chat:resume|简历投递]]\n- [x] 2. 申请 [[ref:mgr:%E7%A7%8B%E6%8B%9B|秋招 · 管理员]]');
  assert.match(html, /class="mchk"[^>]*data-mchk="0"/);
  assert.match(html, /class="mchk"[^>]*data-mchk="1"/);
  assert.match(html, /class="mmention"[^>]*data-kind="conv"[^>]*data-key="chat:resume"/);
  assert.match(html, /class="mmention"[^>]*data-kind="mgr"[^>]*data-key="%E7%A7%8B%E6%8B%9B"/);

  // Build lightweight DOM tree mimicking editable children + sentinel <br> + browser <div>.
  const textNode = v => ({ nodeType: 3, nodeValue: v });
  const elNode = (tag, cls, dataset, children = []) => ({
    nodeType: 1, tagName: tag,
    classList: { contains: c => cls.includes(c) },
    dataset, childNodes: children,
  });

  const editable = elNode('DIV', [], {}, [
    textNode('11.25\n'),
    elNode('SPAN', ['mchk'], { mchk: '0' }),
    textNode('1. 简历投递 '),
    elNode('SPAN', ['mmention'], { kind: 'conv', key: 'chat:resume', title: '简历投递' }),
    textNode('\n'),
    elNode('SPAN', ['mchk'], { mchk: '1' }),
    textNode('2. 申请 '),
    elNode('SPAN', ['mmention'], { kind: 'mgr', key: '%E7%A7%8B%E6%8B%9B', title: '秋招 · 管理员' }),
    textNode('\n'),
    elNode('BR', [], { mmSentinel: '1' }),
  ]);
  assert.equal(
    ctx.mmReadEditable(editable),
    '11.25\n- [ ] 1. 简历投递 [[ref:conv:chat:resume|简历投递]]\n- [x] 2. 申请 [[ref:mgr:%E7%A7%8B%E6%8B%9B|秋招 · 管理员]]\n'
  );

  // Browser <div><br></div> blank-line normalization.
  const divEditable = elNode('DIV', [], {}, [
    elNode('DIV', [], {}, [textNode('a')]),
    elNode('DIV', [], {}, [elNode('BR', [], {})]),
    elNode('DIV', [], {}, [textNode('b')]),
  ]);
  assert.equal(ctx.mmReadEditable(divEditable), 'a\n\nb');

  // Clean memoTitle strips checkbox & mention markup.
  assert.equal(
    ctx.memoTitle({ blocks: [{ t: 'text', v: '- [ ] 1. 简历投递 [[ref:conv:chat:resume|简历优化]]' }] }),
    '1. 简历投递 简历优化'
  );
});

test('mmCollectCandidates shows all open pages and managers by default on @, ranks local matches into rag, and merges backend L1 hits', () => {
  const { ctx } = memoHarness();
  // Line without matching text: all open pages stay in 'open' and unopened managers in 'managers'.
  const plain = ctx.mmCollectCandidates('self', '', '随便写点东西@');
  const openItems = plain.filter(x => x.group === 'open');
  const mgrItems = plain.filter(x => x.group === 'managers');
  assert.deepEqual(Array.from(openItems, x => `${x.kind}:${x.key}`), [
    'conv:chat:resume',
    'file:%2Fdocs%2Freq.pdf',
    'memo:other',
    'pad:pad',
    'mgr:%E7%A7%8B%E6%8B%9B',
  ]);
  assert.equal(openItems[0].markDigit, '1');
  assert.equal(openItems[0].running, true);
  assert.deepEqual(Array.from(mgrItems, x => x.project), ['PGA']);

  // Line with task text '1. 简历投递@' immediately promotes matching open pages into 'rag' at 0ms.
  const localRag = ctx.mmCollectCandidates('self', '', '1. 简历投递@');
  const ragItems = localRag.filter(x => x.group === 'rag');
  assert.ok(ragItems.some(x => x.key === 'chat:resume'));
  assert.ok(!localRag.filter(x => x.group === 'open').some(x => x.key === 'chat:resume'), 'no duplicate in open group');
  const actions = localRag.filter(x => x.group === 'action');
  assert.equal(actions.length, 1);
  assert.equal(actions[0].taskText, '简历投递');

  // Merging backend L1 RAG hits enriches live marks/status, deduplicates, and surfaces knowledge docs.
  const merged = ctx.mmCollectCandidates('self', '', '2. 查看申请要求的文件@', [
    { kind: 'conv', key: 'chat:resume', title: '简历投递', project: '秋招', snippet: '…简历投递进度…', open: true },
    { kind: 'mgr', key: 'PGA', project: 'PGA', title: 'PGA · 管理员', snippet: '分类下 2 段相关对话', open: false },
    { kind: 'doc', key: 'doc-42', title: '2026 申请要求清单.pdf', snippet: '…需要成绩单与推荐信…', open: false },
  ]);
  const mRag = merged.filter(x => x.group === 'rag');
  assert.deepEqual(Array.from(mRag, x => `${x.kind}:${x.key}`), [
    'conv:chat:resume',
    'mgr:PGA',
    'doc:doc-42',
  ]);
  assert.equal(mRag[0].markDigit, '1');
  assert.equal(mRag[0].running, true);
  assert.equal(mRag[2].snippet, '…需要成绩单与推荐信…');
  assert.ok(!merged.filter(x => x.group === 'managers').some(x => x.project === 'PGA'));

  // Searching "管理员" filters to both open and unopened managers.
  const mgrSearch = ctx.mmCollectCandidates('self', '管理员', '');
  assert.deepEqual(Array.from(mgrSearch.filter(x => x.kind === 'mgr'), x => x.project), ['秋招', 'PGA']);

  // Searching "linux" surfaces closed historical conversation.
  const histSearch = ctx.mmCollectCandidates('self', 'linux', '');
  assert.ok(histSearch.some(x => x.group === 'history' && x.key === 'chat:linux'));

  // Searching by mark digit "1" finds mark 1.
  const digitSearch = ctx.mmCollectCandidates('self', '1', '');
  assert.ok(digitSearch.some(x => x.key === 'chat:resume'));
});

test('mmEnsureMarkForItem resolves unopened category manager before marking, and memoOpenRef routes via mark or direct open', async () => {
  const calls = [];
  const { ctx, host } = memoHarness({
    stEnsureMark(target) { calls.push(['mark', target]); return { mark: { digit: '3' }, created: true, full: false }; },
    stReturnToMark(mark) { calls.push(['return', mark.digit]); },
    mgOpen(proj) { calls.push(['mgOpen', proj]); },
    stOpen(key) { calls.push(['stOpen', key]); },
  });

  const mr = await ctx.mmEnsureMarkForItem(host, { kind: 'mgr', key: 'PGA', project: 'PGA', title: 'PGA · 管理员' });
  assert.equal(mr.mark.digit, '3');
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0])), ['mark', { kind: 'mgr', key: 'chat:pm-PGA', project: 'PGA', title: 'PGA · 管理员' }]);

  // Marked conversation jumps through stReturnToMark.
  ctx.memoOpenRef({ kind: 'conv', key: 'chat:resume', title: '简历投递' });
  assert.deepEqual(calls[1], ['return', '1']);

  // Unmarked closed manager opens via mgOpen.
  ctx.memoOpenRef({ kind: 'mgr', key: 'PGA', title: 'PGA · 管理员' });
  assert.deepEqual(calls[2], ['mgOpen', 'PGA']);

  // Unmarked closed conversation opens via stOpen.
  ctx.memoOpenRef({ kind: 'conv', key: 'chat:linux', title: 'Linux' });
  assert.deepEqual(calls[3], ['stOpen', 'chat:linux']);

  // Knowledge doc skips stage auto-mark cleanly.
  const docRes = await ctx.mmEnsureMarkForItem(host, { kind: 'doc', key: 'doc-42', title: '要求.pdf' });
  assert.equal(docRes.mark, null);
  assert.equal(calls.length, 4);
});
