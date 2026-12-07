import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const src = fs.readFileSync(new URL('../src/pga/web/app-history-preview.js', import.meta.url), 'utf8');
for (const worker of ['chat:mt-pga-execute-original', '']) {
  test(`preview reply targets ${worker ? 'original worker, not aggregate feed' : 'ordinary conversation'}`, () => {
    const row = {pdAnswer:'previous answer', dataset:{pdgo:'chat:summary-pga-execute'}, querySelector: selector =>
      selector === '[data-pdworker]' ? {dataset:{pdworker:worker}} : null};
    const context = {attachmentThumbnails:'.attachment'};
    vm.createContext(context);
    vm.runInContext(src.slice(src.indexOf('  function contentAt('), src.indexOf('  function scheduleHover(')), context);
    const content = context.contentAt({closest: selector => selector === '#pmdoc [data-pdrow]' ? row : null});
    assert.equal(content.key, worker || row.dataset.pdgo);
  });
}

test('embedded answer stays floating at either edge and in narrow windows', () => {
  for (const [viewport, left, right, expectedLeft, expectedWidth] of [
    [1200, 20, 500, 508, 440],
    [1200, 900, 1350, 452, 440],
    [360, 0, 360, 6, 348],
  ]) {
    const window = {}, pane = {style:{}, offsetHeight:120, classList:{toggle:(_, beside) => assert.ok(beside)}};
    const frame = {offsetHeight:500, clientTop:0, ownerDocument:{defaultView:window},
      getBoundingClientRect:() => ({height:500, top:0}),
      closest:() => ({getBoundingClientRect:() => ({left, right})})};
    const document = {documentElement:{classList:{toggle:(_, docked) => assert.equal(docked, false)}}};
    const anchor = {ownerDocument:{defaultView:{frameElement:frame}}, getBoundingClientRect:() => ({top:100, height:20})};
    const context = {window, document, pane, innerWidth:viewport, innerHeight:720, anchor};
    vm.runInNewContext(src.slice(src.indexOf('  function place(anchor)'), src.indexOf('  function display(anchor')) + 'place(anchor);', context);
    assert.equal(pane.style.left, expectedLeft + 'px');
    assert.equal(pane.style.width, expectedWidth + 'px');
  }
});

function previewHarness() {
  const attrs = new Map(), classes = new Set(), notices = [], calls = [];
  let refreshed = 0;
  const label = {textContent:''}, strong = {textContent:''}, timing = {textContent:'', hidden:true};
  const body = {
    innerHTML:'', scrollTop:0, firstElementChild:null,
    classList:{toggle:(k, v) => v ? classes.add(k) : classes.delete(k)},
    replaceChildren(...children) { this.firstElementChild = children[0] || null; }
  };
  const input = {value:'', placeholder:'', ariaLabel:'', focus(){ document.activeElement = input; }};
  const submitButton = {textContent:'发送', disabled:false};
  const closeButton = {setAttribute(){}, onclick:null};
  const form = {
    hidden:true,
    querySelector: s => s === 'input' ? input : s === 'button' ? submitButton : null,
    contains: el => el === form || el === input || el === submitButton
  };
  const pane = {
    cloneNode() { return {}; }, hidden:true, style:{}, offsetHeight:120,
    toggleAttribute(k, v) { v ? attrs.set(k, '') : attrs.delete(k); },
    removeAttribute(k) { attrs.delete(k); },
    hasAttribute(k) { return attrs.has(k); },
    classList:{toggle:(k, v) => v ? classes.add(k) : classes.delete(k)},
    contains: el => el === pane || form.contains(el),
    querySelector(s) {
      return s === '.md' ? body
        : s === '.preview-reply' ? form
        : s === 'header span' ? label
        : s === 'strong' ? strong
        : s === '.answer-timing' ? timing
        : s === '.preview-pin' ? {setAttribute() {}}
        : s === '.preview-close' ? closeButton : null;
    }
  };
  const listeners = new Map();
  const document = {
    activeElement:null,
    documentElement:{classList:{toggle(){}, remove(){}}},
    getElementById: id => id === 'answerPreview' ? pane : null,
    createElement: tag => ({tag, id:''}),
    querySelector: () => null,
    addEventListener(type, fn) { (listeners.get(type) || listeners.set(type, []).get(type)).push(fn); },
  };
  const context = {
    S:{uid:'u'}, L:x=>x, md:x=>x, attachmentThumbnails:'.attachment',
    innerWidth:1200, innerHeight:720, document, console, CSS:{escape:String},
    setTimeout:(fn, ms)=>{if (ms !== 2000) fn(); return 1;}, clearTimeout(){},
    toast:m=>notices.push(m),
    liveInputHost:() => context, paintLiveCard(){},
    api: async (url, options) => { calls.push({url, options}); return context.apiHandler(url, options); },
    apiHandler: async () => ({ok:true}),
    addEventListener(){},
  };
  context.window = context; context.parent = context;
  vm.createContext(context);
  vm.runInContext(src, context);
  const childWin = {pdRefreshActivity:() => { refreshed++; }, pdWorkerChoice:() => ({effort:'high'})};
  const makeRow = ({pdrow='row-1', worker='chat:mt-task', run=null, text='等待运行输出…', time=''} = {}) => ({
    isConnected:true, dataset:{pdrow, pdgo:'chat:summary-all'}, pdAnswer:text, pdRun:run,
    ownerDocument:{defaultView:childWin, querySelector:() => null},
    closest: s => s === '#pmdoc' ? {} : null,
    contains: () => false,
    getBoundingClientRect:() => ({top:100, height:24}),
    querySelector: s => s === '[data-pdworker]' ? {dataset:{pdworker:worker}}
      : s === '.pd-answer-time' ? (time ? {title:time} : null)
      : s === '.pdbar-text' ? {textContent:'任务标题'} : null,
  });
  return {context, pane, body, form, input, submitButton, notices, calls, listeners, makeRow, get refreshed(){ return refreshed; }};
}

