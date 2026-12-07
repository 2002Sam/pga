import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const source = fs.readFileSync(new URL('../src/pga/web/app-stage.js', import.meta.url), 'utf8');
function setup(nodes) {
  const ST = {nodes, shift:0};
  const c = vm.createContext({ST, stArena:()=>({w:1800,h:900}), stWins:()=>ST.nodes.filter(n=>n.type==='win'),
    stKids:()=>[], stDock:()=>false, stGroupHidden:()=>false,
    stGroupOf:w=>({id:'pj:'+w.group,name:w.group}), stRootOf:n=>n, stKnowledgeUnits(){},
    stFoldPick:()=>({folded:new Set()}), ST_CW:190, ST_MINW:300, ST_WW:660,
    ST_LINE:6, ST_CATW:22, ST_GAP:18, ST_PADX:12, ST_FORKGAP:18, ST_FIT:560, ST_TAB:150});
  vm.runInContext(source.slice(source.indexOf('function stLayout()'),source.indexOf('/* ------------------------------------------------ drawing */')),c);
  return c;
}
const win = (id,group,small=true)=>({id,group,type:'win',small});
test('five tidied marked chats fit side by side at narrow and wide viewport sizes',()=>{
  const nodes=Array.from({length:5},(_,i)=>({...win(String(i),'A',false),ord:i}));
  const c=setup(nodes);
  Object.assign(c,{stChatHasMark:()=>true,stMapTime:()=>0});
  const start=source.indexOf('function stFifthWidth(');
  vm.runInContext(source.slice(start,source.indexOf("document.addEventListener('click'",start)),c);
  for (const width of [1200,2560]) {
    c.stArena=()=>({w:width,h:900});
    c.stApplyCategoryTidy('A',nodes,new Map(),2,0);
    const pages=c.stLayout().units.filter(u=>u.kind==='win' && u.open && !u.hide);
    assert.equal(pages.length,5);
    assert.ok(pages.every(u=>u.w===Math.floor((width-24)/5)));
    assert.ok(pages[4].x+pages[4].w-pages[0].x<=width-24);
  }
});
test('adjacent fully collapsed categories each become their own marker',()=>{
  const c=setup([win('a','A'),win('ma','A'),win('b','B'),win('mb','B')]);
  c.ST.nodes[1].managerProject='A'; c.ST.nodes[3].managerProject='B';
  const cats=c.stLayout().units.filter(u=>u.kind==='cat'&&!u.hide);
  assert.deepEqual(Array.from(cats,u=>u.g.id),['pj:A','pj:B']);
  assert.ok(cats.every(u=>u.wins.length===2));
});
test('category peek survives rendering but resets after opening and refolding a page',()=>{
  const c=setup([win('a','A'),win('ma','A')]);
  c.ST.catOpen=new Set(['pj:A']);
  assert.equal(c.stLayout().units.some(u=>u.kind==='cat'),false);
  c.ST.nodes[0].small=false; c.stLayout();
  assert.equal(c.ST.catOpen.has('pj:A'),false);
  c.ST.nodes[0].small=true;
  assert.equal(c.stLayout().units.filter(u=>u.kind==='cat').length,1);
});
test('open page keeps only its own category expanded',()=>{
  const c=setup([win('a','A',false),win('ma','A'),win('b','B')]);
  const cats=c.stLayout().units.filter(u=>u.kind==='cat');
  assert.deepEqual(Array.from(cats,u=>u.g.id),['pj:B']);
});
test('visiting categories does not automatically create manager windows',async()=>{
  const nodes=Array.from({length:12},(_,i)=>({...win('a'+i,'A',false),key:'chat:'+i}));
  const c=setup(nodes);
  Object.assign(c,{AS_UID:null,$:()=>({dataset:{ready:'1'}}),localStorage:{getItem:()=>null},
    pmRequest:async()=>assert.fail('must open managers only on request'),stId:()=> 'manager',L:s=>s,stRender(){},stSave(){}});
  vm.runInContext(source.slice(source.indexOf('function stLimitPages('),source.indexOf('function stRender()')),c);
  c.stEnsureManagers(); await new Promise(resolve=>setImmediate(resolve));
  assert.equal(c.ST.nodes.length,12);
  assert.equal(c.stLimitPages(),false);
  c.stEnsureManagers(); await new Promise(resolve=>setImmediate(resolve));
  assert.equal(c.ST.nodes.length,12);
});

