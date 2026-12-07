import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const root = new URL('../src/pga/web/', import.meta.url);
const stageSrc = fs.readFileSync(new URL('app-stage.js', root), 'utf8');
const pmSrc = fs.readFileSync(new URL('app-stage-pm.js', root), 'utf8');
const dockSrc = fs.readFileSync(new URL('app-stage-dock.js', root), 'utf8');
const css = fs.readFileSync(new URL('app.css', root), 'utf8');
const skinsCss = fs.readFileSync(new URL('skins.css', root), 'utf8');

function mockEl(tag = 'div') {
  const classes = new Set();
  const listeners = {};
  const el = {
    tagName: tag.toUpperCase(),
    style: {
      props: {},
      setProperty(k, v) { this.props[k] = v; },
      getPropertyValue(k) { return this.props[k] || ''; },
    },
    dataset: {},
    attrs: {},
    children: [],
    listeners,
    hidden: false,
    inert: false,
    isConnected: true,
    offsetWidth: 600,
    clientWidth: 1200,
    clientHeight: 700,
    scrollLeft: 0,
    scrollWidth: 4000,
    textContent: '',
    innerHTML: '',
    className: '',
    classList: {
      add(...xs) { xs.forEach(x => classes.add(x)); },
      remove(...xs) { xs.forEach(x => classes.delete(x)); },
      toggle(x, on) { if (on === undefined) { if (classes.has(x)) classes.delete(x); else classes.add(x); } else if (on) classes.add(x); else classes.delete(x); },
      contains(x) { return classes.has(x); },
    },
    append(...xs) { this.children.push(...xs); },
    setAttribute(k, v) { this.attrs[k] = v; },
    hasAttribute(k) { return k in this.attrs; },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    dispatch(type, evt = {}) { for (const fn of listeners[type] || []) fn(evt); },
    querySelector(sel) { return this.children.find(ch => sel === 'em' ? ch.tagName === 'EM' : '.' + ch.className === sel) || null; },
    querySelectorAll() { return []; },
    getBoundingClientRect() { return { left: 0, top: 0, width: 600, height: 500 }; },
    remove() { this.removed = true; this.isConnected = false; },
    focus() { this.focused = true; },
  };
  return el;
}