test('running preview reply steers directly via live steer without calling agents/ask', async () => {
  const h = previewHarness();
  const row = h.makeRow({run:{id:'run-1', running:true, taskId:'task-1'}});
  h.context.answerPreview.display(row, {anchor:row, key:'chat:mt-task', text:'等待运行输出…', run:row.pdRun, title:'任务标题'});
  assert.equal(h.pane.hasAttribute('data-running'), true);
  assert.match(h.input.placeholder, /补充指令/);
  h.context.apiHandler = async (url, options) => {
    if (url === '/v1/agents/live') return [
      {id:'other', running:true, can_steer:true, tags:{conversation:'u:chat:mt-task', manager_task_id:'other-task'}},
      {id:'live-1', running:true, can_steer:true, tags:{conversation:'u:chat:mt-task', manager_task_id:'task-1'}},
    ];
    assert.equal(url, '/v1/users/u/agents/live/live-1/steer');
    assert.equal(options.body.conversation, 'chat:mt-task');
    assert.equal(options.body.text, '顺便支持拖拽');
    assert.ok(options.body.message_id);
    return {status:'accepted'};
  };
  h.input.value = '顺便支持拖拽'; h.input.oninput();
  await h.form.onsubmit({preventDefault(){}});
  assert.equal(h.input.value, '');
  assert.equal(h.refreshed, 1);
  assert.deepEqual(h.calls.map(c => c.url), ['/v1/agents/live', '/v1/users/u/agents/live/live-1/steer']);
  assert.match(h.notices.at(-1), /已插入/);
});

