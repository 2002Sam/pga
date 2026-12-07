import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const source = fs.readFileSync(new URL('../src/pga/web/app-stage.js', import.meta.url), 'utf8');
const css = fs.readFileSync(new URL('../src/pga/web/app.css', import.meta.url), 'utf8');
const skinsCss = fs.readFileSync(new URL('../src/pga/web/skins.css', import.meta.url), 'utf8');
test('placing category captions never measures them, so folding cannot make the stage height oscillate', () => {
  const c = vm.createContext({ST: {mapPosition: 'top'}});
  vm.runInContext(source.slice(source.indexOf('function stCategoryPlace('), source.indexOf('// Use the same vertical projection')), c);
  const labels = [550, 28, 0].map((width, i) => ({
    style: {left: width + 'px', width: '40px'},
    label: {textContent: '分类名称' + i}, querySelector() {return this.label;},
    get offsetWidth() {throw Error('must not measure labels');}
  }));
  const row = {children: labels, style: {}, getBoundingClientRect: () => ({bottom: 50})};
  let bottom = '', writes = 0;
  const stage = {style: {getPropertyValue: () => bottom, setProperty: (_, v) => {bottom = v; writes++;}}, getBoundingClientRect: () => ({top: 0})};
  const inner = {querySelectorAll: () => labels, querySelector: () => row, closest: () => stage};
  c.stCategoryPlace(inner);
  c.stCategoryPlace(inner);
  assert.equal(row.style.height, '22px');
  assert.equal(writes, 1, 'the stage is resized once, not on every draw');
  assert.ok(labels.every(el => el.label.title === el.label.textContent));
  assert.ok(labels.every((el, i) => el.style.left === [550, 28, 0][i] + 'px'), 'placement made when drawn is kept');
});
function drawBar(nodes, mode, barWidth, pos = new Map(nodes.filter(w => !w.small).map((w, i) => [w.id, {x: i * 600, w: 580}]))) {
  let html = '';
  const inner = {style: {}, clientHeight: 22, querySelectorAll: () => [], querySelector: () => null, get innerHTML() {return html;}, set innerHTML(v) {html = v;}};
  const stage = {querySelector: () => null, appendChild() {}};
  const els = {'#starena': {scrollWidth: 4000, clientWidth: 1000}, '#vStage': stage, '#stmi': inner,
    '#stmap': {parentElement: stage, clientWidth: barWidth, clientHeight: 30, dataset: {}, style: {setProperty() {}}, classList: {toggle() {}}}};
  const recent = [{item: 'a1', title: 'A1', last: '2026-11-08T03:00:00Z'}, {item: 'b1', title: 'B1', last: '2026-11-08T02:00:00Z'}, {item: 'a2', title: 'A2', last: '2026-11-01T01:00:00Z'}];
  const c = vm.createContext({ST: {nodes, mapMode: mode, pos},
    S: {view: 'stage'}, window: {}, ST_MAPFOLD: 16, ST_GAP: 18, ST_WW: 660, $: id => els[id], L: a => a, esc: String, ago: () => 'ago', stWins: () => nodes, stCompletionTime: at => new Date(at).toISOString(), isQaFeed: () => false, unifiedFeedKey: key => key, taskFeedOf: () => null,
    stGroupOf: w => ({id: 'pj:' + w.g, name: w.g, c: 'red'}), stDraft: () => '', stMapBand: () => ({top: 0, height: 1}), stPanelTools() {}, stMapPositionApply() {}, stMapLayout() {},
    stFoldedAll: () => false, stMapView() {}, recentItems: () => recent});
  vm.runInContext(source.slice(source.indexOf('function stGroupHidden('), source.indexOf('function stGroupToggle(')), c);
  vm.runInContext(source.slice(source.indexOf('const ST_KEEP ='), source.indexOf('// Use the full page as the reference')), c);
  vm.runInContext(source.slice(source.indexOf('const isRawConvKey ='), source.indexOf('const stId =')), c);
  c.pjRecentByKey = key => recent.find(item => item.item === key);
  vm.runInContext(source.slice(source.indexOf('const stDur ='), source.indexOf('setInterval(() => { if (S.stageMotion')), c);
  vm.runInContext(source.slice(source.indexOf('function stStat()'), source.indexOf('function stTalkOrder(')), c);
  vm.runInContext(source.slice(source.indexOf('function stTalkOrder('), source.indexOf('const stLastAsk =')), c);
  vm.runInContext(source.slice(source.indexOf('function stMapRunningTasks('), source.indexOf('// Use the same vertical projection')), c);
  c.ST.mapMode = mode;
  c.stMap();
  return html;
}
test('running slots show the title and leave clocks to the right toolbar', () => {
  const node = {id: 'a1', key: 'a1', type: 'win', g: 'A', run: true, runAt: Date.now() - 10500};
  for (const mode of ['cat', 'time']) {
    const html = drawBar([node], mode, 180);
    assert.match(html, /class="mrunlabel[^"]*"[^>]*><span>A1<\/span><\/span>/);
    assert.doesNotMatch(html, /data-runat=/);
  }
  delete node.runAt;
  assert.match(drawBar([node], 'cat', 180), /class="mrunlabel[^"]*"[^>]*><span>A1<\/span><\/span>/);
});
test('in category mode, all open categories have captions on the bar', () => {
  const nodes = [{id: 'a1', key: 'a1', type: 'win', g: 'A'}, {id: 'a2', key: 'a2', type: 'win', g: 'A'},
    {id: 'b1', key: 'b1', type: 'win', g: 'B'}, {id: 'c1', key: 'c1', type: 'win', g: 'C', small: true}];
  const html = drawBar(nodes, 'cat', 240);
  const bands = [...html.matchAll(/<i class="mwsline" style="--wc:red;left:([\d.]+)px;width:([\d.]+)px" title="(\w)"/g)].map(m => [m[3], m[1], m[2]]);
  const captions = [...html.matchAll(/class="pj-actions stcategory( \w+)?" style="--wc:red;left:([\d.]+)px;width:([\d.]+)px">.*?<button class="stcatmin" data-stcatfold="pj:(\w)"/g)].map(m => [m[4], m[2], m[3], (m[1] || '').trim()]);
  assert.equal(bands.length, 2);
  assert.equal(bands[0][0], 'A');
  assert.deepEqual(captions.map(x => x.slice(0, 3)), bands, 'active category caption aligns with its colour band');
  assert.ok(html.includes('B1'));
  assert.deepEqual([...html.matchAll(/data-stchatclose="([^"]+)"/g)].map(m => m[1]), ['a1','a2','b1']);
  assert.ok(html.includes('data-stcatfold="pj:B"'));
  assert.ok(!html.includes('data-stcatfold="pj:C"'), 'folded categories have no caption action bar');
  assert.match(html, /data-sttidyall[^>]*>整理全部</);
  assert.match(html, /data-stmapmode="time"[^>]*>分类</);
});
test('visible chats across categories share one recency ranking', () => {
  const nodes = [{id:'a1', key:'a1', type:'win', g:'A'}, {id:'b1', key:'b1', type:'win', g:'B', completedAt:Date.UTC(2026, 11, 1)}];
  const html = drawBar(nodes, 'cat', 320);
  assert.deepEqual([...html.matchAll(/class="mseq(?: last)?">(\d+)<\/b>/g)].map(m => m[1]), ['2', '1']);
});
test('equal-length titles keep equal widths in stage order', () => {
  const nodes = [{id: 'a1', key: 'a1', type: 'win', g: 'A'}, {id: 'a2', key: 'a2', type: 'win', g: 'A'}, {id: 'b1', key: 'b1', type: 'win', g: 'B'}];
  const pos = new Map([['a1', {x: 0, w: 500}], ['a2', {x: 518, w: 1000}], ['b1', {x: 1536, w: 500}]]);
  const html = drawBar(nodes, 'cat', 360, pos);
  assert.deepEqual([...html.matchAll(/<i class="mpage mws[^"]*" style="--wc:red;left:([\d.]+)px[^"]*" title="(\w+) · /g)].map(m => m[2]), ['A1', 'A2', 'B1']);
  const slots = [...html.matchAll(/<i class="mpage[^"]*" style="--wc:red;left:([\d.]+)px;width:([\d.]+)px"/g)].map(m => [Number(m[1]), Number(m[2])]);
  assert.equal(slots.length, 3);
  assert.equal(slots[1][1], slots[0][1]);
  assert.doesNotMatch(html, /data-stcatopen="pj:B"/);
});
test('by time: newest first, each slot keeps its category colour, captions name the stretch of time', () => {
  // by time the stage itself stands newest first (stGroupGather), and the bar draws it as it stands
  const nodes = [{id: 'a1', key: 'a1', type: 'win', g: 'A'}, {id: 'b1', key: 'b1', type: 'win', g: 'B'}, {id: 'a2', key: 'a2', type: 'win', g: 'A'}];
  const html = drawBar(nodes, 'time', 300);
  const slots = [...html.matchAll(/<i class="mpage mws[^"]*" style="--wc:red;left:([\d.]+)px[^"]*" title="(\w+) · /g)].map(m => m[2]);
  assert.deepEqual(slots, ['A1', 'B1', 'A2']);
  assert.equal([...html.matchAll(/class="mwsline"/g)].length, 3, 'a colour line under every slot, not one band across interleaved categories');
  assert.equal([...html.matchAll(/class="stcategory stmapage/g)].length >= 1, true);
  assert.match(html, /data-sttidyall[^>]*>整理全部</);
  assert.ok(!html.includes('data-stcatfold'), 'category controls belong to the category view');
  assert.ok(!html.includes('mcatcollapsed'), 'time mode abandons category zones');
  assert.ok(!html.includes('class="mseq'), 'no per-category order badges: the order is the time');
  assert.match(html, /data-stmapmode="cat"[^>]*>时间</);
});
test('captions are placed absolutely in a row that does not scroll', () => {
  assert.match(css, /#vStage #stmi \.stcategoryrow \{[^}]*display:block;[^}]*overflow:visible/s);
  assert.match(css, /#vStage #stmi \.stcategoryrow > \.stcategory \{[^}]*position:absolute;[^}]*min-width:0/s);
  assert.doesNotMatch(source, /row\.scrollLeft \+=/);
});
test('time mode uses equal tab widths and preserves stage order', () => {
  // stage: B's page first, then A's two; A's second page is twice as wide
  const nodes = [{id: 'b1', key: 'b1', type: 'win', g: 'B'}, {id: 'a1', key: 'a1', type: 'win', g: 'A'}, {id: 'a2', key: 'a2', type: 'win', g: 'A'}];
  const html = drawBar(nodes, 'time', 404, new Map([['b1', {x: 0, w: 500}], ['a1', {x: 518, w: 500}], ['a2', {x: 1036, w: 1000}]]));
  assert.deepEqual([...html.matchAll(/<i class="mpage mws[^"]*" style="--wc:red;left:([\d.]+)px[^"]*" title="(\w+) · /g)].map(m => m[2]), ['B1', 'A1', 'A2'], 'stage order, not by latest exchange');
  const slots = [...html.matchAll(/<i class="mpage[^"]*" style="--wc:red;left:([\d.]+)px;width:([\d.]+)px"/g)].map(m => [Number(m[1]), Number(m[2])]);
  assert.equal(slots.length, 3);
  for (let i = 1; i < 3; i++) assert.ok(slots[i][0] > slots[i - 1][0] + slots[i - 1][1], 'slots in order, never overlapping');
  assert.deepEqual(slots.map(x => x[1]), [133.3, 133.3, 133.3], 'equal widths across the available row');
  assert.deepEqual(slots.map(x => x[0]), [0, 135.3, 270.7], 'a 2px hairline between slots');
});
test('a stack of branches is one column of the bar, in bands as on the stage', () => {
  let html = '';
  const inner = {style: {}, clientHeight: 22, querySelectorAll: () => [], querySelector: () => null, get innerHTML() {return html;}, set innerHTML(v) {html = v;}};
  const stage = {querySelector: () => null, appendChild() {}};
  const els = {'#starena': {scrollWidth: 4000, clientWidth: 1000, clientHeight: 400}, '#vStage': stage, '#stmi': inner,
    '#stmap': {parentElement: stage, clientWidth: 202, clientHeight: 30, dataset: {}, style: {setProperty() {}}, classList: {toggle() {}}}};
  const nodes = [{id: 'p', key: 'p', type: 'win', g: 'A', kids: ['k1', 'k2']}, {id: 'k1', key: 'k1', type: 'win', g: 'A', par: 'p'}, {id: 'k2', key: 'k2', type: 'win', g: 'A', par: 'p'}];
  const c = vm.createContext({ST: {nodes, pos: new Map([['p', {x: 0, w: 600}], ['k1', {x: 604, y: 8, w: 600, h: 190, kid: true}], ['k2', {x: 604, y: 208, w: 600, h: 190, kid: true}]])},
    S: {view: 'stage'}, window: {}, ST_GAP: 18, ST_WW: 660, $: id => els[id], L: a => a, esc: String, ago: () => 'ago', stWins: () => nodes, stTitle: k => k, isQaFeed: () => false, stStat: () => new Map(),
    stGroupOf: w => ({id: 'pj:' + w.g, name: w.g, c: 'red'}), stDraft: () => '', stPanelTools() {}, stMapPositionApply() {}, stMapLayout() {}, stFoldedAll: () => false, stMapView() {}, recentItems: () => []});
  vm.runInContext(source.slice(source.indexOf('function stGroupHidden('), source.indexOf('function stGroupToggle(')), c);
  vm.runInContext(source.slice(source.indexOf('const ST_KEEP ='), source.indexOf('// Use the full page as the reference')), c);
  vm.runInContext(source.slice(source.indexOf('function stTalkOrder('), source.indexOf('const stLastAsk =')), c);
  vm.runInContext(source.slice(source.indexOf('function stMapRunningTasks('), source.indexOf('function stMapHit(')), c);
  c.stMap();
  assert.equal(c.ST.mapCols.length, 2, 'the page, and its stack of branches');
  const k1 = c.ST.mapPos.get('k1'), k2 = c.ST.mapPos.get('k2');
  assert.equal(k1.x, k2.x); assert.equal(k1.kid, true);
  assert.equal([...html.matchAll(/class="mbranch" style="top:([\d.]+)%/g)].length, 2);
});
test('running slot yellow orbiting border sits on the topmost map layer without blinking', () => {
  assert.match(css, /@property --strun-angle\s*\{[^}]*syntax:\s*"<angle>"/);
  assert.match(css, /\.stmi i\.run\s*\{[^}]*overflow:\s*visible;[^}]*opacity:\s*1;/);
  assert.match(css, /\.stmi \.mpage\.mws:not\(\.on\):not\(\.run\)\s*\{[^}]*opacity:\s*\.85;/);
  assert.match(css, /\.stmi i\.run::after\s*\{[^}]*z-index:\s*10;[^}]*conic-gradient\(from var\(--strun-angle\)[^}]*animation:\s*strunorbit\b/s);
  assert.match(css, /@keyframes strunorbit\s*\{\s*from\s*\{\s*--strun-angle:\s*0deg;\s*\}\s*to\s*\{\s*--strun-angle:\s*360deg;\s*\}\s*\}/);
  assert.doesNotMatch(css, /@keyframes strunblink|@keyframes strunfill/);
  assert.match(skinsCss, /#vStage #stmi i\.run\s*\{[^}]*overflow:\s*visible;[^}]*opacity:\s*1;/);
  assert.match(skinsCss, /#vStage #stmi i\.run::after\s*\{[^}]*z-index:\s*10;[^}]*conic-gradient\(from var\(--strun-angle\)[^}]*animation:\s*strunorbit\b/s);
  assert.doesNotMatch(skinsCss, /strunblink|strunfill/);
});
test('对话总集 keeps its fixed title despite running tasks, drafts, or stale titles', () => {
  const feedKey = 'chat:summary-0123456789abcdef0123-all';
  const workerKey = 'chat:mt-0123456789abcdef0123-all-0123456789abcdef0123456789abcdef';
  let html = '';
  const inner = {style: {}, clientHeight: 22, querySelectorAll: () => [], querySelector: () => null, get innerHTML() {return html;}, set innerHTML(v) {html = v;}};
  const stage = {querySelector: () => null, appendChild() {}};
  const els = {'#starena': {scrollWidth: 4000, clientWidth: 1000}, '#vStage': stage, '#stmi': inner,
    '#stmap': {parentElement: stage, clientWidth: 260, clientHeight: 30, dataset: {}, style: {setProperty() {}}, classList: {toggle() {}}}};
  const nodes = [{id: 'feed1', key: feedKey, type: 'win', g: 'PGA', run: true, runAt: Date.now() - 5000, title: '旧标题'}];
  const recent = [{item: feedKey, title: '旧标题', last: '2026-11-08T03:00:00Z'}];
  const c = vm.createContext({
    ST: {nodes, mapMode: 'cat', pos: new Map([['feed1', {x: 0, w: 600}]]), runningTasks: [{key: workerKey, feed: feedKey, title: '正在跑的任务', at: Date.now() - 5000}]},
    S: {view: 'stage', chatTitles: {[feedKey]: '被改过的标题'}, chats: [{key: feedKey, title: '列表里的旧标题'}]},
    window: {}, ST_MAPFOLD: 16, ST_GAP: 18, ST_WW: 660, $: id => els[id], L: a => a, esc: String, ago: () => 'ago',
    stWins: () => nodes,
    isQaFeed: k => /^chat:summary-[0-9a-f]{20}-(?:all|qa|execute)$/.test(k || ''),
    unifiedFeedKey: k => k?.replace(/^(chat:summary-[0-9a-f]{20})-(qa|execute)$/, '$1-all'),
    taskFeedOf: k => { const m = /^chat:mt-([0-9a-f]{20})-(?:all|qa|execute)-[0-9a-f]{32}$/.exec(k || ''); return m ? `chat:summary-${m[1]}-all` : null; },
    stGroupOf: w => ({id: 'pj:' + w.g, name: w.g, c: 'red'}),
    stDraft: () => '草稿内容',
    stMapBand: () => ({top: 0, height: 1}), stPanelTools() {}, stMapPositionApply() {}, stMapLayout() {},
    stFoldedAll: () => false, stMapView() {}, recentItems: () => recent
  });
  vm.runInContext(source.slice(source.indexOf('function stGroupHidden('), source.indexOf('function stGroupToggle(')), c);
  vm.runInContext(source.slice(source.indexOf('const ST_KEEP ='), source.indexOf('// Use the full page as the reference')), c);
  vm.runInContext(source.slice(source.indexOf('const isRawConvKey ='), source.indexOf('const stId =')), c);
  c.pjRecentByKey = key => recent.find(item => item.item === key);
  vm.runInContext(source.slice(source.indexOf('const stDur ='), source.indexOf('setInterval(() => { if (S.stageMotion')), c);
  vm.runInContext(source.slice(source.indexOf('function stStat()'), source.indexOf('function stTalkOrder(')), c);
  vm.runInContext(source.slice(source.indexOf('function stTalkOrder('), source.indexOf('const stLastAsk =')), c);
  vm.runInContext(source.slice(source.indexOf('function stMapRunningTasks('), source.indexOf('// Use the same vertical projection')), c);
  assert.equal(c.window.stTitle(feedKey), '对话总集');
  assert.equal(c.window.stNodeTitle(nodes[0]), '对话总集');
  c.stMap();
  assert.match(html, /class="mrunlabel[^"]*"[^>]*><span>对话总集<\/span><\/span>/);
  assert.doesNotMatch(html, /正在跑的任务|旧标题|被改过的标题/);
  delete nodes[0].run;
  c.stMap();
  assert.match(html, /class="mdraft mlabel"[^>]*>对话总集<\/span>/);
  assert.doesNotMatch(html, /草稿内容|旧标题/);
});
