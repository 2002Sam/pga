import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const stageSource = fs.readFileSync('src/pga/web/app-stage.js', 'utf8');
function mapHarness({ desktop, width, actionsWidth, rightToolLeft }) {
  const map = { style: {} }, actions = { style: {}, getBoundingClientRect: () => ({ width: actionsWidth }) };
  const stage = {
    getBoundingClientRect: () => ({ left: 0, width, right: width }),
    querySelector: (selector) => selector === '.stmapacts' ? actions : selector === '#stbar' ? { getBoundingClientRect: () => ({ left: rightToolLeft }) } : null,
  };
  const context = {
    ST: {}, ST_WW: 1000, ST_MAPGAP: 8, window: { innerWidth: width },
    document: { documentElement: { classList: { contains: (name) => name === 'deskapp' && desktop } } },
  };
  const start = stageSource.indexOf('function stMapLayout(');
  const end = stageSource.indexOf('const ST_MAPFOLD', start);
  vm.runInNewContext(stageSource.slice(start, end), context);
  context.stMapLayout(map, stage, [{ sw: 1000 }]);
  return { map, actions };
}

test('page action group reserves space after the gear on web and desktop layouts', () => {
  const web = mapHarness({ desktop: false, width: 500, actionsWidth: 100, rightToolLeft: 460 });
  const desk = mapHarness({ desktop: true, width: 650, actionsWidth: 120, rightToolLeft: 610 });
  assert.equal(web.actions.style.left, '50px');
  assert.equal(desk.actions.style.left, '164px');
  assert.ok(parseFloat(web.actions.style.left) >= 14 + 28 + 8);
  assert.ok(parseFloat(desk.actions.style.left) >= 128 + 28 + 8);
});

test('navigation moves to a second row when tools would leave too little room', () => {
  const narrow = mapHarness({ desktop: true, width: 650, actionsWidth: 80, rightToolLeft: 430 });
  assert.equal(narrow.map.style.top, '42px');
  assert.ok(parseFloat(narrow.map.style.width) > 0);
  assert.ok(parseFloat(narrow.map.style.left) + parseFloat(narrow.map.style.width) <= 610);
  const wide = mapHarness({ desktop: true, width: 1440, actionsWidth: 80, rightToolLeft: 1200 });
  assert.equal(wide.map.style.top, '6px');
  assert.ok(parseFloat(wide.map.style.left) >= 128 + 36 + 80 + 80);
  assert.ok(parseFloat(wide.map.style.left) + parseFloat(wide.map.style.width) <= 1160);
});

test('history and standalone chat have separate controls', () => {
  assert.match(stageSource, /id="stlbar"[^>]*aria-controls="clist"/);
  const app = fs.readFileSync('src/pga/web/app.html', 'utf8');
  assert.match(app, /id="workspaceSettings" aria-controls="vSettings"/);
  assert.match(app.slice(app.indexOf('id="vSettings"')), /data-standalone-chat aria-controls="vChats"/);
  assert.doesNotMatch(stageSource, /data-standalone-chat|data-st="models"/);
  assert.match(stageSource, /closest\("#stlbar"\)\) \{ conversationSidebar.toggle\(\)/);
});

test('the settings page keeps its section in the URL', () => {
  const core = fs.readFileSync('src/pga/web/app-core.js', 'utf8');
  const route = core.slice(core.indexOf('const qs ='), core.indexOf('document.querySelectorAll("[data-l]")'));
  const context = {URLSearchParams, Q:new URLSearchParams(), AS_UID:'demo', S:{view:'settings', settingsSection:'models'}, window:{}};
  const url = vm.runInNewContext(route + 'qs()', context);
  assert.equal(new URLSearchParams(url).get('view'), 'settings');
  assert.equal(new URLSearchParams(url).get('section'), 'models');
  assert.equal(new URLSearchParams(url).get('as'), 'demo');
});
