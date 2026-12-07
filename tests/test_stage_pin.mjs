import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const source = fs.readFileSync('src/pga/web/app-stage-pin.js', 'utf8');
function harness() {
  const nodes = ['a','b','c'].map((id, ord) => ({id, ord, el: {classList:{remove(){}},getBoundingClientRect:()=>({width:500})}}));
  let renders=0;
  const c={ST:{},stGroupHidden:()=>false,window:{addEventListener(){}},$:()=>({}),stWins:()=>nodes.slice().sort((a,b)=>a.ord-b.ord),stRender:()=>renders++,stShow(){},stSave(){},stReorderStop(){}};
  vm.runInNewContext(source,c); return {c,nodes,renders:()=>renders};
}
test('pin captures original neighbours and left position; unpin restores after intervening reorder',()=>{
  const {c,nodes,renders}=harness(); const [a,b,z]=nodes;
  c.stPinToggle(b); assert.equal(b.screenPin.x,0);assert.equal(b.screenPin.prev,'a');assert.equal(b.screenPin.next,'c');assert.equal(renders(),1);
  b.ord=0;a.ord=1;z.ord=2;c.stPinToggle(b);
  assert.deepEqual(c.stWins().map(n=>n.id),['a','b','c']);assert.equal(b.screenPin,undefined);assert.equal(c.ST.pinRestoring,false);
});
test('unpin falls back to surviving previous neighbour when next page was closed',()=>{
 const {c,nodes}=harness();const b=nodes[1];c.stPinToggle(b);nodes.pop();c.stPinToggle(b);assert.deepEqual(c.stWins().map(n=>n.id),['a','b']);
});
function press(c, key, changes = {}, frame) {
  const event = {key, ctrlKey:true, preventDefault(){this.defaultPrevented = true;}, stopImmediatePropagation(){}, ...changes};
  c.stPinKey(event, frame);
  return !!event.defaultPrevented;
}
test('Ctrl+P toggles an available pin layer once per press', () => {
  const {c,nodes}=harness();
  c.S={view:'stage'};
  c.document={};
  c.stPinApply=()=>{};
  c.stScheduleFrameLoads=()=>{};
  assert.equal(press(c,'p'),false);
  nodes[0].screenPin={};
  for (const changes of [{isComposing:true},{shiftKey:true},{ctrlKey:false},{metaKey:true},{altKey:true}]) {
    assert.equal(press(c,'p',changes),false);
  }
  assert.equal(press(c,'z'),false);
  assert.equal(press(c,'p'),true);
  assert.equal(c.ST.pinLayerCollapsed,true);
  assert.equal(press(c,'p',{repeat:true}),true);
  assert.equal(c.ST.pinLayerCollapsed,true);
  assert.equal(press(c,'p'),true);
  assert.equal(c.ST.pinLayerCollapsed,false);
  assert.ok(nodes[0].screenPin);
  assert.equal(press(c,'p',{ctrlKey:false,metaKey:true}),true);
  assert.equal(press(c,'p',{ctrlKey:false,metaKey:true}),true);
  assert.equal(press(c,'h'),true);
  c.S.view='chats';
  assert.equal(press(c,'p'),false);
  assert.equal(c.ST.pinLayerCollapsed,true);
});
test('Ctrl+K pins the originating page, falling back to the selected stage page', () => {
  const {c,nodes}=harness();
  c.S={view:'stage'};
  c.document={};
  c.ST.focus='a';
  const frame={closest:()=>({dataset:{nid:'b'}})};
  assert.equal(press(c,'k',{},frame),true);
  assert.ok(nodes[1].screenPin);
  assert.equal(press(c,'k',{repeat:true},frame),true);
  assert.ok(nodes[1].screenPin);
  assert.equal(press(c,'k',{ctrlKey:false,metaKey:true},frame),true);
  assert.equal(nodes[1].screenPin,undefined);
  assert.equal(press(c,'k'),true);
  assert.ok(nodes[0].screenPin);
  nodes[0].el.hidden=true;
  assert.equal(press(c,'k'),false);
  c.S.view='chats';
  c.document.querySelector=()=>null;
  assert.equal(press(c,'k'),false);
});
test('legacy pins dock by content, then dragged pins stay inside the resized arena', () => {
  const {c,nodes}=harness();
  const arena={clientWidth:900,clientHeight:600,style:{setProperty(){}},getBoundingClientRect:()=>({left:30,top:40})};
  c.$=()=>arena;
  c.ST_SMALL=120;
  c.ST.pos=new Map(nodes.map(n=>[n.id,{h:598}]));
  c.readingPDFSource=path=>path.endsWith('.pdf');
  nodes[1].file={path:'paper.pdf'};
  nodes[2].memo=true;
  for(const n of nodes){
    n.screenPin={width:200,x:0,y:2};
    const css={};
    n.el.style={setProperty:(k,v)=>css[k]=parseFloat(v)};
    n.el.getBoundingClientRect=()=>({left:css['--screen-pin-x'],top:css['--screen-pin-y'],width:css['--screen-pin-w'],height:css['--screen-pin-h'],right:css['--screen-pin-x']+css['--screen-pin-w']});
  }
  c.stPinPlace(arena);
  const positions=()=>nodes.map(n=>n.el.getBoundingClientRect().left);
  assert.deepEqual(positions(),[30,730,230]);
  c.stPinMove(nodes[1],-150,0);
  assert.equal(positions()[1],580);
  c.stPinMove(nodes[1],-3000,3000);
  assert.deepEqual([positions()[1],nodes[1].el.getBoundingClientRect().top],[30,42]);
  c.stPinMove(nodes[1],3000,-3000);
  arena.clientWidth=480;
  c.stPinPlace(arena);
  assert.deepEqual([positions()[1],nodes[1].el.getBoundingClientRect().top],[350,40]);
});