test('top bar in category mode shows expanded windows from multiple categories', () => {
  let html = '';
  const inner = { style: {}, clientHeight: 22, querySelectorAll: () => [], querySelector: () => null, get innerHTML() { return html; }, set innerHTML(v) { html = v; } };
  const viewport = { style: {}, hidden: false };
  const stage = { querySelector: () => null, appendChild() {} };
  const arena = { scrollLeft: 1000, clientWidth: 600, scrollWidth: 3000 };
  const mapEl = { parentElement: stage, clientWidth: 400, clientHeight: 30, dataset: {}, style: { setProperty() {} }, classList: { toggle() {} }, querySelectorAll: () => [] };
  const els = { '#starena': arena, '#vStage': stage, '#stmi': inner, '#stmv': viewport, '#stmap': mapEl };
  const nodes = [
    { id: 'a1', key: 'a1', type: 'win', g: 'PGA', ord: 0 },
    { id: 'a2', key: 'a2', type: 'win', g: 'PGA', ord: 1 },
    { id: 'b1', key: 'b1', type: 'win', g: '论文', ord: 2 },
    { id: 'b2', key: 'b2', type: 'win', g: '论文', ord: 3 },
    { id: 'c1', key: 'c1', type: 'win', g: '简历', ord: 4, small: true },
  ];
  const pos = new Map([
    ['a1', { x: 0, w: 500 }], ['a2', { x: 520, w: 500 }],
    ['b1', { x: 1040, w: 500 }], ['b2', { x: 1560, w: 500 }],
  ]);
  const recent = nodes.map((n, i) => ({ item: n.key, title: `${n.g}对话${i + 1}`, last: '2026-11-28T10:00:00Z' }));
  const c = vm.createContext({
    ST: { nodes, mapMode: 'cat', activeCat: 'pj:论文', focus: 'b1', pos, foldPositions: new Map([['c1', { x: 2080, w: 22 }]]) },
    S: { view: 'stage' }, window: {}, ST_CATW: 22, ST_MAPFOLD: 16, ST_GAP: 18, ST_WW: 660,
    $: id => els[id], L: a => a, esc: String, ago: () => '刚刚',
    stWins: () => nodes, stGroupOf: w => ({ id: 'pj:' + w.g, name: w.g, c: '#4a7' }),
    stDraft: () => '', stMapBand: () => ({ top: 0, height: 1 }), stPanelTools() {},
    stMapPositionApply() {}, stMapLayout() {}, stFoldedAll: () => false,
    recentItems: () => recent, pjRecentByKey: key => recent.find(r => r.item === key),
    unifiedFeedKey: k => k, isQaFeed: () => false, taskFeedOf: () => null,
  });
  vm.runInContext(stageSrc.slice(stageSrc.indexOf('const isRawConvKey ='), stageSrc.indexOf('const stId =')), c);
  vm.runInContext(stageSrc.slice(stageSrc.indexOf('const stDur ='), stageSrc.indexOf('setInterval(() => { if (S.stageMotion')), c);
  vm.runInContext(stageSrc.slice(stageSrc.indexOf('function stStat()'), stageSrc.indexOf('const stLastAsk =')), c);
  vm.runInContext(stageSrc.slice(stageSrc.indexOf('function stGroupHidden('), stageSrc.indexOf('function stGroupToggle(')), c);
  vm.runInContext(stageSrc.slice(stageSrc.indexOf('const ST_KEEP ='), stageSrc.indexOf('// Use the full page as the reference')), c);
  vm.runInContext(stageSrc.slice(stageSrc.indexOf('function stMapRunningTasks('), stageSrc.indexOf('function stMapHit(')), c);
  vm.runInContext(stageSrc.slice(stageSrc.indexOf('function stMapView()'), stageSrc.indexOf('function stStep(')), c);

  recent[0].title += '很长的对话标题'.repeat(20);
  c.ST.mapMode = 'cat';
  c.stMap();
  assert.match(html, /论文对话3/);
  assert.match(html, /论文对话4/);
  assert.match(html, /PGA对话1/);
  assert.match(html, /PGA对话2/);
  assert.equal(c.ST.mapPos.size, 4);
  assert.equal(new Set([...c.ST.mapPos.values()].map(slot => slot.w)).size, 1, 'long and short titles receive equal slots');

  // Switching to time mode completely drops category zones
  c.ST.mapMode = 'time';
  c.stMap();
  assert.doesNotMatch(html, /mcatcollapsed/, 'time mode drops collapsed category chips');
  assert.match(html, /PGA对话1/);
  assert.match(html, /论文对话3/);
});

