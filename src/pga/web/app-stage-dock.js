/* Middle-button overview and sorting: transient visuals; keep every iframe mounted. */
const ST_DOCK_UNGROUPED = '__ungrouped';

function stDockGroupId(n) {
  return stGroupOf(n)?.id || ST_DOCK_UNGROUPED;
}

function stDockOrder(items, moving, slot) {
  const rest = items.filter(n => n !== moving);
  rest.splice(Math.max(0, Math.min(rest.length, slot)), 0, moving);
  return rest;
}

function stDockMarksOf(n) {
  const values = [];
  const marks = Object.values(ST.positionMarks || {});
  const norm = k => k && typeof unifiedFeedKey === 'function' ? unifiedFeedKey(k) : k;
  const matched = [];
  for (const mark of marks) {
    if (!mark) continue;
    const hit = typeof stMarkNode === 'function'
      ? stMarkNode(mark) === n
      : (mark.id === n.id || (!mark.resource && mark.key && n.key && norm(mark.key) === norm(n.key)));
    if (hit && mark.digit) matched.push(mark);
  }
  matched.sort((a, b) => Number(a.digit) - Number(b.digit));
  for (const mark of matched) values.push(String(mark.digit));
  const annotations = typeof stMarks === 'function' ? stMarks() : null;
  if (n.key && annotations?.[n.key]?.mark) values.push(String(annotations[n.key].mark));
  return values;
}

function stDockPeers(n, all, showAll = false) {
  if (n.screenPin) return [];
  if (showAll || ST.mapMode === 'time') return all.filter(p => !p.screenPin);
  const group = stGroupOf(n)?.id;
  const parentId = w => w.tidyLinear ? null : w.par || null;
  const peers = all.filter(p => parentId(p) === parentId(n) && stGroupOf(p)?.id === group && !p.screenPin);
  if (parentId(n)) {
    const parent = ST.nodes.find(p => p.id === n.par);
    peers.sort((a, b) => (parent?.kids || []).indexOf(a.id) - (parent?.kids || []).indexOf(b.id));
  }
  return peers;
}

function stDockMerge(all, peers, ordered) {
  let i = 0;
  return all.map(n => peers.includes(n) ? ordered[i++] : n);
}

// Time mode: freely reorder any non-pinned conversation anywhere across the stage.
// Category mode: reorder strictly within the conversation's own category.
function stDockPlan(all, n, slot, showAll = false) {
  if (n.screenPin) return { order: all };
  const rest = all.filter(w => w !== n);
  slot = Math.max(0, Math.min(rest.length, slot));
  if (showAll || ST.mapMode === 'time') {
    const movable = all.filter(w => !w.screenPin);
    const movableSlot = rest.slice(0, slot).filter(w => !w.screenPin).length;
    const ordered = stDockOrder(movable, n, movableSlot);
    return { order: stDockMerge(all, movable, ordered), peers: movable, ordered };
  }
  const peers = stDockPeers(n, all);
  if (!peers.includes(n)) return { order: all, peers, ordered: peers };
  const peerSlot = rest.slice(0, slot).filter(w => peers.includes(w)).length;
  const ordered = stDockOrder(peers, n, peerSlot);
  return { order: stDockMerge(all, peers, ordered), peers, ordered };
}

function stDockGroupsOf(order) {
  const map = new Map(), list = [];
  for (const n of order) {
    const id = stDockGroupId(n);
    let entry = map.get(id);
    if (!entry) {
      const g = stGroupOf(n) || { id, name: L('其他', 'Other'), c: 'var(--muted)' };
      entry = { id, g, wins: [] };
      map.set(id, entry);
      list.push(entry);
    }
    entry.wins.push(n);
  }
  return list;
}

function stDockHint(k) {
  const text = ST.mapMode === 'time'
    ? L('时间模式：随意拖动调整所有对话顺序 · 单击进入 · × 关闭窗口 · Esc 退出', 'Time mode: drag any conversation anywhere · Click to open · × closes window · Esc exits')
    : k.showAll ? L('拖动页面可跨分类排序 · 单击进入 · × 关闭窗口 · Esc 退出', 'Drag pages across categories to reorder · Click to open · × closes window · Esc exits')
    : L('分类模式：点击分区展开，拖动分区调整顺序 · 分类内拖动排序 · 单击进入 · × 关闭窗口 · Esc 退出', 'Category mode: click a category to expand · Drag categories to reorder · Drag to reorder within category · Click to open · × closes window · Esc exits');
  if (k.hint.firstChild?.nodeType === 3) k.hint.firstChild.textContent = text;
  else k.hint.textContent = text;
}

