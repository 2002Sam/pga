/* Real frontend, isolated file fixtures and the native-layout bridge; no user data. */
const fs=require('node:fs'),path=require('node:path');
const fixture=fs.readFileSync(path.join(__dirname,'capture-readme.cjs'),'utf8').split('(async()=>{')[0];
const check=async function(){
  const assert=require('node:assert/strict'),out=path.join(root,'logs/pin-occlusion');
  fs.mkdirSync(out,{recursive:true});
  details['chat:teleop-1'] = {...details['chat:demo-research'],key:'chat:teleop-1',title:'星尘 T1',
    turns:[{role:'user',run:'remote',text:'查看遥操使用手册。',at:now},
      {role:'agent',agent:'codex',run:'remote',text:'使用手册已在右侧打开，可以对照阅读。',at:now}]};
  details['chat:test-child'] = {...details['chat:demo-left'],key:'chat:test-child'};
  details['chat:test-next'] = {...details['chat:demo-right'],key:'chat:test-next'};
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const base=`http://127.0.0.1:${server.address().port}`;
  const browser=await chromium.launch({headless:true,executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'});
  try{
    const ctx=await browser.newContext({viewport:{width:1440,height:960},reducedMotion:process.env.PGA_PIN_MOTION || 'no-preference'});
    await ctx.addInitScript(({uid,snap})=>{
      if(window!==window.top)return;
      localStorage.setItem('pga_uid',uid);localStorage.setItem('pga_page_cur','demo-page');
      localStorage.setItem('pga_st4',JSON.stringify(snap));localStorage.setItem('pga_pad_off','1');
      localStorage.setItem('pga_skin','mist');localStorage.setItem('pga_theme','light');
    },{uid,snap:pageSnap});
    await ctx.route('**/*',route=>{
      const req=route.request(),u=new URL(req.url()),body=req.postDataJSON?.();
      if(u.origin!==base)return route.abort();
      if(u.pathname.endsWith('/project-activity')) return route.fulfill({json:[{
        id:'boundary-preview',key:'chat:demo-code',text:'查看遥操作的连接方式',answer:'跨分类窗口排布测试用的回答。',
        agent:'codex',status:'SUCCEEDED',at:now,answered_at:now
      }]});
      if(u.pathname.endsWith('/files/view') && body.path === '/demo/teleop-manual.html') return route.fulfill({json:{
        kind:'text',path:body.path,name:'teleop-manual.html',editable:false,mtime:1,
        text:'<!doctype html><html><body style="padding:32px;font:18px system-ui"><h1>Teleoperation User Manual</h1><h2>Overview</h2><p>Remote operation and data collection.</p></body></html>'}});
      if(u.pathname.endsWith('/files/view'))return route.fulfill({json:{kind:'text',path:body.path,name:'test.html',editable:false,mtime:1,
        text:'<!doctype html><html><body style="background:white;color:#111;font:18px system-ui;padding:30px"><h1>置顶文档</h1><button id="doc-button">文档按钮</button><p>在置顶区域选择和操作文档。</p></body></html>'}});
      if(u.pathname.startsWith('/v1/')||u.pathname==='/healthz')return route.fulfill({json:api(u.href,req)});
      return route.continue();
    });
    const page=await ctx.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(15000);
    await page.goto(base+'/?as='+uid+'&view=stage');
    await page.waitForFunction(()=>window.ST?.pos?.size&&!document.querySelector('#boot'));
    const managerId = await page.evaluate(() => stOpen('chat:pm-demo', {managerProject:'PGA'}).id);
    const managerPin = page.locator(`[data-nid="${managerId}"] [data-stw="pin"]`);
    await managerPin.click();
    const managerSides = () => page.evaluate(id => {
      const rect = n => n.el.getBoundingClientRect();
      const pin = rect(ST.nodes.find(n => n.id === id)), arena = document.querySelector('#starena').getBoundingClientRect();
      const chats = stWins().filter(n => n.key?.startsWith('chat:demo-') && !n.el.hidden).map(rect);
      return [chats.some(r => r.left >= arena.left && r.right <= pin.left),
        chats.some(r => r.left >= pin.right && r.right <= arena.right)];
    }, managerId);
    await page.waitForTimeout(450);
    assert.deepEqual(await managerSides(), [true,true], 'pinning the category manager reveals chats on both sides');
    await page.evaluate(id => {
      const snap = pgSnap();
      snap.view.focus = id;
      snap.view.sl = 25;
      pgApply(snap);
    }, managerId);
    await page.waitForTimeout(450);
    assert.deepEqual(await managerSides(), [true,true], 'restoring a saved manager pin honors the new side columns');
    await page.screenshot({path:path.join(out,'pinned-manager.png')});
    // Drive a real title drag across the pin, then reverse without releasing.
    const motion = await page.evaluate(id => {
      const arena = document.querySelector('#starena'), manager = ST.nodes.find(n => n.id === id);
      const track = ST.pinTrack, pages = track.units.map(u => u.pinPageX);
      stScrollTo(pages[0]);
      const chat = track.units.find(u => u.pinPageX === pages[0] && u.x - pages[0] > track.edge).win;
      return {id:chat.id, width:arena.clientWidth, pin:manager.el.getBoundingClientRect().left};
    }, managerId);
    const title = page.locator(`[data-nid="${motion.id}"] .stwh .stwt`).first();
    const box = await title.boundingBox(), sx = box.x + 4, sy = box.y + box.height/2;
    const rects = () => page.evaluate(([manager,chat]) => [manager,chat].map(id => {
      const {left,right,top} = ST.nodes.find(n => n.id === id).el.getBoundingClientRect();
      return {left,right,top};
    }), [managerId,motion.id]);
    const [anchor,initialChat] = await rects();
    const innerGaps = () => page.evaluate(id => {
      const pin = ST.nodes.find(n => n.id === id).el.getBoundingClientRect();
      const cards = ST.pinTrack.units.map(u => u.win.el.getBoundingClientRect());
      const left = cards.filter(r => r.left < pin.left).map(r => Math.max(0, pin.left - r.right));
      const right = cards.filter(r => r.right > pin.right).map(r => Math.max(0, r.left - pin.right));
      return [Math.min(...left), Math.min(...right)];
    }, managerId);
    const outward = [];
    let sequence = 0;
    const capture = async () => {
      if (!process.env.PGA_PIN_FRAMES) return;
      await page.screenshot({path:path.join(process.env.PGA_PIN_FRAMES, String(sequence++).padStart(3,'0') + '.png')});
    };
    await capture();
    await page.mouse.move(sx,sy); await page.mouse.down();
    for (const direction of [1,-1]) {
      for (let step=1; step<=20; step++) {
        const progress = direction === 1 ? step/20 : 1-step/20;
        await page.mouse.move(sx-motion.width*.5*progress,sy);
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        const [fixed,chat] = await rects();
        if (direction === 1) outward[step] = chat.left;
        else assert(Math.abs(chat.left - (outward[20-step] ?? initialChat.left)) <= 2,
          'reversing the gesture retraces the same path');
        if (step === 10) {
          const gaps = await innerGaps();
          assert(gaps.every(g => g > (initialChat.right - initialChat.left) * .4 && Number.isFinite(g)),
            'both side cards are still sliding while the crossing chat passes behind the pin');
          assert(chat.left >= fixed.left && chat.right <= fixed.right, 'the crossing chat passes behind the manager');
        }
        assert.deepEqual(fixed,anchor,'the pin stays still throughout a drag and its reversal');
        if (step === 20 && direction === 1) assert(chat.right <= fixed.left + 1, 'the right chat has moved into the left slot');
        if (step === 20 && direction === -1) assert(Math.abs(chat.left-initialChat.left)<1,'reversing brings back the same chat');
        await capture();
      }
    }

    await page.mouse.up();
    await page.mouse.move(sx,sy); await page.mouse.wheel(motion.width/2,0);
    await page.waitForFunction(([id,x]) => ST.nodes.find(n => n.id === id).el.getBoundingClientRect().right <= x+1, [motion.id,anchor.left]);
    assert.deepEqual((await rects())[0],anchor,'trackpad travel leaves the pin fixed');
    await page.evaluate(() => stBringBeside('chat:demo-code', 'chat:pm-demo'));
    await page.waitForTimeout(450);
    assert(await page.evaluate(() => {
      const target = stWins().find(n => n.key === 'chat:demo-code').el.getBoundingClientRect();
      const pin = stWins().find(n => n.key === 'chat:pm-demo').el.getBoundingClientRect();
      const arena = document.querySelector('#starena').getBoundingClientRect();
      return target.left >= arena.left && target.right <= arena.right && (target.right <= pin.left || target.left >= pin.right);
    }), 'opening a handling conversation reveals the entire chat beside the manager');
    const originalPage = await page.evaluate(() => pgSnap());
    // Pause a minimap drag between the last PGA chat and an unpinned manager.
    await page.evaluate(() => {
      const snap = pgSnap();
      snap.nodes.push({id:'pga-last',key:'chat:test-next',type:'win',ord:89,bw:580,creationGroup:{id:'pj:PGA',name:'PGA'}},
        {id:'pga-fold',key:'chat:folded-pga',type:'win',ord:89.5,bw:580,small:true,creationGroup:{id:'pj:PGA',name:'PGA'}},
        {id:'remote-manager', key:'chat:pm-remote', type:'win', managerProject:'远程遥操', ord:90, bw:730},
        {id:'remote-chat', key:'chat:teleop-1', type:'win', creationGroup:{id:'pj:远程遥操',name:'远程遥操'}, ord:91, bw:730});
      pgApply(snap);
    });
    await page.waitForTimeout(450);
    const boundary = await page.evaluate(() => {
      const track = ST.pinTrack, cards = track.units, index = cards.findIndex(u => u.win?.id === 'remote-manager');
      if (index < 1) throw Error('Missing category boundary');
      const stop = cards[0].pinPageX + (index-1)*track.width/2;
      stScrollTo(stop);
      const map = document.querySelector('#stmap').getBoundingClientRect();
      const x = stop + track.width*.16;
      return {stop, leftId:cards[index-1].win.id, y:map.top+12,
        from:map.left+stMapX(x), to:map.left+stMapX(x+track.width*.13)};
    });
    await page.mouse.move(boundary.from,boundary.y);
    await page.mouse.down();
    await page.mouse.move(boundary.to,boundary.y,{steps:6});
    await page.waitForTimeout(420);
    assert(await page.evaluate(() => !!ST.mapDrag?.moved), 'minimap owns the held gesture');
    await page.mouse.up();
    await page.waitForFunction(([id,leftId]) => {
      const rect = key => ST.nodes.find(w=>w.id===key).el.getBoundingClientRect();
      const pin = rect(id), left = rect(leftId), right = rect('remote-manager');
      const line = document.querySelector('#stbars [data-stunfold="pga-fold"]').getBoundingClientRect();
      return Math.abs(left.right+ST_GAP-line.left)<2 && Math.abs(line.right+ST_GAP-pin.left)<2
        && Math.abs(right.left-pin.right-ST_GAP)<2;
    }, [managerId,boundary.leftId]);
    const remoteTab = await page.evaluate(() => {
      const map = document.querySelector('#stmap').getBoundingClientRect(), tab = ST.mapPos.get('remote-manager');
      return {x:map.left + tab.x + tab.w/2, y:map.top + 12};
    });
    await page.mouse.click(remoteTab.x, remoteTab.y);
    await page.waitForFunction(() => ST.focus === 'remote-manager');
    await page.waitForTimeout(450);
    assert(await page.evaluate(stop => Math.abs(document.querySelector('#starena').scrollLeft-stop)<2,boundary.stop),
      'selecting the neighboring manager preserves the mixed-category pair');
    const mixed = await page.evaluate(() => pgSnap());
    await page.evaluate(snap => {
      // Swiping across several categories leaves keyboard focus at the starting card.
      const first = ST.pinTrack.units[0];
      snap.view.focus = first.win.id;
      stScrollTo(first.pinPageX);
      pgApply(snap);
    },mixed);
    await page.waitForFunction(stop => Math.abs(document.querySelector('#starena').scrollLeft-stop)<2,boundary.stop);
    await page.locator('[data-nid="remote-manager"] .stloading').waitFor({state:'hidden'});
    const remoteFrame = page.frameLocator('[data-nid="remote-manager"] iframe');
    const question = remoteFrame.locator('.pdrow[data-pdrun="boundary-preview"] .pdbar-text');
    await question.waitFor();
    const questionBox = await question.boundingBox();
    await page.mouse.move(questionBox.x + questionBox.width/2, questionBox.y + questionBox.height/2);
    const preview = page.locator('#answerPreview');
    await preview.getByText('跨分类窗口排布测试用的回答。').waitFor();
    const fixedBox = await page.locator(`[data-nid="${managerId}"]`).boundingBox();
    const previewBox = await preview.boundingBox();
    assert(previewBox.x >= fixedBox.x + fixedBox.width, 'the answer preview stays on the remote side of the pinned manager');
    await page.mouse.move(2,2); await preview.waitFor({state:'hidden'});
    await page.locator('#stbars [data-stunfold="pga-fold"]').click();
    assert.equal(await page.evaluate(() => !!ST.nodes.find(w => w.id === 'pga-fold').small),false,
      'the folded control remains clickable between the two categories');
    await page.mouse.click(2,2);
    await page.evaluate(snap => pgApply(snap),mixed);
    const fixedFrame = page.frameLocator(`[data-nid="${managerId}"] iframe`);
    await fixedFrame.locator('[data-pmproject="远程遥操"]').click();
    await page.waitForFunction(() => ST.groupSolo === 'pj:远程遥操');
    assert.deepEqual(await page.locator(`[data-nid="${managerId}"]`).boundingBox(),fixedBox);
    await page.locator('[data-pjmap="远程遥操"]').first().click();
    await page.waitForFunction(() => !ST.groupSolo);
    await page.evaluate(snap=>pgApply(snap),originalPage);
    // Pan the unfiltered canvas across the category boundary with a reading window in the row.
    const first = await page.evaluate(() => {
      const snap = pgSnap(), group = {id:'pj:远程遥操',name:'远程遥操'};
      for (const [index, title] of ['阅读记录','星尘 T1','Astribot 使用手册','操作记录'].entries()) {
        const key = 'chat:teleop-' + index;
        snap.nodes.push({id:'teleop-' + index, key, title, type:'win', ord:100+index, bw:730, creationGroup:group,
          ...(index === 0 ? {readingKey:key,readingSource:'https://fixture.test/manual'} : {}),
          ...(index === 2 ? {file:{uid:S.uid,path:'/demo/teleop-manual.html'}} : {})});
      }
      pgApply(snap);
      return ST.pinTrack.runs[0].cards[0].pinPageX;
    });
    await page.waitForTimeout(400);
    await page.evaluate(x => stScrollTo(x),first);
    const pinRect = await page.locator(`[data-nid="${managerId}"]`).boundingBox();
    const categoryStride = motion.width / 2;
    // Use the title strip for native horizontal wheel input. No category tab or task link is clicked.
    await page.mouse.move(pinRect.x-36,pinRect.y+12);
    for (let i=0;i<4;i++) {
      await page.mouse.wheel(categoryStride,0);
      await page.waitForTimeout(230);
    }
    await page.mouse.wheel(categoryStride*.29,0);
    await page.waitForFunction(stop => Math.abs(document.querySelector('#starena').scrollLeft-stop)>2,
      first+4*categoryStride);
    await page.waitForFunction(stop => !ST.navigation && !ST.pinPanLayout
      && Math.abs(document.querySelector('#starena').scrollLeft-stop)<2,first+4*categoryStride);
    const crossCategory = () => page.evaluate(id => {
      const pin = ST.nodes.find(w=>w.id===id), rect = w=>w.el.getBoundingClientRect();
      const p = rect(pin), arena = document.querySelector('#starena').getBoundingClientRect();
      const pages = stWins().filter(w=>w.id.startsWith('teleop-')).map(w=>({id:w.id,r:rect(w)}));
      return {filter:ST.groupSolo||null, opacity:getComputedStyle(pin.el.querySelector('.stwin')).opacity,
        left:pages.find(({r})=>r.left>=arena.left-1 && r.right<=p.left+1)?.id,
        right:pages.find(({r})=>r.left>=p.right-1 && r.right<=arena.right+1)?.id,
        overlap:pages.filter(({r})=>r.left<p.right-1 && r.right>p.left+1).map(w=>w.id)};
    },managerId);
    const remote = await crossCategory();
    assert.equal(remote.filter,null);
    assert.deepEqual(remote.overlap,[], 'after a partial swipe no remote window stops underneath the pin');
    assert.deepEqual([remote.left,remote.right],['teleop-1','teleop-2'], JSON.stringify(await page.evaluate(() => ({
      scroll:document.querySelector('#starena').scrollLeft,
      cards:ST.pinTrack?.units.map(u=>[u.win?.id,u.pinPageX,u.win?.el.getBoundingClientRect().left])
    }))));
    await page.frameLocator('[data-nid="teleop-2"] > .stwin > iframe').frameLocator('.fileframe iframe')
      .getByRole('heading',{name:'Teleoperation User Manual'}).click();
    await page.waitForFunction(() => ST.focus === 'teleop-2');
    await page.waitForTimeout(250);
    assert.equal((await crossCategory()).opacity,'1','background focus cannot make the manager translucent');
    assert.deepEqual(await page.locator(`[data-nid="${managerId}"]`).boundingBox(),pinRect);
    await page.screenshot({path:path.join(out,'连续横移到远程遥操.png')});
    await page.mouse.move(pinRect.x-36,pinRect.y+12);
    for (let i=0;i<4;i++) {
      await page.mouse.wheel(-categoryStride,0);
      await page.waitForTimeout(230);
    }
    await page.waitForFunction(x => Math.abs(document.querySelector('#starena').scrollLeft-x)<2,first);
    assert.deepEqual(await managerSides(),[true,true]);
    assert.deepEqual(await page.locator(`[data-nid="${managerId}"]`).boundingBox(),pinRect);
    console.log('PASS continuous horizontal pan across categories and back, including reading and file pages');
    await page.evaluate(snap=>pgApply(snap),originalPage);
    await page.evaluate(() => {
      const snap = pgSnap();
      for (const key of ['demo-research', 'research-notes']) {
        snap.nodes.push({id:key, type:'win', key:'chat:'+key, bw:440, ord:snap.nodes.length,
          creationGroup:{id:'pj:研究笔记',name:'研究笔记'}});
      }
      pgApply(snap);
    });
    const researchTab = page.locator('[data-pjmap="研究笔记"]').first();
    await researchTab.click();
    await page.waitForFunction(() => ST.groupSolo === 'pj:研究笔记');
    const foreign = await page.evaluate(id => {
      const units = ST.pinTrack?.units || [];

      return {placed:ST.pos.has(id), cards:units.map(u => u.win.id)};
    }, managerId);
    assert(foreign.placed, 'the pinned manager keeps a layout position in another category');
    assert.deepEqual(foreign.cards.slice().sort(), ['demo-research','research-notes']);
    const otherChat = page.locator(`[data-nid="${foreign.cards[1]}"] .stwh`).first();
    const pinBox = await managerPin.boundingBox();
    const otherBox = await otherChat.boundingBox();
    assert(otherBox.x > pinBox.x + pinBox.width);
    await page.mouse.move(otherBox.x + 10, otherBox.y + 12);
    await page.mouse.wheel(motion.width / 2, 0);
    await page.waitForFunction(([chat,id]) => {
      const rect = key => ST.nodes.find(n => n.id === key).el.getBoundingClientRect();
      return rect(chat).right <= rect(id).left + 1;
    }, [foreign.cards[1],managerId]);
    assert.deepEqual(await managerPin.boundingBox(), pinBox);
    await researchTab.click();
    await page.waitForFunction(() => !ST.groupSolo);
    const pgaTab = page.locator('[data-pjmap="PGA"]').first();
    await pgaTab.click();
    await page.waitForFunction(() => ST.groupSolo === 'pj:PGA');
    assert.deepEqual(await managerPin.boundingBox(), pinBox);
    await pgaTab.click();
    await page.waitForFunction(() => !ST.groupSolo);
    await page.evaluate(snap => pgApply(snap), originalPage);
    await page.setViewportSize({width:1920,height:960});
    await page.waitForTimeout(450);
    await page.evaluate(() => stScrollTo(ST.pinTrack.units[0].pinPageX));
    await page.waitForTimeout(80);
    assert(Math.max(...await innerGaps()) <= 7, 'narrow saved chat widths hug the pin on a wide display');
    await page.setViewportSize({width:840,height:960});
    await page.evaluate(id => {
      Object.assign(ST.nodes.find(n => n.id === id).screenPin, {moved:true, x:170, resizedWidth:480});
      stRender();
    }, managerId);
    await page.waitForTimeout(450);
    assert((await managerSides()).some(Boolean), 'an existing manager pin with little room on either side leaves a readable column');
    const consecutiveGap = await page.evaluate(() => {
      const cards = ST.units.filter(u => u.pinPageX != null).map(u => u.win.el.getBoundingClientRect());
      return cards[1].left - cards[0].right;
    });
    assert(Math.abs(consecutiveGap - 6) <= 1, 'single-side layout keeps the normal gutter between successive chats');
    await page.setViewportSize({width:1440,height:960});
    await managerPin.click();
    await page.evaluate(id => stClose(ST.nodes.find(n => n.id === id)), managerId);
    await page.evaluate(()=>stMapNavigate('demo-window-1'));
    await page.frameLocator('[data-nid="demo-window-1"] > .stwin > iframe').locator('#chatText').waitFor();
    await page.evaluate(()=>{
      const n=ST.nodes.find(n=>n.id==='demo-window-1'),owner=n.el.querySelector('iframe').contentWindow;
      const el=owner.document.createElement('main');el.id='native-placeholder';
      el.style.cssText='position:fixed;inset:80px 0 10px;background:#d4e6ff;color:#111;padding:20px;z-index:10';
      el.innerHTML='<h2>网页内容</h2><button>网页按钮</button>';owner.document.body.append(el);
      window.pinTestEntry={owner,r:{original:el,nativeId:'test-native',info:{source:'https://fixture.test/'},theme:{}}};
      window.nativePosts=[];window.PGA_NATIVE={browser:true,readingBrowser:true};
      window.webkit={messageHandlers:{pga:{postMessage:msg=>nativePosts.push(msg)}}};
      readingNativeAdd(pinTestEntry.r,owner);
      for(const w of stWins())w.bw=w.id==='demo-window-1'?760:480;
      stRender();
    });
    await page.waitForTimeout(350);
    await page.evaluate(()=>stPinToggle(ST.nodes.find(n=>n.id==='demo-window-0')));
    const chatBounds = () => page.evaluate(() => ['demo-window-0','demo-window-1','demo-window-2'].map(id => {
      const r = ST.nodes.find(n => n.id === id).el.getBoundingClientRect();
      return {left:r.left, right:r.right};
    }));
    await page.waitForTimeout(350);
    const [pinned, ...neighbors] = await chatBounds();
    assert(neighbors.some(r => r.left >= 0 && r.right <= pinned.left), 'a conversation fits to the left');
    assert(neighbors.some(r => r.left >= pinned.right && r.right <= 1440), 'a conversation fits to the right');
    // Switch directly from a regular pin into a category containing a branch.
    const saved = await page.evaluate(() => pgSnap());
    await page.evaluate(() => {
      const group = {id:'pj:研究笔记',name:'研究笔记'}, snap = pgSnap();
      snap.nodes.push({id:'research-root',type:'win',key:'chat:demo-research',ord:90,bw:440,
        kids:['research-child'],sel:'research-child',creationGroup:group},
        {id:'research-child',type:'win',key:'chat:test-child',ord:91,par:'research-root',title:'项目入口方案',bw:440,creationGroup:group},
        {id:'research-next',type:'win',key:'chat:test-next',ord:92,title:'对话入口方案',bw:440,creationGroup:group});
      pgApply(snap);
    });
    const card = page.locator('[data-nid="demo-window-0"]');
    const menu = card.locator('.st-window-menu'), selector = menu.locator('.st-pin-category select');
    const go = async id => {
      await menu.locator('summary').click();
      await selector.selectOption(id);
      await page.waitForFunction(id => (ST.groupSolo || '') === id, id);
      await page.waitForTimeout(350);
    };
    const cardBox = await card.boundingBox();
    await card.evaluate(el => { window.testPinFrame = el.querySelector('iframe').contentDocument; });
    await go('pj:研究笔记');
    const left = page.locator('[data-nid="research-root"]'), right = page.locator('[data-nid="research-child"]');
    const leftBox = await left.boundingBox(), rightBox = await right.boundingBox();
    assert(leftBox && leftBox.x + leftBox.width <= cardBox.x + 1);
    assert(rightBox && rightBox.x >= cardBox.x + cardBox.width - 1);
    for (const id of ['research-root','research-child']) {
      await page.frameLocator(`[data-nid="${id}"] > .stwin > iframe`).locator('#chatText').waitFor();
    }
    const header = await right.locator('.stwh .stwt').boundingBox();
    const stride = await page.evaluate(() => document.querySelector('#starena').clientWidth/2);
    await page.mouse.move(header.x+2, header.y+5); await page.mouse.down();
    const frames = process.env.PGA_CATEGORY_PIN_FRAMES;
    let seq = 0;
    for (const progress of Array.from({length:33},(_,i) => 1 - Math.abs(16-i)/16)) {
      await page.mouse.move(header.x+2-stride*progress,header.y+5);
      await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
      assert.deepEqual(await card.boundingBox(), cardBox);
      if (frames) await page.screenshot({path:path.join(frames,String(seq++).padStart(3,'0')+'.png')});
      if (progress === 1) {
        const box = await right.boundingBox();
        assert(box.x + box.width <= cardBox.x + 1, 'branch travels from the right column into the left');
      }
    }
    await page.mouse.up();
    await page.screenshot({path:path.join(out,'跨分类置顶对话.png')});
    await page.evaluate(() => { stFoldCat('pj:PGA'); stTidyCategory('pj:PGA'); });
    await go('pj:PGA'); await go('pj:研究笔记');
    assert.deepEqual(await card.boundingBox(),cardBox);
    assert(await card.evaluate(el => el.querySelector('iframe').contentDocument === window.testPinFrame),
      'same pinned chat document survives category filters, fold and tidy');
    await card.locator('[data-stw="pin"]').click();
    await card.waitFor({state:'hidden'});
    await page.evaluate(snap => { ST.groupSolo=null; pgApply(snap); },saved);
    await page.waitForTimeout(350);
    await page.setViewportSize({width:840,height:960});
    await page.waitForTimeout(400);
    const [narrowPin, narrowChat] = await chatBounds();
    assert(narrowChat.left >= narrowPin.right && narrowChat.right <= 840, 'a narrow stage keeps one readable side');
    await page.setViewportSize({width:1440,height:960});
    await page.waitForTimeout(400);
    await page.evaluate(() => stPinMove(ST.nodes.find(n => n.id === 'demo-window-0'), -160, 0));
    await page.waitForTimeout(400);
    const [dragged, ...adjacent] = await chatBounds();
    assert(dragged.left < pinned.left && adjacent.every(r => r.right <= dragged.left || r.left >= dragged.right), `neighbors follow a moved pin: ${JSON.stringify({dragged,adjacent,pinned})}`);
    const savedPin=await page.evaluate(()=>JSON.stringify(ST.nodes.find(n=>n.id==='demo-window-0').screenPin));
    await page.keyboard.press('Control+h');
    await page.waitForFunction(()=>ST.pinLayerCollapsed && ST.nodes.find(n=>n.id==='demo-window-0').el.hidden);
    const stable = await page.evaluate(() => {
      const pin = ST.nodes.find(n => n.id === 'demo-window-0').el;
      const other = ST.nodes.find(n => n.id === 'demo-window-1');
      const wasSmall = other.small; other.small = true; stRender();
      const bars = document.querySelector('#stbars');
      const first = [...bars.children];
      const observer = new MutationObserver(() => {});
      observer.observe(pin, {attributes:true, attributeFilter:['hidden'], attributeOldValue:true});
      for (let i=0; i<5; i++) stRender();
      const records = observer.takeRecords(); observer.disconnect();
      const preserved = first.every((node,i) => node === bars.children[i]);
      other.small = wasSmall; stRender();
      return {revealed:records.some(r => r.oldValue !== null && records.some(x => x.oldValue === null)),
        preserved, count:first.length};
    });
    assert(stable.count > 0, 'fixture contains edge bars');
    assert(stable.preserved, 'unchanged edge bars retain DOM identity across layout refreshes');
    assert(!stable.revealed, 'hidden pinned windows never transiently reappear during layout');
    await page.keyboard.press('Control');
    assert.equal(await page.evaluate(()=>ST.pinLayerCollapsed),true);
    await page.keyboard.press('Control+h');
    await page.waitForFunction(()=>!ST.pinLayerCollapsed && !ST.nodes.find(n=>n.id==='demo-window-0').el.hidden);
    assert.equal(await page.evaluate(()=>JSON.stringify(ST.nodes.find(n=>n.id==='demo-window-0').screenPin)),savedPin);
    const overlap=async()=>{
      await page.evaluate(()=>{stRender();stScrollTo(ST.pos.get('demo-window-1').x-180);});
      await page.waitForTimeout(350);
    };
    const inspect=()=>page.evaluate(()=>({native:readingNativeRect(window.pinTestEntry),posted:nativePosts.findLast(m=>m.op==='layout')?.items[0],pins:[...document.querySelectorAll('.st-screen-pinned:not([hidden])')].map(e=>{
      const b=e.getBoundingClientRect();return{x:b.x,y:b.y,width:b.width,height:b.height};})}));
    const clearPins=state=>{
      assert(state.native,'partially visible web page remains attached');
      for(const p of state.pins){const c=state.native.clip;assert(c.x>=p.x+p.width-.01||c.x+c.width<=p.x+.01||c.y>=p.y+p.height-.01||c.y+c.height<=p.y+.01,'native web view must not cover or capture input on a pinned page');}
    };
    await overlap();const initial=await inspect();clearPins(initial);assert.deepEqual(initial.posted,initial.native);
    await page.screenshot({path:path.join(out,'pinned-chat.png')});
    await page.evaluate(async () => {
      const chat = ST.nodes.find(n => n.id === 'demo-window-1');
      const pin = ST.nodes.find(n => n.id === 'demo-window-0').el;
      chat.bw = 320; stRender();
      const arena = document.querySelector('#starena');
      // Locate full occlusion in painted coordinates, including the handoff animation.
      const center = el => { const r = el.getBoundingClientRect(); return (r.left + r.right)/2; };
      let lo = 0, hi = arena.scrollWidth - arena.clientWidth;
      for (let i=0; i<15; i++) {
        const x = (lo + hi)/2;
        stScrollTo(x);
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        if (center(chat.el) > center(pin)) lo = x; else hi = x;
      }
    });
    await page.waitForTimeout(350);const covered=await inspect();assert.equal(covered.native,null);assert.equal(covered.posted,undefined,'fully covered native view detaches and cannot capture clicks');
    await page.evaluate(()=>{ST.nodes.find(n=>n.id==='demo-window-1').bw=760;});await overlap();clearPins(await inspect());
    // The hidden portion returns as soon as the pin is released, without reload.
    await page.evaluate(()=>stPinToggle(ST.nodes.find(n=>n.id==='demo-window-0')));await overlap();
    const full=await inspect();assert.equal(full.native.clip.x,full.native.rect.x);
    // Real nested HTML/document iframe: the same native clip must respect it.
    const fileId=await page.evaluate(async()=>{const n=await stOpenFile('/demo/test.html','chat:demo-code');return n.id;});
    const file=page.frameLocator(`[data-nid="${fileId}"] > .stwin > iframe`).frameLocator('.fileframe iframe');
    await file.locator('#doc-button').waitFor();
    await page.evaluate(id=>stPinToggle(ST.nodes.find(n=>n.id===id)),fileId);await overlap();clearPins(await inspect());
    await file.locator('#doc-button').click();assert(await file.locator('#doc-button').evaluate(el=>el===el.ownerDocument.activeElement),'click reaches the nested document');
    const opaque=await page.locator(`[data-nid="${fileId}"] > .stwin`).evaluate(e=>getComputedStyle(e).backgroundColor);
    assert(!/^rgba\([^)]*,\s*0?\./.test(opaque),'pinned surface must not reveal content through a glass skin');
    // A pinned native page may use its own area alongside another pin.
    await page.evaluate(()=>stPinToggle(ST.nodes.find(n=>n.id==='demo-window-1')));await page.waitForTimeout(350);
    assert((await inspect()).native?.clip.width>100,'native page is not occluded by its own pin');
    await page.evaluate(()=>document.querySelector('#vStage').classList.add('overview'));
    assert.equal((await inspect()).native,null,'overview thumbnails must receive input instead of a native overlay');
    await page.evaluate(()=>document.querySelector('#vStage').classList.remove('overview'));
    const frame=page.locator('[data-nid="demo-window-1"]');
    await frame.evaluate(e=>e.style.visibility='hidden');assert.equal((await inspect()).native,null);
    await frame.evaluate(e=>e.style.visibility='');assert((await inspect()).native);
    await page.screenshot({path:path.join(out,'pinned-document.png')});
    assert.deepEqual(errors,[]);console.log('PASS partial/full native clipping, unpin restore, pinned HTML document clicks, opaque glass skin, self pin, overview and hidden ancestors');
  }finally{await browser.close();server.close();}
};
new Function('require','__dirname',fixture+'('+check.toString()+')().catch(e=>{console.error(e);server.close();process.exitCode=1;});')(require,__dirname);
