function stPinIcon(button, pinned) {
  if (!button.firstElementChild) button.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><g transform="rotate(35 12 12)"><path d="M8 3h8l-1 8 3 3v1H6v-1l3-3z"/><path d="M12 15v7"/></g></svg>';
  button.firstElementChild.setAttribute('fill', pinned ? 'currentColor' : 'none');
}
/* Keep the same DOM/iframe mounted. Fixed positioning is independent of scroll events,
   so trackpad, wheel, map navigation and right-drag all leave the pinned page still. */
function stPinToggle(n) {
  const arena = $('#starena'), el = n.el;
  if (!arena || !el) return;
  stReorderStop();
  const pdf = el.querySelector?.('iframe.reading-full-pdf');
  const options = pdf?.contentDocument?.querySelector('.reading-controls');
  if (options) options.open = false;
  if (n.screenPin) {
    const saved = n.screenPin, wins = stWins().filter(w => w !== n);
    let at = wins.findIndex(w => w.id === saved.next);
    if (at < 0) { const prev = wins.findIndex(w => w.id === saved.prev); at = prev < 0 ? Math.min(saved.index || 0, wins.length) : prev + 1; }
    wins.splice(at, 0, n); wins.forEach((w, i) => { w.ord = i; });
    delete n.screenPin;
    el.classList.remove('st-screen-pinned');
    ST.pinRestoring = true;
    try {
      stRender();
      if (pdf) stPDFReaderZoom(pdf, el.pdfReaderZoom || 1, true);
      else stShow(n.id);
    } finally { ST.pinRestoring = false; }
  } else {
    const wins = stWins(), index = wins.indexOf(n), r = el.getBoundingClientRect();
    ST.pinLayerCollapsed = false;
    n.screenPin = {x: 0, y: 2, width: r.width, index, prev: wins[index - 1]?.id, next: wins[index + 1]?.id};
    stRender();
  }
  stSave();
  if (typeof conversationSidebar !== "undefined" && conversationSidebar.visible()) conversationSidebar.draw();
}
function stHasPinnedLayer() {
  return stWins().some(n => n.screenPin && !n.small);
}
function stPinLayerToggle() {
  if (S.view !== 'stage' || !stHasPinnedLayer()) return;
  const hidingFocus = !ST.pinLayerCollapsed && document.activeElement?.closest('.st-screen-pinned');
  ST.pinLayerCollapsed = !ST.pinLayerCollapsed;
  stRender();
  if (hidingFocus) $('#st-pin-restore')?.focus({preventScroll:true});
  stScheduleFrameLoads(0);
}
function stPinKey(e, frame) {
  if ((!e.ctrlKey && !e.metaKey) || (e.ctrlKey && e.metaKey) || e.shiftKey || e.altKey || e.isComposing || e.keyCode === 229 || e.defaultPrevented) return;
  const key = e.key?.toLowerCase();
  let toggle;
  if (S.view === 'stage' && (key === 'p' || e.code === 'KeyP' || key === 'h' || e.code === 'KeyH') && stHasPinnedLayer()) {
    toggle = stPinLayerToggle;
  } else if (key === 'k' && S.view === 'stage') {
    const card = frame?.closest('.stnode') || e.target?.closest?.('.stnode') || document.activeElement?.closest('.stnode');
    const node = stWins().find(n => n.id === (card?.dataset.nid || ST.focus));
    if (node?.el && !node.el.hidden && !node.small) toggle = () => stPinToggle(node);
  } else if (key === 'k' && S.view === 'chats') {
    const pin = document.querySelector('#chead .reading-stage-pin');
    if (pin?.getClientRects().length) toggle = () => pin.click();
  }
  if (!toggle) return;
  e.preventDefault();
  e.stopImmediatePropagation();
  if (!e.repeat) toggle();
}
// AppKit must decide synchronously whether to consume the chord in a separate WebView.
function stPinShortcutSync(enabled) {
  if (!window.PGA_NATIVE?.stagePinShortcuts || ST.pinShortcutEnabled === enabled) return;
  if (fpBrowserPost('pinLayerShortcut', {enabled})) ST.pinShortcutEnabled = enabled;
}
// Keep category navigation reachable when the map shows only the selected category.
function stPinCategoryMenu(head, active) {
  const menu = head.querySelector('.st-window-menu');
  if (!menu) return;
  let label = menu.querySelector('.st-pin-category');
  if (!active) { if (label) { menu.ontoggle = null; label.remove(); } return; }
  if (!label) {
    label = document.createElement('label');
    label.className = 'st-pin-category';
    label.append(L('两侧显示', 'Side conversations'));
    const select = document.createElement('select');
    label.append(select);
    select.onchange = () => {
      const id = select.value || null;
      if (id !== ST.groupSolo) stGroupToggle(id || ST.groupSolo, true);
      menu.open = false;
      stSave();
    };
    menu.querySelector('.chat-action-panel').prepend(label);
    menu.ontoggle = () => { if (menu.open) stPinCategoryMenu(head, true); };
  }
  if (!menu.open) return;
  const select = label.querySelector('select');
  const groups = new Map();
  for (const w of stWins()) {
    const g = stGroupOf(w);
    if (g) groups.set(g.id, g.name);
  }
  for (const name of PJ.catalog?.names || []) groups.set('pj:' + name, name);
  const options = [['', L('全部分类', 'All categories')], ...groups];
  const signature = JSON.stringify(options);
  if (select.dataset.options !== signature) {
    select.replaceChildren(...options.map(([id, name]) => new Option(name, id)));
    select.dataset.options = signature;
  }
  select.value = ST.groupSolo || '';
}
function stPinApply() {
  const arena = $('#starena'); if (!arena) return;
  const hasPins = stHasPinnedLayer();
  stPinShortcutSync(S.view === 'stage' && hasPins);
  if (!hasPins) ST.pinLayerCollapsed = false;
  const folded = !!ST.pinLayerCollapsed;
  const label = folded ? L('显示固定窗口', 'Show pinned pages') : L('隐藏固定窗口', 'Hide pinned pages');
  let restore = $('#st-pin-restore');
  if (folded && !restore) {
    restore = document.createElement('button');
    restore.id = 'st-pin-restore';
    restore.type = 'button';
    restore.className = 'sm';
    restore.setAttribute('aria-keyshortcuts', 'Control+P Control+H');
    restore.onclick = stPinLayerToggle;
    arena.after(restore);
  }
  if (restore) {
    restore.hidden = !folded;
    const restoreLabel = L('显示固定窗口', 'Show pinned pages');
    if (restore.textContent !== restoreLabel) restore.textContent = restoreLabel;
    restore.title = restore.textContent + ' (Ctrl+P)';
  }
  for (const n of stWins()) {
    const el = n.el, head = el?.querySelector('.stwh'); if (!head) continue;
    if (!n.managerProject && !n.key?.startsWith('chat:pm-')) {
      let toggle = head.querySelector('[data-stw="pin-layer"]');
      if (!toggle) {
        toggle = document.createElement('button');
        toggle.type = 'button';
        toggle.className = 'stb';
        toggle.dataset.stw = 'pin-layer';
        toggle.setAttribute('aria-keyshortcuts', 'Control+P Control+H');
        head.prepend(toggle);
      }
      toggle.textContent = folded || !hasPins ? '▸' : '◂';
      toggle.disabled = !hasPins;
      toggle.title = (hasPins ? label : L('没有已固定的窗口', 'No pinned windows')) + ' (Ctrl+P)';
      toggle.setAttribute('aria-label', toggle.title);
      toggle.setAttribute('aria-expanded', String(hasPins && !folded));
    }
    stPinCategoryMenu(head, !!n.screenPin && !n.small && stPinConversation(n));
    if (n.screenPin && !n.small) el.hidden = folded || !stPinLayoutVisible(n);
    let button = head.querySelector('[data-stw="pin"]');
    if (!button) {
      button = document.createElement('button'); button.type = 'button'; button.className = 'stb st-screen-pin'; button.dataset.stw = 'pin';
      button.setAttribute('aria-keyshortcuts', 'Control+K');

      head.insertBefore(button, head.querySelector('[data-stw="min"]'));
    }
    stPinIcon(button, !!n.screenPin);
    button.title = (n.screenPin ? L('解除固定，随台面移动', 'Unpin to move with the canvas') : (stPinConversation(n) ? L('跨分类固定对话，旁边显示当前分类的对话', 'Keep chat pinned across categories') : stPinOnRight(n) ? L('固定到右侧', 'Pin to the right') : L('固定到左侧', 'Pin to the left'))) + ' (Ctrl+K)';
    button.setAttribute('aria-label', button.title);
    button.setAttribute('aria-pressed', String(!!n.screenPin));
    button.classList.toggle('on', !!n.screenPin);
    el.classList.toggle('st-screen-pinned', !!n.screenPin && !n.small);
  }
  stPinPlace(arena);
}
// A single chat or category manager reserves readable columns on either side. Keep the
// saved width intact so removing the pin restores the original canvas.
function stPinConversation(n) {
  return n.type === 'win' && stConversationWindow(n) && !n.readingKey && !n.readingSource;
}
function stPinLayoutVisible(n) {
  if (!n.screenPin || n.small) return false;
  return stPinConversation(n) || !stGroupHidden(n);
}
function stChatPinLayout(all, width) {
  if (ST.pinLayerCollapsed) return null;
  const pins = all.filter(n => n.screenPin && !n.small);
  if (pins.length !== 1 || !stPinConversation(pins[0])) return null;
  const node = pins[0], pin = node.screenPin, gutter = ST_GAP + ST_PADX;
  const sides = width >= 3 * ST_MINW + 2 * gutter ? 2 : 1;
  const limit = Math.max(ST_MINW, width - sides * (ST_MINW + gutter));
  const w = Math.min(width, pin.resizedWidth || Math.min(pin.width || ST_MINW, limit));
  let x = pin.moved ? Math.max(0, Math.min(pin.x, width - w)) : sides === 2 ? Math.floor((width - w) / 2) : 0;
  // A position saved on a wider display can strand two unusably narrow strips.
  const minSide = ST_MINW + gutter;
  if (width - w >= minSide && x < minSide && width - w - x < minSide) {
    x = x < (width - w) / 2 ? width - w - minSide : minSide;
  }
  const slots = [[ST_PADX, x - ST_GAP], [x + w + ST_GAP, width - ST_PADX]]
    .filter(([left, right]) => right - left >= ST_MINW);
  return {node, x, w, slots};
}
// Fold lines and collapsed category buttons belong to the row too. Pack them
// beside a page so crossing a category boundary does not interrupt the handoff.
function stPinColumns(units, slots) {
  const room = Math.min(...slots.map(([l, r]) => r - l));
  const minPage = Math.min(ST_MINW, room - ST_CATW - ST_GAP);
  const columns = [];
  let previous;
  for (const u of units) {
    const pages = u.kind === 'win' ? [u.win] : u.kind === 'stack' ? u.wins : [];
    const bar = u.kind === 'lines' || u.kind === 'cat';
    const folded = bar || (pages.length && pages.every(w => w.small));
    const open = pages.length && pages.every(w => !w.small && !w.fullscreen);
    const tail = (previous?.pinTailWidth || 0) + ST_GAP + u.w;
    if (folded && previous && tail + previous.pinMinWidth <= room) {
      (previous.pinTail ||= []).push(u);
      previous.pinTailWidth = tail;
      previous.w = Math.min(previous.w, room - tail);
      previous.pinWidth = previous.w + tail;
      u.pinCompanion = true;
    } else {
      columns.push(u);
      previous = null;
      if (!u.open || !(open || folded && u.w <= room)) continue;
      previous = u;
      u.w = Math.min(u.w, room);
      u.pinWidth = u.w;
      u.pinMinWidth = folded ? u.w : Math.min(u.w, minPage);
    }
    if (bar) {
      previous.pinBarVar ||= '--st-pin-bars-' + columns.length;
      u.pinBarStyle = ';translate:var(' + previous.pinBarVar + ', none)';
    }
  }
  return columns;
}
// At a mixed-category stop the left and right cards can belong to different
// layout pages. Restoring or focusing either card should preserve that pair.
function stPinScrollTarget(scroll, node) {
  const reveal = node && !node.screenPin;
  let closest;
  const consider = x => {
    if (closest == null || Math.abs(x - scroll) < Math.abs(closest - scroll)) closest = x;
  };
  if (ST.pinTrack) {
    const stride = ST.pinTrack.width / 2;
    for (const run of ST.pinTrack.runs) {
      let lo = 0, hi = Math.min(run.lastStep, Math.max(0, run.cards.length - 2));
      if (reveal) {
        const index = run.cards.findIndex(u => u.win === node || u.wins?.includes(node));
        if (index < 0) continue;
        lo = Math.max(lo, index - 1);
        hi = Math.min(hi, index);
      }
      const origin = run.cards[0].pinPageX;
      const step = Math.max(lo, Math.min(hi, Math.round((scroll - origin) / stride)));
      consider(origin + step * stride);
    }
  } else if (!reveal) {
    for (const u of ST.units) if (u.pinPageX != null) consider(u.pinPageX);
  }
  return closest ?? (reveal ? ST.pos.get(node.id)?.pinPageX : undefined);
}
// The side columns slide by one card per step. The crossing card also travels
// the width of the pin, easing in and out of that extra distance.
function stPinTrackPaint(arena) {
  const track = ST.pinTrack;
  if (!track) return;
  const scroll = arena.scrollLeft, stride = track.width / 2;
  for (const run of track.runs) {
    const cards = run.cards;
    const step = (scroll - cards[0].pinPageX) / stride;
    const phase = Math.max(run.firstStep, Math.min(run.lastStep, step));
    const i = Math.max(0, Math.min(cards.length - 1, Math.floor(phase) + 1));
    const t = phase - i + 1;
    const crossing = cards[i];
    const advance = crossing.pinWidth + ST_GAP;
    const eased = t * t * (3 - 2 * t);
    const x = track.right - advance * t - (track.right - track.edge - ST_GAP) * eased;
    // Outside this run, let it leave the screen together with the regular row.
    const overflow = (step - phase) * stride;
    const place = (u, left) => {
      const natural = u.x - scroll, painted = left - overflow;
      const shift = painted - natural;
      const visible = l => l + u.pinWidth >= 0 && l <= track.width;
      const value = Math.abs(shift) > .01 && (visible(natural) || visible(painted)) ? shift.toFixed(2) + 'px' : '';
      if (value !== (u.pinShift || '')) {
        u.pinShift = value;
        for (const el of u.pinElements) el.style.setProperty('--st-pin-travel', value);
        if (u.pinBarVar) track.bars.style.setProperty(u.pinBarVar, value);
      }
    };
    place(crossing, x);
    let end = track.edge - advance * t;
    for (let j = i - 1; j >= 0; j--) {
      end -= cards[j].pinWidth;
      place(cards[j], end);
      end -= ST_GAP;
    }
    let start = track.right + advance * (1 - t);
    for (let j = i + 1; j < cards.length; j++) {
      place(cards[j], start);
      start += cards[j].pinWidth + ST_GAP;
    }
  }
}
// A gesture may finish between two cards. Finish the handoff in the same
// scrolling row, independently of which project owns the windows around the pin.
function stPinSettle(arena) {
  if (!arena || ST.overview || ST.rz || ST.mapDrag || S.view !== 'stage') return;
  const current = arena.scrollLeft;
  let target;
  if (ST.pinTrack) {
    const stride = ST.pinTrack.width / 2;
    for (const run of ST.pinTrack.runs) {
      const origin = run.cards[0].pinPageX;
      const phase = (current - origin) / stride;
      if (phase < run.firstStep || phase > run.lastStep) continue;
      target = origin + Math.round(phase) * stride;
      break;
    }
  } else {
    // On a narrow canvas each open window has one readable position.
    for (const unit of ST.units) {
      if (unit.pinPageX == null || Math.abs(unit.pinPageX - current) > unit.pinWidth / 2 + ST_GAP) continue;
      if (target == null || Math.abs(unit.pinPageX - current) < Math.abs(target - current)) target = unit.pinPageX;
    }
  }
  if (target == null || Math.abs(current-target) < 1) return;
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) stScrollTo(target);
  else stNavigationStart(arena, target);
}
function stPinTrackLayout(layout, units, width) {
  const old = ST.pinTrack;
  ST.pinTrack = null;
  if (old) for (const u of old.units) {
    if (!u.pinShift) continue;
    for (const el of u.pinElements) el.style.removeProperty('--st-pin-travel');
    if (u.pinBarVar) old.bars.style.removeProperty(u.pinBarVar);
  }
  if (layout?.slots.length !== 2) return;
  const visible = units.filter(u => !u.hide && !u.pinCompanion);
  const runs = [], chats = [];
  let run;
  for (const u of visible) {
    if (u.pinPageX == null) { run = null; continue; }
    u.pinElements = [u, ...(u.pinTail || [])].flatMap(unit =>
      unit.kind === 'win' ? [unit.win.el] : unit.kind === 'stack' ? unit.wins.map(w => w.el) : []);
    if (!run) {
      run = {cards:[], firstStep:u === visible[0] ? -1 : 0};
      runs.push(run);
    }
    run.cards.push(u);
    chats.push(u);
    run.lastStep = u === visible.at(-1) ? run.cards.length - 1 : (u.pinPageX - run.cards[0].pinPageX) / (width / 2);
  }
  if (!chats.length) return;
  ST.pinTrack = {units:chats, runs, width, bars:$('#stbars'), edge:layout.slots[0][1], right:layout.slots[1][0]};
  stPinTrackPaint($('#starena'));
}
function stPinPlace(arena) {
  const pins = ST.pinLayerCollapsed ? [] : stWins().filter(n => n.screenPin && !n.small);
  const a = arena.getBoundingClientRect();
  arena.style.setProperty('--pdf-reader-top', (a.top + 2) + 'px');
  arena.style.setProperty('--pdf-reader-height', Math.max(1,arena.clientHeight - 4) + 'px');
  const chat = stChatPinLayout(pins, arena.clientWidth);
  let left = 0, right = arena.clientWidth;
  for (const n of pins) {
    const p = ST.pos?.get(n.id);
    const el = n.el, pin = n.screenPin;
    const w = chat?.w ?? Math.min(pin.resizedWidth || pin.width || n.bw || ST_MINW, arena.clientWidth / pins.length);
    const dockRight = stPinOnRight(n);
    const dockX = dockRight ? right - w : left;
    if (dockRight) right -= w; else left += w;
    // A filtered document retains its dock slot so neighboring pins never jump.
    if (!p || p.tab) continue;
    const h = Math.min(p.h, arena.clientHeight);
    const x = chat?.x ?? Math.max(0, Math.min(pin.moved ? pin.x : dockX, arena.clientWidth - w));
    const y = Math.max(0, Math.min(pin.moved ? pin.y : 2, arena.clientHeight - h));
    p.w = w;
    el.style.setProperty('--screen-pin-x', a.left + x + 'px');
    el.style.setProperty('--screen-pin-y', a.top + y + 'px');
    el.style.setProperty('--screen-pin-w', w + 'px');
    el.style.setProperty('--screen-pin-h', h + 'px');
  }
  const [start, end] = stPinViewport(null, arena);
  arena.style.setProperty('--pdf-reader-room', end - start + 'px');
  arena.style.setProperty('--pdf-reader-center', a.left + (start + end) / 2 + 'px');
}
function stPinOnRight(n) {
  return n.el?.classList.contains?.('st-pdf-reader') || readingPDFSource(n.file?.path || n.readingSource || '');
}
function stPinMove(n, dx, dy) {
  const arena = $('#starena'), a = arena.getBoundingClientRect(), r = n.el.getBoundingClientRect();
  const x = Math.max(0, Math.min(r.left - a.left + dx, arena.clientWidth - r.width));
  const y = Math.max(0, Math.min(r.top - a.top + dy, arena.clientHeight - r.height));
  if (x === r.left - a.left && y === r.top - a.top) return false;
  Object.assign(n.screenPin, {x, y, moved:true});
  if (stPinConversation(n)) stRender(); else stPinPlace(arena);
  return true;
}
let stPinWheelSave;
function stPinWheel(e, frame) {
  if (!e.ctrlKey || e.metaKey || e.altKey || S.view !== 'stage') return;
  const el = frame?.closest('.st-screen-pinned') || e.target.closest?.('.st-screen-pinned');
  const n = el && ST.nodes.find(node => node.el === el && node.screenPin);
  if (!n) return;
  e.preventDefault(); e.stopImmediatePropagation();
  const scale = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? $('#starena').clientWidth : 1;
  const dx = (Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY) * scale;
  if (stPinConversation(n)) { stEdgeWheel(dx, 0, true); return; }
  if (stPinMove(n, dx, 0)) {
    clearTimeout(stPinWheelSave);
    stPinWheelSave = setTimeout(stSave, 120);
  }
}
function stPinDrag(n, e, handle) {
  let lastX = e.screenX, lastY = e.screenY, moved = false;
  function move(event) {
    if (event.pointerId !== e.pointerId || !n.screenPin) return;
    const dx = event.screenX - lastX, dy = event.screenY - lastY;
    if (!moved && Math.hypot(dx, dy) < 4) return;
    moved = stPinMove(n, dx, dy) || moved;
    lastX = event.screenX; lastY = event.screenY;
  }
  function end(event) {
    if (event.pointerId !== e.pointerId) return;
    handle.removeEventListener('pointermove', move);
    for (const type of ['pointerup','pointercancel','lostpointercapture']) handle.removeEventListener(type, end);
    if (moved) stSave();
  }
  handle.setPointerCapture(e.pointerId);
  handle.addEventListener('pointermove', move);
  for (const type of ['pointerup','pointercancel','lostpointercapture']) handle.addEventListener(type, end);
}
// Navigate other pages into the largest unpinned portion of the arena when possible.
function stPinViewport(n, arena) {
  let ranges = [[0, arena.clientWidth]];
  const a = arena.getBoundingClientRect();
  for (const w of stWins()) {
    if (w === n || !w.screenPin || w.small || !w.el || w.el.hidden) continue;
    const r = w.el.getBoundingClientRect(), left = r.left - a.left, right = r.right - a.left;
    ranges = ranges.flatMap(([l, h]) => right <= l || left >= h ? [[l, h]] : [[l, Math.max(l, left)], [Math.min(h, right), h]]).filter(([l, h]) => h > l);
  }
  const best = ranges.sort((a, b) => (b[1] - b[0]) - (a[1] - a[0]))[0];
  return best && best[1] - best[0] >= Math.min(ST_SMALL, ST.pos?.get(n?.id)?.w || ST_SMALL) ? best : [0, arena.clientWidth];
}
window.addEventListener('resize', () => requestAnimationFrame(stPinApply));
window.addEventListener('pagehide', () => stPinShortcutSync(false));
window.addEventListener('pageshow', () => stPinApply());