function stDockTitleOf(n) {
  if (n.file) return n.title || '';
  if (n.memo && typeof memoNodeTitle === 'function') return memoNodeTitle(n);
  if (n.knowledge && typeof knowledgeTitle === 'function') return knowledgeTitle(n);
  if (n.pad) return L('计划', 'Plans');
  return (n.key ? stTitle(n.key) : '') || n.managerProject || n.title || L('新对话', 'New chat');
}

function stDockStart(d) {
  const arena = $('#starena');
  const all = stWins();
  const byTime = ST.mapMode === 'time';
  const peers = stDockPeers(d.n, all);
  if (!peers.includes(d.n)) peers.push(d.n);
  const selectedId = d.n.id;
  const expandedGroup = byTime ? null : stDockGroupId(d.n);
  const layer = document.createElement('div');
  layer.className = 'st-dock-layer' + (byTime ? ' bytime' : ' bycat');
  layer.style.left = arena.scrollLeft + 'px';
  layer.style.width = arena.clientWidth + 'px';

  const hint = document.createElement('div');
  hint.className = 'st-dock-hint';
  layer.append(hint);

  const bars = all.map(n => {
    const bar = document.createElement('div');
    bar.className = 'st-dock-line';
    if (n.id === selectedId) bar.classList.add('st-dock-selected');
    if (n.small || n.mini) bar.classList.add('is-folded');
    bar.dataset.dockPick = n.id;
    bar.dataset.dockGroup = stDockGroupId(n);
    bar.style.setProperty('--dock-color', stGroupOf(n)?.c || 'var(--accent)');
    const marks = stDockMarksOf(n);
    if (marks.length) {
      bar.classList.add('has-mark');
      bar.dataset.dockMark = marks.join(',');
      const badge = document.createElement('b');
      badge.className = 'st-dock-mark';
      badge.textContent = marks.join('·');
      badge.title = L('标记 ', 'Mark ') + marks.join(' · ');
      bar.append(badge);
    }
    const title = document.createElement('span');
    bar.title = stDockTitleOf(n);
    const topic = bar.title.trim().replace(/^(?:我们来讨论一下|请帮我|我想了解一下)[，：、:\s]*/u, '') || bar.title;
    const chars = Array.from(topic);
    const limit = /\p{Script=Han}/u.test(topic) ? 10 : 22;
    title.textContent = chars.length > limit ? chars.slice(0, limit).join('').trimEnd() + '…' : topic;
    const folded = n.small || n.mini;
    if (!folded) title.textContent = bar.title;
    bar.append(title);
    const data = typeof stSummaryData === 'function' ? stSummaryData(n) : null;
    const excerpt = document.createElement('small');
    const latest = data?.excerpts?.filter(x => x.role !== L('你', 'You')).at(-1) || data?.excerpts?.at(-1);
    function renderExcerpt(summary, messages) {
      const fallback = L('暂无内容概要', 'No summary yet');
      if (folded) {
        const reply = messages.filter(m => m.role !== L('你', 'You')).at(-1) || messages.at(-1);
        excerpt.textContent = String(summary || reply?.text || fallback).replace(/\s+/g, ' ').slice(0, 90);
        return;
      }
      excerpt.textContent = summary || (messages.length ? '' : fallback);
      for (const message of messages.slice(-3)) {
        const turn = document.createElement('article');
        const role = document.createElement('b');
        role.textContent = message.role;
        const body = document.createElement('p');
        body.textContent = message.text.slice(0, 900);
        turn.append(role, body);
        excerpt.append(turn);
      }
    }
    renderExcerpt(data?.summary, data?.excerpts || []);
    bar.append(excerpt);
    if (!data?.summary && !latest?.text && n.key && typeof api === 'function') {
      const imported = /^(c:|imp:)/.test(n.key);
      const url = imported ? `/v1/users/${S.uid}/imported/${encodeURIComponent(n.key.replace(/^(c:|imp:)/, ''))}` : `/v1/users/${S.uid}/chats/${encodeURIComponent(n.key)}`;
      api(url).then(r => {
        if (!layer.isConnected) return;
        const messages = (r.turns || []).filter(t => t.text).slice(-3).map(t => ({
          role: t.role === 'user' ? L('你', 'You') : L('回答', 'Reply'),
          text: String(t.text),
        }));
        renderExcerpt(r.summary || r.excerpt, messages);
      }).catch(() => {});
    }
    layer.append(bar);
    return { n, bar };
  });

  const catBlocks = new Map();
  if (!byTime) {
    for (const group of stDockGroupsOf(all)) {
      const block = document.createElement('div');
      block.className = 'st-dock-cat';
      block.dataset.dockCat = group.id;
      block.style.setProperty('--dock-color', group.g?.c || 'var(--accent)');
      block.tabIndex = 0;
      block.setAttribute('role', 'button');
      block.setAttribute('aria-label', `${group.g?.name || group.id} (${group.wins.length})`);
      block.title = `${group.g?.name || group.id} · ${L(`${group.wins.length} 个对话 · 点击展开，拖动排序`, `${group.wins.length} chats · click to expand or drag to reorder`)}`;
      const catMarks = group.wins.flatMap(stDockMarksOf);
      if (catMarks.length) {
        const badge = document.createElement('b');
        badge.className = 'st-dock-cat-marks';
        badge.textContent = catMarks.slice(0, 3).join('·');
        block.append(badge);
      }
      const name = document.createElement('span');
      name.textContent = group.g?.name || group.id;
      const count = document.createElement('em');
      count.textContent = String(group.wins.length);
      block.append(name, count);
      layer.append(block);
      catBlocks.set(group.id, block);
    }
  }

  arena.append(layer);
  const rect = d.el.getBoundingClientRect();
  d.dock = {
    layer, hint, bars, catBlocks, all, peers, selectedId, expandedGroup,
    slot: all.indexOf(d.n), initial: all.indexOf(d.n),
    scroll: arena.scrollLeft, width: arena.clientWidth, styles: d.el.getAttribute('style'),
    hidden: [], rect, expandedRange: [20, Math.max(20, arena.clientWidth - 20)], barWidth: 30,
  };
  // Mute every stage window (including the selected page); no live scaled thumbnail is shown.
  for (const el of document.querySelectorAll('#stnodes > .stnode, #stbars > *')) {
    d.dock.hidden.push(el);
    el.classList.add('st-dock-muted');
  }
  stDockHint(d.dock);
  stDockOverviewLayout(d, all);
  d.dock.baseCenters = new Map(d.dock.centers);
  stDockMove(d, d.sx, d.sy);
}