test('clicking another category under the manager opens its manager and preserves the other categories', async () => {
  const ma = { id: 'ma', type: 'win', key: 'chat:pm-A', managerProject: 'A', group: 'A', ord: 0 };
  const a1 = { id: 'a1', type: 'win', key: 'chat:a1', group: 'A', ord: 1, lastUsedAt: 500 };
  const a2 = { id: 'a2', type: 'win', key: 'chat:a2', group: 'A', ord: 2, lastUsedAt: 400 };
  const b1 = { id: 'b1', type: 'win', key: 'chat:b1', group: 'B', ord: 3, small: true, lastUsedAt: 300 };
  const b2 = { id: 'b2', type: 'win', key: 'chat:b2', group: 'B', ord: 4, small: true, lastUsedAt: 600 };
  const b3 = { id: 'b3', type: 'win', key: 'chat:b3', group: 'B', ord: 5, small: true, lastUsedAt: 100 };
  const c1 = { id: 'c1', type: 'win', key: 'chat:c1', group: 'C', ord: 6, lastUsedAt: 200 };
  const nodes = [ma, a1, a2, b1, b2, b3, c1];
  const arena = { scrollLeft: 0, clientWidth: 1200, scrollWidth: 4000, scrollTo({ left }) { this.scrollLeft = left; } };
  const openedManagers = [];
  const ctx = vm.createContext({
    ST: { nodes, mapMode: 'cat', activeCat: 'pj:A', focus: 'ma', pos: new Map(nodes.map((n, i) => [n.id, { x: i * 500, w: 480 }])) },
    S: { view: 'stage' },
    $: id => id === '#starena' ? arena : null,
    L: a => a,
    performance: { now: () => 1000 },
    localStorage: { getItem: () => null, setItem() {} },
    recentItems: () => [],
    stWins: () => nodes.filter(n => n.type === 'win' && !n.managerParked),
    stGroupOf: w => w.group ? { id: 'pj:' + w.group, name: w.group, c: '#58a' } : null,
    stTidyRules: () => ({ keep: 2, days: 3 }),
    stMapTime: w => w.lastUsedAt || 0,
    stChatHasMark: () => false,
    stBusy: () => false,
    stKidKeep() {},
    stMapHideTip() {},
    stRender() {
      ctx.ST.pos = new Map(nodes.filter(n => !n.small).map((n, i) => [n.id, { x: i * 500, w: 480 }]));
    },
    stSave() {},
    stMap() {},
    stShow() {},
    stFocus(id) { ctx.ST.focus = id; },
    stKeepAnchor({id, dx}) { arena.scrollTo({left:ctx.ST.pos.get(id).x - dx}); },
    stPinViewport: () => [0, 1200],
    pmPanelStageOpen: async sourceId => {
      openedManagers.push(sourceId);
      const src = nodes.find(n => n.id === sourceId);
      const mgr = { id: 'pm-' + src.group, type: 'win', key: 'chat:pm-' + src.group, managerProject: src.group, group: src.group };
      ctx.ST.pos.set(mgr.id, { x: 1800, w: 440 });
      ctx.ST.focus = mgr.id;
      return mgr;
    },
    window: { pmBeginManagerOpen: () => () => true, pmResolveManager: async name => ({ manager: 'chat:pm-' + name }) },
  });
  vm.runInContext(stageSrc.slice(stageSrc.indexOf('function stMapOpenCategory('), stageSrc.indexOf('// Use the full page as the reference')), ctx);
  vm.runInContext(pmSrc, ctx);
  ctx.ST.pmProjectTargets = new Map([['A', { node: a1, time: 500 }], ['B', null], ['C', { node: c1, time: 200 }]]);

  ctx.ST.pos.get('ma').x = 340;
  arena.scrollLeft = 100;
  await ctx.stPmSwitchProject('C', 'ma');
  assert.equal(ctx.ST.pos.get(ctx.ST.focus).x - arena.scrollLeft, 240);
  assert.deepEqual(openedManagers, ['c1']);
  assert.ok([a1, a2, c1].every(n => !n.small));
  assert.ok([b1, b2, b3].every(n => n.small));
});

test('switching to time mode keeps folded chats, and manual dragging in time mode sticks across stGroupGather', () => {
  const a1 = { id: 'a1', key: 'a1', type: 'win', group: 'A', ord: 0, lastUsedAt: 100 };
  const b1 = { id: 'b1', key: 'b1', type: 'win', group: 'B', ord: 1, lastUsedAt: 300 };
  const c1 = { id: 'c1', key: 'c1', type: 'win', group: 'C', ord: 2, lastUsedAt: 200, small: true };
  const nodes = [a1, b1, c1];
  const ctx = vm.createContext({
    ST: { nodes, mapMode: 'cat', activeCat: 'pj:A', focus: 'a1', zoneFolded: new Set(['c1']) },
    stWins: () => nodes.slice().sort((a, b) => a.ord - b.ord),
    stGroupOf: w => ({ id: 'pj:' + w.group, name: w.group }),
    recentItems: () => [{ item: 'a1', last: '2026-11-08T01:00:00Z' }, { item: 'b1', last: '2026-11-08T03:00:00Z' }, { item: 'c1', last: '2026-11-08T02:00:00Z' }],
    stAnchor: () => null, stKeepAnchor() {}, stMapHideTip() {}, stRender() { ctx.stGroupGather(); }, stSave() {}, stKidKeep() {},
  });
  vm.runInContext(stageSrc.slice(stageSrc.indexOf('function stGroupGather()'), stageSrc.indexOf('function stWsLook(')), ctx);
  vm.runInContext(stageSrc.slice(stageSrc.indexOf('const ST_KEEP ='), stageSrc.indexOf('// Use the full page as the reference')), ctx);
  ctx.ST.mapMode = 'cat';

  ctx.stMapModeSet('time');
  assert.equal(ctx.ST.mapMode, 'time');
  assert.equal(!!c1.small, true, 'folded windows retain their state');
  assert.deepEqual(ctx.stWins().map(n => n.id), ['b1', 'c1', 'a1'], 'entering time mode starts in chronological order');

  // Simulate manual reorder in time mode
  a1.ord = 0; b1.ord = 1; c1.ord = 2;
  ctx.ST.timeManualOrder = true;
  assert.equal(ctx.stGroupGather(), false, 'manual drag order in time mode is preserved across renders');
  assert.deepEqual(ctx.stWins().map(n => n.id), ['a1', 'b1', 'c1']);
});