test('uncertain preview steer checks the same receipt idempotently; editing clears it', async () => {
  const h = previewHarness();
  const row = h.makeRow({run:{id:'run-1', running:true, taskId:'task-1'}});
  h.context.answerPreview.display(row, {anchor:row, key:'chat:mt-task', text:'等待运行输出…', run:row.pdRun, title:'任务标题'});
  let steerPosts = 0;
  h.context.apiHandler = async (url) => {
    if (url === '/v1/agents/live') return [{id:'live-1', running:true, can_steer:true, tags:{conversation:'u:chat:mt-task', manager_task_id:'task-1'}}];
    steerPosts++;
    if (steerPosts === 1) throw new Error('network lost');
    return {status:'accepted'};
  };
  h.input.value = '加一个时间轴'; h.input.oninput();
  await h.form.onsubmit({preventDefault(){}});
  assert.equal(h.input.value, '加一个时间轴');
  assert.equal(h.pane.hasAttribute('data-steer-uncertain'), true);
  assert.equal(h.submitButton.textContent, '核实送达');
  await h.form.onsubmit({preventDefault(){}});
  assert.equal(steerPosts, 2);
  assert.equal(h.calls.filter(c => c.url === '/v1/agents/live').length, 1);
  assert.equal(h.calls[1].options.body.message_id, h.calls[2].options.body.message_id);
  assert.equal(h.input.value, '');
  assert.equal(h.pane.hasAttribute('data-steer-uncertain'), false);
  assert.equal(h.submitButton.textContent, '发送');

  // Editing the text after an uncertain steer clears the stale receipt and allocates a fresh message_id.
  steerPosts = 0;
  h.input.value = '第一次指令'; h.input.oninput();
  await h.form.onsubmit({preventDefault(){}});
  assert.equal(h.pane.hasAttribute('data-steer-uncertain'), true);
  h.input.value = '改过的指令'; h.input.oninput();
  assert.equal(h.pane.hasAttribute('data-steer-uncertain'), false);
  assert.equal(h.submitButton.textContent, '发送');
});

test('non-steerable running connection keeps draft and never sends a racing agents/ask', async () => {
  const h = previewHarness();
  const row = h.makeRow({run:{id:'run-1', running:true, taskId:'task-1'}});
  h.context.answerPreview.display(row, {anchor:row, key:'chat:mt-task', text:'等待运行输出…', run:row.pdRun, title:'任务标题'});
  h.context.apiHandler = async url => url === '/v1/agents/live'
    ? [{id:'live-agy', running:true, can_steer:false, tags:{conversation:'u:chat:mt-task', manager_task_id:'task-1'}}]
    : assert.fail('must not call ' + url);
  h.input.value = '保留这条草稿'; h.input.oninput();
  await h.form.onsubmit({preventDefault(){}});
  assert.equal(h.input.value, '保留这条草稿');
  assert.deepEqual(h.calls.map(c => c.url), ['/v1/agents/live']);
  assert.match(h.notices.at(-1), /暂不支持/);
  // Once the same row finishes and replaces its DOM node, the draft stays intact and sends via agents/ask.
  h.context.document.activeElement = h.input;
  const finishedRow = h.makeRow({run:null, text:'已完成', time:'回答于 14:00'});
  h.context.answerPreview.display(finishedRow, {anchor:finishedRow, key:'chat:mt-task', text:'已完成', run:null, time:'回答于 14:00', title:'任务标题'});
  assert.equal(h.pane.hasAttribute('data-running'), false);
  assert.equal(h.input.value, '保留这条草稿');
  assert.match(h.input.placeholder, /继续此会话/);
  h.context.apiHandler = async (url, options) => {
    assert.equal(url, '/v1/users/u/agents/ask');
    assert.equal(options.body.conversation, 'chat:mt-task');
    assert.equal(options.body.text, '保留这条草稿');
    return {ok:true};
  };
  await h.form.onsubmit({preventDefault(){}});
  assert.equal(h.input.value, '');
  assert.match(h.notices.at(-1), /已发送到原会话/);
});