function stDockExpandGroup(d, groupId) {
  const k = d?.dock;
  if (!k || ST.mapMode === 'time' || k.reorder || !groupId || k.expandedGroup === groupId) return false;
  if (!k.all.some(n => stDockGroupId(n) === groupId)) return false;
  k.expandedGroup = groupId;
  stDockOverviewLayout(d, k.all);
  return true;
}
if (typeof window !== 'undefined') window.stDockExpandGroup = stDockExpandGroup;

function stDockTargetSlot(all, moving, peers, centers, x) {
  let target = moving;
  for (const peer of peers) {
    if (Math.abs(centers.get(peer) - x) < Math.abs(centers.get(target) - x)) target = peer;
  }
  return all.indexOf(target);
}

function stDockMove(d, sx, sy) {
  if (d.dock?.latched) return;
  const k = d.dock;
  const movedNow = d.moved || Math.hypot(sx - d.sx, sy - d.sy) > 4;
  const baseCenter = k.baseCenters?.get(d.n) ?? k.centers?.get(d.n) ?? (k.width / 2);
  const [minX, maxX] = k.expandedRange || [16, Math.max(16, k.width - 16)];
  const x = Math.max(minX, Math.min(maxX, baseCenter + (sx - d.sx)));
  if (movedNow) {
    d.moved = true;
    const centers = k.baseCenters || k.centers || new Map();
    k.slot = stDockTargetSlot(k.all, d.n, k.peers, centers, x);
    k.plan = stDockPlan(k.all, d.n, k.slot);
  }
  stDockHint(k);
  stDockOverviewLayout(d, k.plan?.order || k.all);
  const activeBar = k.bars.find(b => b.n === d.n)?.bar;
  if (activeBar && d.moved) {
    activeBar.classList.add('st-dock-sorting');
    activeBar.style.transform = `translateX(${(x - (parseFloat(activeBar.style.width) || 30) / 2).toFixed(1)}px)`;
  }
  k.bars.forEach(({ n, bar }) => bar.classList.toggle('eligible', k.peers.includes(n)));
  d.lx = sx;
  d.ly = sy;
}