test('overview shows yellow-bordered selected chat, mark digits, per-window close buttons, and click-expandable collapsed other categories in category mode', () => {
  const stage = mockEl('main');
  const arena = mockEl('div');
  arena.clientWidth = 1200;
  const winEls = [];
  const nodes = [
    { id: 'a1', key: 'chat:a1', type: 'win', group: 'A', ord: 0 },
    { id: 'a2', key: 'chat:a2', type: 'win', group: 'A', ord: 1 },
    { id: 'b1', key: 'chat:b1', type: 'win', group: 'B', ord: 2 },
    { id: 'b2', key: 'chat:b2', type: 'win', group: 'B', ord: 3 },
  ];
  for (const n of nodes) {
    const el = mockEl('div');
    el.dataset.nid = n.id;
    el.getAttribute = () => 'left:0px';
    n.el = el;
    winEls.push(el);
  }
  const events = {};
  const ctx = vm.createContext({
    ST: {
      nodes, mapMode: 'cat', activeCat: 'pj:A', focus: 'a1', raf: 0,
      positionMarks: { '1': { digit: '1', id: 'a2', key: 'chat:a2' }, '2': { digit: '2', id: 'b1', key: 'chat:b1' } },
    },
    window: { addEventListener() {} },
    document: {
      createElement: tag => mockEl(tag),
      querySelectorAll: () => winEls,
      addEventListener(type, fn) { events[type] = fn; },
    },
    $: id => id === '#vStage' ? stage : arena,
    L: a => a,
    stWins: () => nodes,
    stGroupOf: n => ({ id: 'pj:' + n.group, name: n.group, c: n.group === 'A' ? '#4a9' : '#c65' }),
    stTitle: k => k,
    stMarkNode: mark => nodes.find(n => n.id === mark.id),
    stMarks: () => ({}),
    stClose(n) { nodes.splice(nodes.indexOf(n), 1); },
    stSave() {}, stRender() {}, stMapNavigate(id) { ctx.ST.focus = id; },
    matchMedia: () => ({ matches: true }),
    cancelAnimationFrame() {},
  });
  vm.runInContext(dockSrc, ctx);

  const d = { n: nodes[0], el: nodes[0].el, sx: 100, sy: 100, moved: false };
  ctx.ST.drag = d;
  ctx.stDockStart(d);
  ctx.stDockRelease(d);

  // 1. No live scaled thumbnail: selected window is muted along with all other windows
  assert.ok(winEls.every(el => el.classList.contains('st-dock-muted')));
  assert.equal(nodes[0].el.style.transform, undefined);

  // 2. Selected conversation has yellow-border class, marked conversations show mark digits
  const barA1 = d.dock.bars.find(b => b.n.id === 'a1').bar;
  const barA2 = d.dock.bars.find(b => b.n.id === 'a2').bar;
  const barB1 = d.dock.bars.find(b => b.n.id === 'b1').bar;
  assert.ok(barA1.classList.contains('st-dock-selected'));
  assert.equal(barA2.dataset.dockMark, '1');
  assert.ok(barA2.children.some(ch => ch.className === 'st-dock-mark' && ch.textContent === '1'));
  assert.equal(barB1.dataset.dockMark, '2');

  for (const {n, bar} of d.dock.bars) assert.equal(bar.children.at(-1).dataset.dockClose, n.id);

  // 4. Only current category A is expanded; category B is collapsed into one unified block
  assert.equal(barA1.hidden, false);
  assert.equal(barA2.hidden, false);
  assert.equal(barB1.hidden, true);
  assert.equal(d.dock.catBlocks.get('pj:A').attrs['aria-expanded'], 'true');
  assert.equal(d.dock.catBlocks.get('pj:B').hidden, false);

  const blockB = d.dock.catBlocks.get('pj:B');
  blockB.dispatch('pointerenter');
  assert.equal(d.dock.expandedGroup, 'pj:A');
  const catEvent = { target: { closest: sel => sel === '.st-dock-layer' ? d.dock.layer : sel === '[data-dock-cat]' ? blockB : null },
    button: 0, pointerId: 1, clientX: 1100, clientY: 100, preventDefault() {}, stopImmediatePropagation() {} };
  events.pointerdown(catEvent);
  events.pointermove({...catEvent, clientX: 30});
  events.pointerup(catEvent);
  events.click(catEvent);
  assert.deepEqual(Array.from(d.dock.all, n => n.id), ['b1', 'b2', 'a1', 'a2']);
  assert.equal(nodes[2].ord, 0);
  assert.equal(d.dock.expandedGroup, 'pj:A', 'dropping a group does not open it');
  events.pointerdown(catEvent);
  events.pointerup(catEvent);
  events.click(catEvent);
  assert.equal(d.dock.expandedGroup, 'pj:B');
  assert.equal(d.dock.catBlocks.get('pj:B').attrs['aria-expanded'], 'true');
  assert.equal(d.dock.catBlocks.get('pj:A').hidden, false);
  assert.ok(d.dock.catBlocks.get('pj:A').classList.contains('has-selected'));
  assert.equal(barB1.hidden, false);
  assert.equal(barA1.hidden, true);

  // 6. Picking b1 from expanded category B closes overview and switches category to B focused on b1
  ctx.stDockPick('b1');
  assert.equal(ctx.ST.overview, null);
  assert.equal(ctx.ST.focus, 'b1');

  // 7. Re-open overview and close a window and keep browsing
  const d2 = { n: nodes[0], el: nodes[0].el, sx: 100, sy: 100, moved: false };
  ctx.ST.drag = d2;
  ctx.stDockStart(d2);
  ctx.stDockRelease(d2);
  assert.equal(ctx.ST.overview, d2);
  events.click({ target: { closest: sel => ['.st-dock-layer', '.st-dock-scope'].includes(sel) ? d2.dock.layer : null },
    preventDefault() {}, stopImmediatePropagation() {} });
  assert.equal(d2.dock.showAll, true);
  const first = d2.dock.all[0], last = d2.dock.all.at(-1);
  ctx.stDockReorderStart(d2, first, { clientX: 0, clientY: 0, pointerId: 2 });
  ctx.stDockReorderMove(d2, { clientX: d2.dock.width, clientY: 0, pointerId: 2 });
  ctx.stDockReorderEnd(d2);
  assert.equal(d2.dock.all.at(-1), first);
  assert.ok(first.ord > last.ord);
  events.click({
    target: { closest: sel => sel === '.st-dock-layer' ? d2.dock.layer : sel === '[data-dock-close]' ? d2.dock.bars[1].bar.children.at(-1) : null },
    preventDefault() {}, stopImmediatePropagation() {},
  });
  assert.equal(ctx.ST.overview, d2);
  assert.deepEqual(nodes.map(n => n.id), ['a1', 'b1', 'b2']);
});