test('preview reply bar stays visible for non-hidden forms without requiring hover', () => {
  const css = fs.readFileSync(new URL('../src/pga/web/app.css', import.meta.url), 'utf8');
  assert.match(css, /:is\(#answerPreview, \.pinned-preview\)\s+\.preview-reply:not\(\[hidden\]\)\s*\{[^}]*display:\s*flex[^}]*flex:\s*none/);
  assert.doesNotMatch(css, /#answerPreview:is\(:hover[^)]*\)\s+\.preview-reply/);
});

test('hovering an answer row opens and switches answerPreview immediately without clicking', () => {
  const h = previewHarness();
  const row1 = h.makeRow({pdrow:'row-1', worker:'chat:mt-1', text:'第一条回答'});
  const row2 = h.makeRow({pdrow:'row-2', worker:'chat:mt-2', text:'第二条回答'});
  const targetFor = row => ({closest: s => s === '#pmdoc [data-pdrow]' ? row : null});
  const hover = (target, x, y) => {
    for (const fn of h.listeners.get('pointerover') || []) fn({pointerType:'mouse', buttons:0, clientX:x, clientY:y, target});
  };
  assert.equal(h.pane.hidden, true);
  hover(targetFor(row1), 10, 20);
  assert.equal(h.pane.hidden, false);
  assert.equal(h.body.innerHTML, '第一条回答');
  hover(targetFor(row2), 10, 48);
  assert.equal(h.pane.hidden, false);
  assert.equal(h.body.innerHTML, '第二条回答');
});

test('pasted image alone is sent to the preview conversation and cleared after success', async () => {
  const h = previewHarness();
  const revoked = [];
  h.context.URL = {createObjectURL: () => 'blob:preview', revokeObjectURL: url => revoked.push(url)};
  h.context.FileReader = class {
    readAsDataURL() { this.result = 'data:image/png;base64,AA=='; this.onload(); }
  };
  const row = h.makeRow();
  h.context.answerPreview.display(row, {anchor:row, key:'chat:original', text:'回答', title:'问题'});
  const file = {type:'image/png', name:'shot.png', size:1};
  let prevented = false;
  h.input.onpaste({clipboardData:{items:[{kind:'file', type:file.type, getAsFile:() => file}]},
    preventDefault(){ prevented = true; }});
  assert.ok(prevented);
  assert.equal(h.input.required, false);
  await h.form.onsubmit({preventDefault(){}});
  const {body} = h.calls[0].options;
  assert.equal(body.conversation, 'chat:original');
  assert.equal(body.images[0].data, 'data:image/png;base64,AA==');
  assert.deepEqual(revoked, ['blob:preview']);
  assert.equal(h.input.required, true);
});

test('confirmed assignment releases the composer before the answer arrives', async () => {
  const h = previewHarness();
  const row = h.makeRow();
  h.context.answerPreview.display(row, {anchor:row, key:'chat:original', text:'回答'});
  let check, finish, receipt;
  h.context.setTimeout = callback => { check = callback; return 1; };
  h.context.apiHandler = async (url, opts) => {
    if (url === '/v1/agents/live') return [{tags:{preview_request_id:receipt, conversation:'u:chat:original'}}];
    receipt = opts.body.preview_request_id;
    return new Promise(resolve => { finish = resolve; });
  };
  h.input.value = '继续'; h.input.oninput();
  const sending = h.form.onsubmit({preventDefault(){}});
  await Promise.resolve();
  assert.equal(h.submitButton.disabled, true);
  assert.ok(receipt);
  await check();
  assert.equal(h.submitButton.disabled, false);
  assert.equal(h.input.value, '');
  h.input.value = '下一条'; h.input.oninput();
  finish({ok:true});
  await sending;
  assert.equal(h.input.value, '下一条');
});

test('typing in a preview coalesces progress paints while keeping the reply target current', () => {
  const h = previewHarness(), c = h.context;
  let now = 1000, paints = [], timer;
  c.Date = {now:() => now};
  c.setTimeout = cb => { assert.equal(timer, undefined); timer = cb; return 1; };
  c.clearTimeout = id => { if (id === 1) timer = undefined; };
  const tick = () => { const cb = timer; timer = undefined; cb(); };
  c.paintLiveCard = state => paints.push(state.run.text);
  const row = h.makeRow(), run = {id:'r', running:true, text:'开始'};
  const show = (run, text = '') => c.answerPreview.display(row, {key:'chat:worker', run, text}, true);
  show(run);
  h.input.value = '补'; h.input.oninput();
  assert.ok(c.pgaTypingUntil > now);
  show({...run, text:'进度一'});
  now += 150;
  h.input.value = '补充'; h.input.oninput();
  show({...run, text:'进度二'});
  now += 70; tick();
  assert.deepEqual(paints, ['开始']);
  now += 150; tick();
  assert.deepEqual(paints, ['开始','进度二']);
  h.input.oninput();
  show(null, '完成');
  assert.match(h.input.placeholder, /继续此会话/);
  now += 220; tick();
  assert.equal(h.body.innerHTML, '完成');
  assert.equal(h.input.value, '补充');
});