function stDockCommit(d) {
  const k = d.dock;
  if (k.plan) {
    if (!d.moved) return;
    const { order, peers, ordered } = k.plan;
    if (ST.mapMode === 'time') {
      const movable = peers || order;
      const ranks = movable.map(n => n.ord ?? 0).sort((a, b) => a - b);
      (ordered || order).forEach((n, i) => {
        n.ord = ranks[i];
        if (n.overviewOrder != null) n.overviewOrder = ranks[i];
      });
      ST.timeManualOrder = true;
    } else if (!k.showAll && d.n.par && !d.n.tidyLinear && peers && ordered) {
      const parent = ST.nodes.find(n => n.id === d.n.par);
      let i = 0;
      if (parent) parent.kids = parent.kids.map(id => peers.some(n => n.id === id) ? ordered[i++].id : id);
    } else if (peers && ordered) {
      order.forEach((n, i) => {
        n.ord = i;
        if (n.overviewOrder != null) n.overviewOrder = i;
      });
      for (const manager of ordered.filter(n => n.managerProject)) {
        manager.manualDockPosition = true;
        delete manager.managerBeside;
      }
    } else {
      const ranks = order.map(n => n.ord ?? 0).sort((a, b) => a - b);
      order.forEach((n, i) => {
        n.ord = ranks[i];
        if (n.overviewOrder != null) n.overviewOrder = ranks[i];
      });
    }
    return;
  }
  if (d.moved && k.slot !== k.initial) {
    const ordered = stDockOrder(k.peers, d.n, k.slot);
    if (ST.mapMode === 'time') {
      const ranks = k.peers.map(n => n.ord ?? 0).sort((a, b) => a - b);
      ordered.forEach((n, i) => { n.ord = ranks[i]; if (n.overviewOrder != null) n.overviewOrder = ranks[i]; });
      ST.timeManualOrder = true;
    } else if (!k.showAll && d.n.par && !d.n.tidyLinear) {
      const parent = ST.nodes.find(n => n.id === d.n.par);
      let i = 0;
      if (parent) parent.kids = parent.kids.map(id => k.peers.some(n => n.id === id) ? ordered[i++].id : id);
    } else {
      const ranks = k.peers.map(n => n.ord ?? 0).sort((a, b) => a - b);
      ordered.forEach((n, i) => { n.ord = ranks[i]; if (n.overviewOrder != null) n.overviewOrder = ranks[i]; });
    }
    k.initial = k.slot;
  }
}

