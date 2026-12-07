import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import fs from 'node:fs';

const source = fs.readFileSync(new URL('../src/pga/web/mobile.js', import.meta.url), 'utf8');
const uid = '00000000-0000-4000-a000-000000000000';

function client() {
  const nodes = new Map(), store = new Map(), location = new URL('https://one.example/mobile/?as=' + uid);
  const env = {
    document: {getElementById(id) {
      if (!nodes.has(id)) nodes.set(id, {value:'', replaceChildren() {}});
      return nodes.get(id);
    }},
    localStorage: {getItem:k=>store.get(k) ?? null, setItem:(k,v)=>store.set(k,v)},
    navigator: {onLine:false}, location, URL, URLSearchParams, AbortSignal,
    setTimeout:()=>1, clearTimeout() {}, setInterval() {}, addEventListener() {},
    fetch: async () => { throw Error('offline'); },
  };
  vm.createContext(env);
  vm.runInContext(source, env);
  const run = code => vm.runInContext(code, env);
  return {env, nodes, run};
}
const reply = (value, status=200) => ({ok:status===200,status,json:async()=>value});

test('a delayed save acknowledgment preserves newer input and advances its base revision', async () => {
  const {env,run,nodes} = client();
  await new Promise(setImmediate);
  run("save('pad', {text:'first',dirty:true,rev:3})");
  let finish;
  env.fetch = () => new Promise(resolve => {finish = resolve;});
  const flight = run('syncPad()');
  nodes.get('draft').value='second';
  nodes.get('draft').oninput();
  finish(reply({text:'first',rev:4}));
  await flight;
  assert.equal(run("read('pad').text"), 'second');
  assert.equal(run("read('pad').rev"), 4);
  assert.equal(run("read('pad').dirty"), true);
});
test('offline reconnect does not erase a draft or overwrite a newer server revision', async () => {
  const {env,run} = client();
  await new Promise(setImmediate);
  run("save('pad', {text:'offline edit',dirty:true,rev:2})");
  const calls=[];
  env.fetch = async (url, options) => {
    calls.push([url,options]);
    return options.method==='PUT' ? reply({},409) : reply({text:'server edit',rev:3});
  };
  await run('syncPad()');
  assert.equal(JSON.parse(calls[0][1].body).rev, 2);
  assert.equal(run("read('pad').text"), 'offline edit');
  assert.equal(run("read('pad').conflict.text"), 'server edit');
  await run('syncPad()');
  assert.equal(calls.length, 2);
});