function restoreContext(nodes) {
  const c = setup(nodes);
  Object.assign(c, {document:{querySelector:()=>null}, stKidKeep(){}, stSave(){}, stMap(){},
    stRender(){ c.stLimitPages(); c.stLayout(); }});
  vm.runInContext(source.slice(source.indexOf('function stLimitPages('),source.indexOf('function stRender()')),c);
  vm.runInContext(source.slice(source.indexOf('function stFoldSet('),source.indexOf('function stMini(n, on)')),c);
  vm.runInContext(source.slice(source.indexOf('function stMapOpenCategory('),source.indexOf('// Use the full page as the reference')),c);
  return c;
}
for (const byCategory of [false,true]) test(`clicking a project marker after ${byCategory?'category':'global'} fold restores only its open pages`,async()=>{
  const pages=[win('a','A',false),win('b','A',false),win('old','A'),win('other','B',false)];
  const c=restoreContext(pages);
  if(byCategory)c.stFoldCat('pj:A'); else c.stFoldAll();
  await c.stMapOpenCategory('pj:A');
  assert.equal(!!pages[0].small,false);
  assert.equal(!!pages[1].small,false);
  assert.equal(pages[2].small,true,'previously folded page stays folded');
  assert.equal(pages[3].small,!byCategory,'other categories keep their prior state');
});
test('workspace markers without a project manager still restore folded windows',()=>{
  const a=win('a','A',false), old=win('old','A');
  const c=restoreContext([a,old]);
  c.stGroupOf=w=>({id:'ws:'+w.group,name:w.group});
  c.stFoldCat('ws:A'); c.stMapOpenCategory('ws:A');
  assert.equal(!!a.small,false); assert.equal(old.small,true);
});

test('time layout preserves global order instead of stacking branches or merging folded categories',()=>{
 const child={...win('child','A',false),par:'a',bw:450};
 const b={...win('b','B',false),bw:450};
 const a={...win('a','A'),kids:['child'],kidsCollapsed:true};
 const a2=win('a2','A'),c=setup([child,b,a,a2]);c.ST.mapMode='time';
 const units=c.stLayout().units.filter(u=>!u.hide);
 assert.deepEqual(Array.from(units,u=>u.win?.id),['child','b','a','a2']);
 assert.equal(units[2].w,6);assert.equal(units[3].w,6);
 assert(units[0].x<units[1].x&&units[1].x<units[2].x);
 assert.equal(child.par,'a');assert.deepEqual(a.kids,['child']);assert.equal(a.kidsCollapsed,true);
 c.ST.mapMode='cat';assert(!c.stLayout().units.some(u=>u.win===child));
});

test('folding a category preserves the horizontal viewport near the end of the stage',()=>{
  const c=restoreContext([win('a','A',false)]);
  const arena={scrollLeft:1600,clientWidth:900,scrollTo({left}){this.scrollLeft=left;}};
  c.document.querySelector=selector=>selector==='#starena'?arena:null;
  c.stNavigationStop=()=>{};
  c.stRender=()=>{
    assert.equal(c.ST.spaceRight,2500);
    arena.scrollLeft=0;
  };
  c.stFoldCat('pj:A');
  assert.equal(arena.scrollLeft,1600);
  assert.equal(c.ST.nodes[0].small,true);
});

test('closing one chat keeps its category peers and interleaved chats', () => {
  const pages = [win('a','A',false), win('free',null,false), win('b','B',false),
    win('folded','A'), {...win('doc','A'), file:{}}, {...win('pm','A'), managerProject:'A'}];
  const c = setup(pages);
  let renders = 0;
  Object.assign(c, {stGroupOf:n => n.group && {id:'pj:'+n.group}, stPmOffSet(){},
    stRender(){ renders++; }, stSave(){}, stContexts(){}});
  vm.runInContext(source.slice(source.indexOf('function stConversationWindow('), source.indexOf('function stPDFReaderZoom(')), c);
  c.stCloseMapChat('a');
  assert.deepEqual(c.ST.nodes.map(n => n.id), ['free','b','folded','doc','pm']);
  assert.equal(renders, 1);
});