// Reflow only the overview visuals. Never move/reload the conversation iframes.
function stDockOverviewLayout(d, order = d.dock.all) {
  const k = d.dock;
  const barMap = new Map(k.bars.map(b => [b.n, b.bar]));
  const pad = 20, usable = Math.max(1, k.width - pad * 2);
  k.centers = new Map();

  function placeBars(wins, left, width) {
    const folded = wins.filter(n => n.small || n.mini).length;
    const compactPitch = Math.min(24, width / Math.max(1, wins.length));
    const open = wins.length - folded;
    const openPitch = open ? (width - folded * compactPitch) / open : 0;
    let edge = left + (open ? 0 : (width - folded * compactPitch) / 2);
    for (const n of wins) {
      const compact = n.small || n.mini;
      const pitch = compact ? compactPitch : openPitch;
      const barWidth = Math.max(1, compact ? pitch - 2 : pitch - Math.min(8, pitch * 0.08));
      const center = edge + pitch / 2;
      k.centers.set(n, center);
      const bar = barMap.get(n);
      if (bar) {
        bar.hidden = false;
        bar.style.width = barWidth + 'px';
        bar.style.transform = `translateX(${center - barWidth / 2}px)`;
      }
      edge += pitch;
    }
    k.expandedRange = [left, left + width];
  }

  if (k.showAll || ST.mapMode === 'time' || !k.catBlocks?.size) {
    if (k.showAll) for (const block of k.catBlocks.values()) block.hidden = true;
    placeBars(order, pad, usable);
    return;
  }

  const groups = stDockGroupsOf(order);
  if (!k.expandedGroup || !groups.some(g => g.id === k.expandedGroup)) {
    k.expandedGroup = stDockGroupId(d.n);
    if (!groups.some(g => g.id === k.expandedGroup)) k.expandedGroup = groups[0]?.id || null;
  }
  const collapsedCount = Math.max(0, groups.length - 1);
  const catGap = 10;
  const blockW = collapsedCount
    ? Math.min(56, Math.max(28, Math.floor((usable * 0.42 - collapsedCount * catGap) / collapsedCount)))
    : 0;
  const totalCollapsedW = collapsedCount * (blockW + catGap);
  const expandedW = Math.max(120, usable - totalCollapsedW);

  let x = pad;
  for (const group of groups) {
    const block = k.catBlocks.get(group.id);
    if (group.id === k.expandedGroup) {
      if (block) {
        const width = Math.min(160, expandedW);
        block.hidden = false;
        block.classList.add('expanded');
        block.style.width = width + 'px';
        block.style.transform = `translateX(${x + (expandedW - width) / 2}px)`;
        block.setAttribute('aria-expanded', 'true');
      }
      k.expandedRange = [x, x + expandedW];
      placeBars(group.wins, x, expandedW);
      x += expandedW + (group === groups.at(-1) ? 0 : catGap);
    } else {
      if (block) {
        block.hidden = false;
        block.classList.remove('expanded');
        block.setAttribute('aria-expanded', 'false');
        block.style.width = blockW + 'px';
        block.style.transform = `translateX(${x.toFixed(1)}px)`;
        block.classList.toggle('has-selected', group.wins.some(w => w.id === k.selectedId));
      }
      const cx = x + blockW / 2;
      for (const n of group.wins) {
        k.centers.set(n, cx);
        const bar = barMap.get(n);
        if (bar) bar.hidden = true;
      }
      x += blockW + catGap;
    }
  }
}

function stDockGroupDragStart(d, groupId, e) {
  const k = d.dock;
  if (k.reorder) return;
  const el = k.catBlocks.get(groupId);
  const groups = stDockGroupsOf(k.all);
  const centers = new Map(groups.map(g => {
    const first = k.centers.get(g.wins[0]), last = k.centers.get(g.wins.at(-1));
    return [g.id, (first + last) / 2];
  }));
  k.ignoreClick = false;
  k.reorder = { groupId, groups, centers, el, sx: e.clientX, sy: e.clientY, id: e.pointerId, order: k.all };
  el.setPointerCapture?.(e.pointerId);
}

function stDockReorderStart(d, n, e) {
  const k = d.dock;
  if (k.reorder) return;
  stDockOverviewLayout(d);
  const peers = stDockPeers(n, k.all, k.showAll), initial = peers.indexOf(n);
  k.ignoreClick = false;
  const el = k.bars.find(b => b.n === n)?.bar || null;
  k.reorder = {
    n, peers, initial, slot: initial, sx: e.clientX, sy: e.clientY, id: e.pointerId,
    centers: new Map(k.centers), moved: false, order: k.all, el,
  };
  // Capture on the bar, so a plain click still selects that conversation.
  try { k.reorder.el?.setPointerCapture?.(e.pointerId); } catch {}
}

function stDockReorderMove(d, e) {
  const k = d.dock, r = k.reorder;
  if (!r || r.id !== e.pointerId || r.n?.screenPin) return;
  const dx = e.clientX - r.sx, dy = e.clientY - r.sy;
  if (!r.moved && Math.hypot(dx, dy) < 6) return;
  r.moved = true;
  r.el?.classList.add('st-dock-sorting');
  if (r.groupId) {
    const moving = r.groups.find(g => g.id === r.groupId);
    const x = Math.max(0, Math.min(k.width, r.centers.get(r.groupId) + dx));
    const slot = r.groups.filter(g => g !== moving && r.centers.get(g.id) < x).length;
    r.order = stDockOrder(r.groups, moving, slot).flatMap(g => g.wins);
    stDockOverviewLayout(d, r.order);
    r.el.style.transform = `translateX(${x - parseFloat(r.el.style.width) / 2}px)`;
    return;
  }
  const [minX, maxX] = k.expandedRange || [12, Math.max(12, k.width - 12)];
  const x = Math.max(minX, Math.min(maxX, (r.centers.get(r.n) ?? minX) + dx));
  r.slot = stDockTargetSlot(k.all, r.n, r.peers, r.centers, x);
  r.plan = stDockPlan(k.all, r.n, r.slot, k.showAll);
  r.order = r.plan.order;
  stDockHint(k);
  stDockOverviewLayout(d, r.order);
  if (r.el) r.el.style.transform = `translateX(${(x - (parseFloat(r.el.style.width) || 30) / 2).toFixed(1)}px)`;
}

