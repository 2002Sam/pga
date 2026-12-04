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
  stPinApply();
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
    if (n.screenPin && !n.small) el.hidden = folded;
    let button = head.querySelector('[data-stw="pin"]');
    if (!button) {
      button = document.createElement('button'); button.type = 'button'; button.className = 'stb st-screen-pin'; button.dataset.stw = 'pin';
      button.setAttribute('aria-keyshortcuts', 'Control+K');

      head.insertBefore(button, head.querySelector('[data-stw="min"]'));
    }
    stPinIcon(button, !!n.screenPin);
    button.title = (n.screenPin ? L('解除固定，随台面移动', 'Unpin to move with the canvas') : (stPinOnRight(n) ? L('固定到右侧', 'Pin to the right') : L('固定到左侧', 'Pin to the left'))) + ' (Ctrl+K)';
    button.setAttribute('aria-label', button.title);
    button.setAttribute('aria-pressed', String(!!n.screenPin));
    button.classList.toggle('on', !!n.screenPin);
    el.classList.toggle('st-screen-pinned', !!n.screenPin && !n.small);
  }
  stPinPlace(arena);
}
function stPinPlace(arena) {
  const pins = ST.pinLayerCollapsed ? [] : stWins().filter(n => n.screenPin && !n.small);
  const a = arena.getBoundingClientRect();
  arena.style.setProperty('--pdf-reader-top', (a.top + 2) + 'px');
  arena.style.setProperty('--pdf-reader-height', Math.max(1,arena.clientHeight - 4) + 'px');
  let left = 0, right = arena.clientWidth;
  for (const n of pins) {
    const p = ST.pos?.get(n.id); if (!p || p.tab) continue;
    const el = n.el, pin = n.screenPin;
    const w = Math.min(pin.resizedWidth || pin.width || n.bw || ST_MINW, arena.clientWidth / pins.length);
    const h = Math.min(p.h, arena.clientHeight);
    const dockRight = stPinOnRight(n);
    const dockX = dockRight ? right - w : left;
    if (dockRight) right -= w; else left += w;
    const x = Math.max(0, Math.min(pin.moved ? pin.x : dockX, arena.clientWidth - w));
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
  stPinPlace(arena);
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
