/* Completion banners are transient. Their records belong to the account and survive a closed window. */
if (window === window.top) window.pgaNotifications = (() => {
  const root = document.getElementById('notificationCenter');
  const bell = root.querySelector('#notificationBell'), panel = root.querySelector('#notificationPanel');
  const label = bell.querySelector('.notification-label'), runInline = bell.querySelector('.notification-running');
  const list = panel.querySelector('.notification-list'), clear = panel.querySelector('[data-clear]');
  const close = panel.querySelector('[data-close]');
  const runBadge = panel.querySelector('.notification-running-count'), unreadBadge = panel.querySelector('.notification-unread-count');
  const title = L('通知中心', 'Notification Center'), dismiss = L('清除通知', 'Clear notification');
  let database, channel, rows = [], running = [], runningSignature = '', revision = 0;

  const viewedUnread = new Set();

  function formatDur(ms) {
    if (typeof stDur === 'function') return stDur(ms);
    const t = Math.max(0, Math.floor(ms / 1000)), m = Math.floor(t / 60);
    return m >= 60 ? `${Math.floor(m / 60)}:${String(m % 60).padStart(2, '0')}:${String(t % 60).padStart(2, '0')}` : `${m}:${String(t % 60).padStart(2, '0')}`;
  }

  function runClocksHtml(tasks, showCount = false) {
    const count = showCount ? `<strong>${tasks.length}</strong> ` : '';
    return count + tasks.filter(t => Number.isFinite(t.at) && t.at > 0).slice(0, 2).map(t =>
      `<b class="st-run-time" data-runat="${t.at}" title="${esc(t.title)}">${formatDur(Date.now() - t.at)}</b>`).join(' ');
  }

  function syncBellRunning() {
    const hasRunning = running.length > 0;
    bell.classList.toggle('is-running', hasRunning);
    if (label) label.hidden = hasRunning;
    if (runInline) {
      runInline.hidden = !hasRunning;
      runInline.innerHTML = hasRunning ? L('运行中 ', 'Running ') + runClocksHtml(running, true) : '';
    }
  }

  function syncBellMeta() {
    const count = rows.filter(x => !x.read).length;
    const parts = [];
    if (running.length) parts.push(L(`运行中 ${running.length} 项`, `${running.length} running`));
    if (count) parts.push(L(`${count} 条未读通知`, `${count} unread`));
    const aria = parts.length ? `${title}（${parts.join(L('，', ', '))}）` : title;
    bell.setAttribute('aria-label', aria);
    bell.title = aria;
  }

  function openDB() {
    if (!database) database = new Promise((resolve, reject) => {
      const request = indexedDB.open('pga-notifications', 1);
      request.onupgradeneeded = () => {
        const history = request.result.createObjectStore('history', {keyPath:['uid','id']});
        history.createIndex('account', 'uid');
        history.createIndex('conversation', ['uid','key']);
      };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    }).catch(err => { database = null; throw err; });
    return database;
  }

  async function transaction(mode, work) {
    const db = await openDB();
    return new Promise((resolve, reject) => {
      const tx = db.transaction('history', mode);
      let result;
      tx.oncomplete = () => resolve(result);
      tx.onabort = () => reject(tx.error || new Error('Notification storage unavailable'));
      work(tx.objectStore('history'), value => { result = value; });
    });
  }

  function write(uid, event) {
    const at = Number(event.at) || Date.now(), key = event.key, run = event.runId || '';
    const id = run ? 'run:' + run : JSON.stringify([key, at]);
    return transaction('readwrite', (store, result) => {
      const request = store.index('conversation').getAll([uid, key]);
      request.onsuccess = () => {
        // The stage may see an iframe finish one poll before the corresponding live run arrives.
        const recent = request.result.filter(x => Math.abs(at - x.at) < 15000).sort((a,b) => Math.abs(a.at-at) - Math.abs(b.at-at));
        const start = Number(event.startedAt) || 0;
        const old = request.result.find(x => x.id === id || (run && x.run === run))
          || recent.find(x => {
            if (run ? (x.run || !x.stage) : (!event.stage || !x.run)) return false;
            // A previous answer in this same conversation can have arrived seconds ago.
            return start && x.start && Math.abs(start - x.start) < 1500 && Math.min(at,x.at) >= Math.max(start,x.start);
          });
        if (old?.removed) {
          if (run && !old.run) store.put({...old, run, start:start || old.start});
          return;
        }
        const richer = !old || (event.prio || 0) >= old.prio;
        const item = {uid, id:old?.id || id, key, run:run || old?.run || '',
          start:start || old?.start || 0, stage:!!(event.stage || old?.stage),
          at:run ? at : old?.at || at, project:event.project || old?.project || '',
          title:String((richer && event.title) || old?.title || L('任务完成','Task complete')).slice(0,160),
          text:String((richer && event.text) || old?.text || '').slice(0,300),
          prio:Math.max(old?.prio || 0, event.prio || 0), read:!!(old?.read || event.read)};
        store.put(item); result(item);
      };
    });
  }

  async function refresh() {
    const version = ++revision, uid = S.uid;
    if (!uid || root.hidden) return;
    try {
      const items = await transaction('readonly', (store, result) => {
        const request = store.index('account').getAll(uid);
        request.onsuccess = () => result(request.result);
      });
      if (version !== revision || uid !== S.uid) return;
      rows = items.filter(x => !x.removed).sort((a,b) => b.at-a.at);
      syncBellMeta();
      if (!panel.hidden) draw();
    } catch {
      if (!panel.hidden) list.textContent = L('无法读取通知记录', 'Notification history is unavailable');
    }
  }

  function listen() {
    if (!channel && window.BroadcastChannel) {
      channel = new BroadcastChannel('pga-notifications');
      channel.onmessage = e => { if (e.data === S.uid) void refresh(); };
    }
  }
  function changed(uid) {
    listen();
    channel?.postMessage(uid);
    if (uid === S.uid) void refresh();
  }

  async function update(items, remove) {
    if (!items.length) return;
    await transaction('readwrite', store => {
      for (const {uid,id} of items) {
        const request = store.get([uid,id]);
        request.onsuccess = () => {
          const item = request.result;
          if (!item || item.removed) return;
          // Keep the event identity so a delayed delivery cannot restore a cleared notification.
          store.put(remove ? {uid,id,key:item.key,run:item.run,start:item.start,stage:item.stage,at:item.at,removed:true} : {...item,read:true});
        };
      }
    });
    changed(items[0].uid);
  }

  function draw() {
    const date = new Date(), today = date.toDateString();
    date.setDate(date.getDate()-1);
    const yesterday = date.toDateString(), lang = EN ? 'en-GB' : 'zh-CN';
    const focused = document.activeElement?.closest?.('[data-notice-id], [data-running-key]');
    const newlyViewed = rows.filter(item => !item.read && !viewedUnread.has(item.id));
    for (const item of newlyViewed) viewedUnread.add(item.id);
    if (newlyViewed.length) void update(newlyViewed, false).catch(err => {
      for (const item of newlyViewed) viewedUnread.delete(item.id);
      toast(err.message);
    });
    let day = '', html = '';
    if (running.length) {
      html += `<section class="notification-running-group" aria-label="${esc(L('运行中任务', 'Running tasks'))}"><h3 class="notification-running-heading"><i class="notification-live-dot" aria-hidden="true"></i>${L('运行中', 'Running')}<span>${running.length}</span></h3>${running.map(t => {
        const clock = t.at > 0 ? `<b class="st-run-time" data-runat="${t.at}" title="${esc(t.title)}">${formatDur(Date.now() - t.at)}</b>` : '';
        return `<div class="notification-row running"><button type="button" class="notification-running-open" data-running-key="${esc(t.key)}"><span class="notification-head"><strong>${esc(t.title)}</strong>${clock}</span></button></div>`;
      }).join('')}</section>`;
    }
    let noticeHtml = '';
    for (const item of rows) {
      const when = new Date(item.at), group = when.toDateString();
      if (day !== group) {
        day = group;
        noticeHtml += '<h3>' + (day === today ? L('今天','Today') : day === yesterday ? L('昨天','Yesterday') : when.toLocaleDateString(lang)) + '</h3>';
      }
      noticeHtml += `<div class="notification-row${viewedUnread.has(item.id) ? ' unread' : ''}"><button type="button" class="notification-open" data-notice-id="${esc(item.id)}"><span class="notification-head"><strong>${esc(item.title)}</strong><time datetime="${when.toISOString()}">${when.toLocaleTimeString(lang,{hour:'2-digit',minute:'2-digit'})}</time></span>${item.text ? `<small>${esc(item.text)}</small>` : ''}</button><button type="button" class="notification-remove" data-notice-id="${esc(item.id)}" aria-label="${esc(dismiss+' · '+item.title)}"><svg aria-hidden="true" width="11" height="11" viewBox="0 0 12 12"><path d="M3 3l6 6m0-6-6 6" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round"/></svg></button></div>`;
    }
    if (!noticeHtml) {
      noticeHtml = running.length
        ? `<div class="notification-empty compact"><p>${L('暂无任务完成通知', 'No completion notifications yet')}</p></div>`
        : `<div class="notification-empty"><svg aria-hidden="true" width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M5 16c1.5-1.5 2-3.1 2-6a5 5 0 0 1 10 0c0 2.9.5 4.5 2 6l.6 1H4.4zM10 20a2.4 2.4 0 0 0 4 0"/></svg><p>${L('暂无任务完成通知', 'No completion notifications yet')}</p></div>`;
    }
    list.innerHTML = html + noticeHtml;
    clear.hidden = !rows.length;
    if (runBadge) {
      runBadge.hidden = !running.length;
      runBadge.textContent = running.length ? L(`运行中 ${running.length}`, `${running.length} running`) : '';
    }
    if (unreadBadge) {
      const unread = rows.filter(x => viewedUnread.has(x.id)).length;
      unreadBadge.hidden = !unread;
      const unreadText = unread > 99 ? '99+' : String(unread);
      unreadBadge.textContent = running.length ? L(`${unreadText} 未读`, `${unreadText} unread`) : unreadText;
    }
    if (focused) {
      let target;
      if (focused.dataset.noticeId) {
        target = [...list.querySelectorAll('.' + focused.className)].find(b => b.dataset.noticeId === focused.dataset.noticeId);
      } else if (focused.dataset.runningKey) {
        target = [...list.querySelectorAll('[data-running-key]')].find(b => b.dataset.runningKey === focused.dataset.runningKey);
      }
      (target || list.querySelector('button') || close).focus({preventScroll:true});
    }
  }

  function toggle(open, focusBell = false) {
    panel.hidden = !open;
    bell.setAttribute('aria-expanded', String(open));
    if (open) { draw(); void refresh(); close.focus({preventScroll:true}); }
    else {
      viewedUnread.clear();
      if (focusBell) bell.focus({preventScroll:true});
    }
  }

  syncBellMeta();
  close.setAttribute('aria-label',L('关闭通知中心','Close Notification Center'));
  bell.addEventListener('click', () => toggle(panel.hidden));
  close.addEventListener('click', () => toggle(false,true));
  clear.addEventListener('click', () => { update(rows,true).catch(err => toast(err.message)); close.focus(); });
  list.addEventListener('click', async e => {
    const runButton = e.target.closest('[data-running-key]');
    if (runButton) {
      toggle(false);
      if (S.view !== 'stage' && typeof show === 'function') show('stage');
      stOpen?.(runButton.dataset.runningKey);
      return;
    }
    const button = e.target.closest('[data-notice-id]'), item = rows.find(x => x.id === button?.dataset.noticeId);
    if (!item || item.uid !== S.uid) return;
    try {
      if (button.classList.contains('notification-remove')) await update([item],true);
      else if (await stOpenCompleted(item.key,item.project)) { toggle(false); }
    } catch (err) { toast(err.message); }
  });
  document.addEventListener('pointerdown', e => { if (!panel.hidden && !root.contains(e.target) && !bell.contains(e.target)) toggle(false); }, true);
  window.addEventListener('blur', () => setTimeout(() => { if (!panel.hidden && document.activeElement?.tagName === 'IFRAME') toggle(false); }, 0));
  document.addEventListener('keydown', e => { if (!panel.hidden && e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); toggle(false,true); } }, true);

  return {
    place(view) {
      if (root.hidden) return;
      const newChat = view === 'stage' && document.querySelector('#stbar > [data-st="new"]');
      if (newChat) newChat.after(bell);
      else root.prepend(bell);
    },
    start() {
      if (!S.uid || EMBED || window.PGA_NATIVE?.float) return;
      root.hidden = false;
      listen();
      void refresh();
    },
    async record(event) {
      const uid = S.uid;
      if (!uid || !event.key) return;
      try { const item = await write(uid,event); changed(uid); return item; }
      catch { /* A storage failure must not interrupt the completion banner. */ }
    },
    read(item) { if (item) return update([item],false).catch(() => {}); },
    // Native delivery is acknowledged only after each IndexedDB transaction commits.
    async receive(uid, events) {
      if (!uid || uid !== S.uid) return false;
      for (const event of events) await write(uid,event);
      changed(uid); return true;
    },
    setRunning(tasks = []) {
      const next = (Array.isArray(tasks) ? tasks : [])
        .filter(t => t && t.key)
        .map(t => ({
          key: String(t.key),
          title: String(t.title || '').trim() || L('运行中任务', 'Running task'),
          at: Number.isFinite(Number(t.at)) && Number(t.at) > 0 ? Number(t.at) : 0
        }));
      const sig = JSON.stringify(next.map(t => [t.key, t.title, t.at]));
      if (sig === runningSignature) return;
      runningSignature = sig;
      running = next;
      syncBellRunning();
      syncBellMeta();
      if (!panel.hidden) draw();
    },
    close() {
      if (!panel.hidden) toggle(false);
    }
  };
})();