function stDockReorderEnd(d, cancel = false) {
  const k = d.dock, r = k.reorder;
  if (!r) return;
  k.reorder = null;
  k.ignoreClick = r.moved;
  r.el?.classList.remove('st-dock-sorting');
  try { if (r.el?.hasPointerCapture?.(r.id)) r.el.releasePointerCapture(r.id); } catch {}
  if (r.moved && !cancel) {
    if (r.groupId) {
      r.order.forEach((n, i) => {
        n.ord = i;
        if (n.overviewOrder != null) n.overviewOrder = i;
      });
    } else stDockCommit({ n: r.n, moved: true, dock: { showAll: k.showAll, plan: r.plan, peers: r.peers, slot: r.slot, initial: r.initial } });
    k.all = r.order;
    stSave();
  }
  stDockOverviewLayout(d);
}

function stDockRelease(d) {
  const k = d.dock;
  if (!k || k.latched) return d;
  if (ST.raf) { cancelAnimationFrame(ST.raf); ST.raf = 0; }
  ST.nx = null;
  stDockCommit(d);
  const baseAll = k.all || k.peers || [d.n, ...k.bars.map(b => b.n)];
  k.all = k.plan?.order || (d.moved ? stDockMerge(baseAll, k.peers || baseAll, stDockOrder(k.peers || baseAll, d.n, k.slot)) : baseAll);
  k.bars.forEach(({ bar }) => bar.classList.remove('st-dock-sorting'));
  ST.drag = null;
  ST.overview = d;
  k.latched = true;
  $('#vStage').classList.remove('dragging');
  $('#vStage').classList.add('overview');
  k.layer.classList.add('latched');
  k.layer.tabIndex = -1;
  k.layer.setAttribute('aria-label', L('对话缩略视图', 'Conversation overview'));
  stDockHint(k);
  if (k.catBlocks.size) {
    const toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'st-dock-scope';
    toggle.textContent = L('全部展示', 'Show all');
    k.layer.append(toggle);
  }
  for (const { n, bar } of k.bars) {
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'st-dock-close';
    close.dataset.dockClose = n.id;
    close.textContent = '×';
    close.title = L('关闭窗口 · ', 'Close window · ') + stDockTitleOf(n);
    close.setAttribute('aria-label', close.title);
    bar.append(close);
    bar.tabIndex = 0;
    bar.setAttribute('role', 'button');
    bar.setAttribute('aria-label', stDockTitleOf(n));
  }
  // Hidden live pages keep streaming, but must not take keyboard focus in overview.
  const inertTargets = new Set([...k.hidden, d.el?.querySelector?.('.stwin')].filter(Boolean));
  k.inert = [...inertTargets].map(el => [el, el.inert]);
  for (const [el] of k.inert) el.inert = true;
  stDockOverviewLayout(d);
  k.layer.focus({ preventScroll: true });
  stSave();
  return d;
}

function stDockFinish(d, cancel = false) {
  const k = d.dock;
  if (!k) return;
  const middle = ST.middlePan;
  ST.middlePan = null;
  try { middle?.capture?.releasePointerCapture(middle.id); } catch {}
  if (k.reorder) stDockReorderEnd(d, true);
  if (ST.raf) { cancelAnimationFrame(ST.raf); ST.raf = 0; }
  ST.nx = null;
  ST.drag = null;
  if (ST.overview === d) ST.overview = null;
  k.layer.remove();
  for (const [el, inert] of k.inert || []) el.inert = inert;
  k.hidden.forEach(el => el.classList.remove('st-dock-muted'));
  d.el?.classList.remove('st-dock-held', 'held');
  if (d.el) {
    if (k.styles === null) d.el.removeAttribute('style');
    else if (k.styles !== undefined) d.el.setAttribute('style', k.styles);
  }
  $('#vStage').classList.remove('dragging', 'overview');
  if (!cancel) stDockCommit(d);
  stRender();
  $('#starena').scrollLeft = k.scroll;
  if (!cancel) stSave();
  return d;
}

