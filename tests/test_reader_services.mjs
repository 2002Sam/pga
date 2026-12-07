import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const reader = fs.readFileSync(new URL('../src/pga/web/app-reader.js', import.meta.url), 'utf8');
const reading = fs.readFileSync(new URL('../src/pga/web/app-reading.js', import.meta.url), 'utf8');

test('Google without a key replaces the old default and later choices persist', () => {
  const saved = new Map([['pga:reader-builtin-service:u', 'Local']]);
  const c = vm.createContext({L: x => x, document: {createElement: () => ({append(){}, setAttribute(){}})},
    localStorage: {getItem: k => saved.get(k), setItem: (k, v) => saved.set(k, v)}});
  vm.runInContext(reader.slice(0, reader.indexOf('function readerVisible')), c);
  const first = c.readerServiceSelect('u', () => {});
  assert.equal(first.value, 'GoogleWeb');
  first.value = 'Youdao'; first.onchange();
  assert.equal(c.readerServiceSelect('u', () => {}).value, 'Youdao');
  first.value = 'Local'; first.onchange();
  assert.equal(c.readerServiceSelect('u', () => {}).value, 'Local');
});

test('PDF service change aborts stale work and restores only the selected service cache', () => {
  let paints = 0, pumps = 0;
  const c = vm.createContext({readingPDFPaintCopy: () => paints++, readingPushTranslations(){},
    readingProgress(){}, readingTranslate: () => pumps++});
  vm.runInContext(reading.slice(reading.indexOf('function readingCacheKey('), reading.indexOf('function readingPushTranslations(')), c);
  const ctrl = new AbortController();
  const block = {text:'Original text', done:true, output:{textContent:'旧译文', dataset:{pending:'true'}}, row:{title:'等待'}};
  const sourceOnly = {sourceOnly:true, done:true};
  const r = {generation:0, translateController:ctrl, translationOn:true, translationPaused:true,
    service:{value:'GoogleWeb'}, target:'zh-CN', cache:new Map([['Local\nzh-CN\nOriginal text','旧译文']]),
    pdf:true, pdfCanvases:new Map([[1,{number:1}]]), blocks:[block,sourceOnly]};
  c.readingChangeService(r);
  assert(ctrl.signal.aborted); assert.equal(r.generation,1); assert.equal(r.translationPaused,false);
  assert.equal(block.done,false); assert.equal(block.output.textContent,'Original text');
  assert.equal(block.output.dataset.pending,undefined); assert.equal(sourceOnly.done,true);
  r.service.value='Local'; c.readingChangeService(r);
  assert.equal(block.done,true); assert.equal(block.output.textContent,'旧译文');
  assert.equal(paints,2); assert.equal(pumps,2);
});

test('a failed PDF provider request pauses remaining pages until retry', async () => {
  let requests=0;
  const c=vm.createContext({AbortController, setTimeout, clearTimeout, S:{uid:'u'},
    readerTranslationTimeout:()=>1000, readerRequestTranslation:async()=>{requests++;throw Error('限流');},
    readingTranslationError:(r,b)=>{b.failed=true;}, readingProgress(){}, readingPDFPaintCopy(){}});
  vm.runInContext(reading.slice(reading.indexOf('async function readingTranslate('),reading.indexOf('function readingInViewport(')),c);
  const block={id:'p0',text:'Original',page:1,output:{dataset:{}},row:{}};
  const r={pdf:true,translationOn:true,generation:0,service:{value:'GoogleWeb'},target:'zh-CN',page:1,
    rows:{getBoundingClientRect:()=>({height:100})},pdfTextPages:new Map([[1,{blocks:[block]}]]),blocks:[block]};
  await c.readingTranslate(r);
  assert.equal(r.translationPaused,true);assert.equal(block.failed,true);assert.equal(requests,1);
  await c.readingTranslate(r);assert.equal(requests,1);
});