test('CSS defines yellow border for selected overview bar and per-window close buttons across skins', () => {
  assert.match(css, /\.st-dock-line\.st-dock-selected\s*\{[^}]*#f5c518/s);
  assert.match(skinsCss, /#vStage \.st-dock-line > button\.st-dock-close/);
});

test('minimize shortcut targets the owning frame or focused overview bar', () => {
  const nodes = ['a', 'b'].map(id => ({id, type:'win'}));
  const ctx = vm.createContext({ST:{nodes, focus:'a'}, S:{view:'stage'}, stMini(n) { n.small = true; }});
  vm.runInContext(stageSrc.slice(stageSrc.indexOf('function stMinimizeKey('), stageSrc.indexOf('// Right-button drag pans')), ctx);
  const key = {code:'KeyM', altKey:true, shiftKey:true, preventDefault(){}, stopImmediatePropagation(){}, target:{closest:()=>null}};
  ctx.stMinimizeKey({...key, shiftKey:false});
  assert.ok(nodes.every(n => !n.small));
  ctx.stMinimizeKey(key, {closest:()=>({dataset:{nid:'b'}})});
  assert.equal(nodes[1].small, true);
  assert.ok(!nodes[0].small);
  const bar = mockEl();
  ctx.ST.overview = {dock:{selectedId:'a', bars:[{n:nodes[0], bar}]}};
  ctx.stMinimizeKey(key);
  assert.equal(nodes[0].small, true);
  assert.ok(bar.classList.contains('is-folded'));
});