function stDockCancel() {
  const d = ST.overview || (ST.drag?.dock && ST.drag);
  if (d) stDockFinish(d, true);
}
window.stDockCancel = stDockCancel;

function stDockPick(id) {
  const n = ST.nodes.find(n => n.id === id);
  stDockCancel();
  if (!n) return;
  if (n.small) stMini(n, false);
  if (n.mini) { n.mini = false; stRender(); }
  stMapNavigate(id);
}

function stDockIsClose(el) {
  return !!(el && ('dockClose' in (el.dataset || {}) || el.hasAttribute?.('data-dock-close')));
}
function stDockCatOf(el) {
  return el && el.dataset?.dockCat ? el.dataset.dockCat : null;
}
document.addEventListener('pointerdown', e => {
  if (!ST.overview) return;
  if (e.button === 1) { e.preventDefault(); e.stopImmediatePropagation(); stDockCancel(); return; }
  if (e.button !== 0) return;
  if (stDockIsClose(e.target.closest('[data-dock-close]'))) {
    e.stopPropagation();
    ST.overview.dock.ignoreClick = false;
    return;
  }
  if (e.target.closest('.st-dock-layer')) {
    e.preventDefault();
    e.stopImmediatePropagation();
    const catId = stDockCatOf(e.target.closest('[data-dock-cat]'));
    if (catId) {
      stDockGroupDragStart(ST.overview, catId, e);
      return;
    }
    const id = e.target.closest('[data-dock-pick]')?.dataset?.dockPick;
    const n = ST.nodes.find(n => n.id === id);
    if (n) stDockReorderStart(ST.overview, n, e);
    else ST.overview.dock.ignoreClick = false;
    return;
  }
  stDockCancel(); // Other navigation controls remain usable.
}, true);

document.addEventListener('pointermove', e => {
  const d = ST.overview;
  if (!d?.dock.reorder || d.dock.reorder.id !== e.pointerId) return;
  e.preventDefault();
  e.stopImmediatePropagation();
  stDockReorderMove(d, e);
}, true);

for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
  document.addEventListener(type, e => {
    const d = ST.overview;
    if (!d?.dock.reorder || d.dock.reorder.id !== e.pointerId) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    stDockReorderEnd(d, type !== 'pointerup');
  }, true);
}

document.addEventListener('click', e => {
  if (!ST.overview || !e.target.closest('.st-dock-layer')) return;
  e.preventDefault();
  e.stopImmediatePropagation();
  const close = e.target.closest('[data-dock-close]');
  if (stDockIsClose(close)) {
    const d = ST.overview, k = d.dock;
    const entry = k.bars.find(item => item.n.id === close.dataset.dockClose);
    if (!entry) return;
    stClose(entry.n);
    if (ST.nodes.includes(entry.n)) return;
    entry.bar.remove();
    k.bars = k.bars.filter(item => item !== entry);
    k.all = k.all.filter(n => n !== entry.n);
    if (!k.all.length) { stDockCancel(); return; }
    const group = stDockGroupId(entry.n);
    const peers = k.all.filter(n => stDockGroupId(n) === group);
    const block = k.catBlocks.get(group);
    if (block && !peers.length) {
      block.remove();
      k.catBlocks.delete(group);
    } else if (block) {
      const name = stGroupOf(peers[0])?.name || group;
      block.querySelector('em').textContent = peers.length;
      block.title = name + ' · ' + peers.length;
      block.setAttribute('aria-label', block.title);
      const badge = block.querySelector('.st-dock-cat-marks');
      if (badge) badge.textContent = peers.flatMap(stDockMarksOf).slice(0, 3).join('·');
      if (badge && !badge.textContent) badge.remove();
    }
    if (k.selectedId === entry.n.id) {
      const next = k.all.find(n => n.id === ST.focus) || peers[0] || k.all[0];
      k.selectedId = next.id;
      k.bars.find(item => item.n === next).bar.classList.add('st-dock-selected');
    }
    stDockOverviewLayout(d);
    k.layer.focus({ preventScroll: true });
    return;
  }
  if (ST.overview.dock.ignoreClick) { ST.overview.dock.ignoreClick = false; return; }
  const toggle = e.target.closest('.st-dock-scope');
  if (toggle) {
    const d = ST.overview, k = d.dock;
    if (k.reorder) return;
    k.showAll = !k.showAll;
    toggle.textContent = k.showAll ? L('分区域展示', 'Show by category') : L('全部展示', 'Show all');
    stDockHint(k);
    stDockOverviewLayout(d);
    return;
  }
  const catId = stDockCatOf(e.target.closest('[data-dock-cat]'));
  if (catId) { stDockExpandGroup(ST.overview, catId); return; }
  const id = e.target.closest('[data-dock-pick]')?.dataset?.dockPick;
  if (id) stDockPick(id);
}, true);

// Use the same grab and release as a stationary middle click.
function stOverviewToggle(id) {
  if (S.view !== 'stage' || ST.drag || ST.pan || ST.rz || ST.rightPan || ST.middlePan || ST.branchResize) return false;
  if (ST.overview) { stDockCancel(); return true; }
  const wins = stWins().filter(n => n.el && !n.el.hidden && !n.screenPin);
  const n = wins.find(n => n.id === id) || wins.find(n => n.id === ST.focus) || wins[0];
  if (!n || !stMiddleGrab(n, 0, 0, 40)) return false;
  stDockRelease(ST.drag);
  return true;
}
function stOverviewKey(e, id) {
  if (e.code !== 'KeyO' || !e.altKey || !e.shiftKey || e.ctrlKey || e.metaKey || e.isComposing || e.repeat) return;
  if (stOverviewToggle(id)) { e.preventDefault(); e.stopImmediatePropagation(); }
}
// Only reserve pinch on window title bars. Documents retain their own zoom gestures.
const stOverviewTitle = e => S.view === 'stage' && e.target.closest?.('#vStage .stwh');
document.addEventListener('gesturestart', e => { if (stOverviewTitle(e)) e.preventDefault(); }, {passive:false});
document.addEventListener('gesturechange', e => {
  const title = stOverviewTitle(e);
  if (!title || ST.overview) return;
  e.preventDefault();
  if (e.scale < 0.9) stOverviewToggle(title.closest('.stnode')?.dataset.nid);
}, {passive:false});
let stPinchAmount = 0, stPinchTime = 0;
document.addEventListener('wheel', e => {
  const title = stOverviewTitle(e);
  if (!e.ctrlKey || !title || ST.overview) return;
  e.preventDefault();
  if (e.timeStamp - stPinchTime > 200) stPinchAmount = 0;
  stPinchTime = e.timeStamp;
  stPinchAmount = Math.max(0, stPinchAmount + e.deltaY);
  if (stPinchAmount >= 12) { stPinchAmount = 0; stOverviewToggle(title.closest('.stnode')?.dataset.nid); }
}, {capture:true, passive:false});

document.addEventListener('keydown', e => {
  stOverviewKey(e);
  if (e.defaultPrevented) return;
  if (e.key === 'Escape' && (ST.overview || ST.drag?.dock)) { e.preventDefault(); e.stopImmediatePropagation(); stDockCancel(); return; }
  if (!ST.overview) return;
  if (e.target.closest?.('[data-dock-close]')) return;
  const cat = e.target.closest?.('[data-dock-cat]')?.dataset.dockCat;
  if (cat && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); e.stopImmediatePropagation(); stDockExpandGroup(ST.overview, cat); return; }
  const id = e.target.closest?.('[data-dock-pick]')?.dataset.dockPick;
  if (id && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); e.stopImmediatePropagation(); stDockPick(id); }
}, true);

document.addEventListener('wheel', e => {
  if (ST.overview && e.target.closest('#starena')) { e.preventDefault(); e.stopImmediatePropagation(); }
}, { capture: true, passive: false });

window.addEventListener('blur', () => { if (ST.overview) stDockReorderEnd(ST.overview, true); else stDockCancel(); });
window.addEventListener('resize', () => { if (ST.overview) stDockCancel(); });
