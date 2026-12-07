// One preview per document. Delay loading until the pointer settles on a conversation.
window.historyPreview = (() => {
  let current, panel, openTimer, closeTimer;
  function close() {
    clearTimeout(openTimer); clearTimeout(closeTimer);
    current?.controller.abort();
    current = null;
    panel?.remove(); panel = null;
  }
  function later() { clearTimeout(closeTimer); closeTimer = setTimeout(close, 200); }
  async function render(state) {
    if (current !== state) return;
    openTimer = null;
    if (!state.anchor.isConnected) { close(); return; }
    const {anchor, key, options} = state;
    if (!panel) {
      panel = document.createElement('aside');
      panel.className = 'history-hover';
      panel.addEventListener('pointerenter', () => clearTimeout(closeTimer));
      panel.addEventListener('pointerleave', later);
    }
    document.body.appendChild(panel);
    const rect = anchor.getBoundingClientRect();
    panel.style.left = Math.max(4, Math.min(options.x ?? rect.left, innerWidth - panel.offsetWidth - 4)) + 'px';
    if (rect.top > innerHeight / 2) panel.style.bottom = innerHeight - rect.top + 'px';
    else panel.style.top = rect.bottom + 'px';
    const heading = document.createElement('strong'), body = document.createElement('div');
    heading.textContent = options.title;
    panel.replaceChildren(heading, body);
    body.textContent = L('正在读取…', 'Loading…');
    function appendTurn(t, urls) {
      const el = document.createElement('section');
      el.className = t.role === 'user' ? 'mine' : '';
      el.textContent = t.text || t.error || '';
      for (const url of urls) {
        const img = document.createElement('img');
        img.loading = 'lazy'; img.alt = L('上传的图片', 'Uploaded image');
        img.onerror = () => img.replaceWith(L('原图不可用', 'Original image unavailable'));
        img.src = url; el.appendChild(img);
      }
      if (t.missing_images) el.append(document.createElement('br'), L('这条记录未保留原图', 'Original image unavailable'));
      body.appendChild(el);
    }
    try {
      const imported = /^(c|imp):/.test(key);
      const path = imported ? 'imported/' + encodeURIComponent(key.slice(key.indexOf(':')+1)) : 'chats/' + encodeURIComponent(key);
      const uid = S.uid;
      const data = await api('/v1/users/' + uid + '/' + path, {signal:state.controller.signal});
      if (current !== state || S.uid !== uid) return;
      const turns = [...(data.context || []), ...(data.turns || [])].filter(t => t.role !== 'aside');
      body.replaceChildren();
      for (const t of turns) {
        const urls = t.manager_pictures?.length ? t.manager_pictures.map(pic => pic.url) : t.question_images || (imported && t.role === 'user' && data.session
          ? (t.images || []).map(ref => imgUrl({session:data.session,kind:data.source},ref)) : []);
        appendTurn(t, urls);
      }
      if (!turns.length) body.textContent = data.excerpt || L('暂无历史消息', 'No saved messages');
    } catch {
      if (current === state) body.textContent = L('无法读取这段会话', 'Could not load this conversation');
    }
  }
  function show(anchor, key, options) {
    clearTimeout(closeTimer);
    if (current?.anchor === anchor && current.key === key) return;
    close();
    current = {anchor,key,options,controller:new AbortController()};
    openTimer = setTimeout(render, 260, current);
  }
  const rows = '[data-ritem], [data-running-key]';
  document.addEventListener('pointerover', e => {
    const row = e.target.closest?.(rows);
    if (!row || e.buttons || e.pointerType === 'touch' || e.target.closest('button[data-rk]')) return;
    if (row === current?.anchor) { clearTimeout(closeTimer); return; }
    show(row, row.dataset.ritem || row.dataset.runningKey, {
      title: row.querySelector('strong, b:not(.st-run-time)')?.textContent || row.textContent
    });
  });
  document.addEventListener('pointerout', e => {
    if (current?.anchor.contains(e.target) && !current.anchor.contains(e.relatedTarget)) {
      if (openTimer) close();
      later();
    }
  });
  document.addEventListener('pointerdown', e => { if (!panel?.contains(e.target)) close(); }, true);
  document.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
  window.addEventListener('blur', () => close());
  return {show,closeFor(anchor) { if (current?.anchor === anchor) close(); }};
})();

// Paint outside the source iframe so a thumbnail can sit beside the manager.
window.answerPreview = (() => {
  const original = document.getElementById('answerPreview');
  const template = original.cloneNode(true);
  const windows = new Set();
  let serial = 0, hoverTimer, hovered, pointer;
  function samePreviewRow(a, b) {
    return a === b || (!!a?.dataset?.pdrow && a.dataset.pdrow === b?.dataset?.pdrow && a.ownerDocument === b?.ownerDocument);
  }
  function surface() {
    let host = window;
    try { while (host.parent !== host && host.parent.answerPreview) host = host.parent; } catch {}
    return host.answerPreview;
  }
  function createPane(pane) {
    const body = pane.querySelector('.md');
    let owner = null, dismissTimer, displayedText;
    const form = pane.querySelector('.preview-reply'), input = form.querySelector('input'), submitButton = form.querySelector('button');
    const drafts = new Map(), pending = new Set(), uncertainSteers = new Map();
    const imageDrafts = new Map();
    const tray = pane.querySelector('.preview-images');
    let key, activeRun = null;
    function syncReplyState() {
      form.hidden = !key;
      const attachments = imageDrafts.get(key) || [];
      input.required = !attachments.length;
      if (tray) {
        tray.hidden = !attachments.length;
        if (tray._attachments !== attachments && (attachments.length || tray.childElementCount)) {
          tray._attachments = attachments;
          tray.replaceChildren();
          for (const attachment of attachments) {
            const remove = document.createElement('button');
            remove.type = 'button';
            remove.title = L('移除图片', 'Remove image') + ' · ' + attachment.file.name;
            remove.setAttribute('aria-label', remove.title);
            const thumbnail = document.createElement('img');
            thumbnail.src = attachment.url;
            thumbnail.alt = '';
            remove.append(thumbnail, ' ×');
            remove.onclick = () => {
              if (pending.has(key)) return;
              URL.revokeObjectURL(attachment.url);
              imageDrafts.set(key, attachments.filter(item => item !== attachment));
              syncReplyState();
            };
            tray.append(remove);
          }
        }
      }
      const uncertain = key && uncertainSteers.get(key);
      const verifying = !!(uncertain && uncertain.uid === S.uid && uncertain.text === input.value.trim());
      pane.toggleAttribute('data-running', !!activeRun);
      pane.toggleAttribute('data-steer-uncertain', verifying);
      input.placeholder = input.ariaLabel = activeRun
        ? L('补充指令到当前任务…', 'Add instruction to this task…')
        : L('继续此会话…', 'Continue this conversation…');
      const busy = pending.has(key);
      submitButton.textContent = busy ? L('发送中…', 'Sending…') : verifying ? L('核实送达', 'Check delivery') : L('发送', 'Send');
      submitButton.disabled = busy;
    }
    syncReplyState();
    function findLiveRuns(rows, uid, target, taskId) {
      const prefix = uid + ':';
      const scoped = (Array.isArray(rows) ? rows : []).filter(r =>
        r.tags?.conversation?.startsWith(prefix)
        && (taskId ? r.tags.manager_task_id === taskId : r.tags.conversation === prefix + target));
      return {running: scoped.filter(r => r.running), finished: scoped.filter(r => !r.running)};
    }
    function newSteerId() {
      const c = globalThis.crypto;
      if (typeof c?.randomUUID === 'function') return c.randomUUID();
      if (typeof c?.getRandomValues === 'function') return Array.from(c.getRandomValues(new Uint32Array(4))).join('-');
      return Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
    }
    function clearDraft(target, value) {
      if (!drafts.has(target) || drafts.get(target) === value) {
        drafts.delete(target);
        if (key === target && input.value === value) input.value = '';
      }
    }
    async function deliverSteer(uid, target, value, receipt) {
      uncertainSteers.set(target, receipt);
      try {
        const result = await api(`/v1/users/${uid}/agents/live/${encodeURIComponent(receipt.runId)}/steer`, {
          body: {conversation: receipt.thread, message_id: receipt.messageId, text: receipt.text}
        });
        if (result.status === 'accepted') {
          uncertainSteers.delete(target);
          clearDraft(target, value);
          toast(L('已插入正在执行的任务', 'Inserted into the running task'));
          owner?.ownerDocument?.defaultView?.pdRefreshActivity?.();
        } else if (result.status === 'rejected') {
          uncertainSteers.delete(target);
          toast(result.error || L('未送达。任务可能已结束，或当前连接不支持补充指令。', 'Undelivered. The task may have ended or this connection cannot accept input.'));
          owner?.ownerDocument?.defaultView?.pdRefreshActivity?.();
        } else {
          toast(result?.error || L('送达尚未确认，可再次点击核实，不会重复发送', 'Delivery unconfirmed. Submit again to check without duplicating'));
        }
      } catch {
        toast(L('送达尚未确认，可再次点击核实，不会重复发送', 'Delivery unconfirmed. Submit again to check without duplicating'));
      }
    }
    input.onpaste = e => {
      if (!key || activeRun) return;
      const clipboard = e.clipboardData;
      let files = Array.from(clipboard?.files || []).filter(file => file.type.startsWith('image/'));
      if (!files.length) files = Array.from(clipboard?.items || [])
        .filter(item => item.kind === 'file' && item.type.startsWith('image/'))
        .map(item => item.getAsFile()).filter(Boolean);
      if (!files.length) return;
      e.preventDefault();
      if (pending.has(key)) return;
      const attachments = [...(imageDrafts.get(key) || [])];
      for (const file of files) {
        if (attachments.length >= 6) { toast(L('最多添加 6 张图片', 'Attach up to 6 images')); break; }
        if (file.size > 20e6) { toast(L('图片超过 20 MB', 'Image exceeds 20 MB')); continue; }
        attachments.push({file, url:URL.createObjectURL(file)});
      }
      imageDrafts.set(key, attachments);
      syncReplyState();
    };
    let typingUntil = 0, paintTimer, queuedAnswer;
    function cancelQueuedAnswer() {
      clearTimeout(paintTimer);
      paintTimer = null;
      queuedAnswer = null;
    }
    function flushQueuedAnswer() {
      paintTimer = null;
      if (!queuedAnswer) return;
      const wait = Math.max(typingUntil - Date.now(), globalThis.liveInputDelay?.() || 0);
      if (wait > 0) {
        paintTimer = setTimeout(flushQueuedAnswer, wait);
        return;
      }
      paintAnswer(queuedAnswer);
      queuedAnswer = null;
    }
    input.oninput = () => {
      if (!key) return;
      typingUntil = Date.now() + 220;
      const host = liveInputHost();
      host.pgaTypingUntil = Math.max(host.pgaTypingUntil || 0, typingUntil);
      drafts.set(key, input.value);
      const uncertain = uncertainSteers.get(key);
      if (uncertain && uncertain.text !== input.value.trim()) {
        uncertainSteers.delete(key);
        syncReplyState();
      }
    };
    form.onsubmit = async e => {
      e.preventDefault();
      const uid = S.uid, target = key, value = input.value, text = value.trim(), run = activeRun;
      const attachments = imageDrafts.get(target) || [];
      if (!target || (!text && !attachments.length) || pending.has(target)) return;
      if (run && attachments.length) {
        toast(L('图片草稿已保留，任务结束后可发送', 'Images kept for sending after the task finishes'));
        return;
      }
      const focused = form.contains(document.activeElement);
      let accepted = false, pollTimer, finished = false;
      function acceptReply() {
        if (accepted) return;
        accepted = true;
        for (const item of attachments) URL.revokeObjectURL(item.url);
        imageDrafts.delete(target);
        clearDraft(target, value);
        pending.delete(target);
        syncReplyState();
        toast(L('已发送到原会话', 'Sent to the conversation'));
      }
      pending.add(target);
      syncReplyState();
      try {
        const uncertain = uncertainSteers.get(target);
        if (uncertain && uncertain.uid === uid && uncertain.text === text) {
          await deliverSteer(uid, target, value, uncertain);
          return;
        }
        if (run) {
          const rows = await api('/v1/agents/live');
          if (uid !== S.uid) return;
          const {running, finished} = findLiveRuns(rows, uid, target, run.taskId);
          if (running.length === 1 && running[0].can_steer && !running[0].stopping) {
            const liveRun = running[0];
            const thread = liveRun.tags.conversation.slice(uid.length + 1);
            await deliverSteer(uid, target, value, {uid, runId: liveRun.id, thread, messageId: newSteerId(), text});
            return;
          }
          if (running.length) {
            toast(running.length === 1 && running[0].stopping
              ? L('这项任务正在停止，暂时无法补充指令', 'This task is stopping and cannot accept instructions')
              : running.length === 1 && running[0].phase === 'queued'
                ? L('任务正在排队，开始执行后再补充指令', 'The task is queued; add instructions once it starts running')
                : L('当前连接暂不支持运行中补充指令，草稿已保留，任务完成后可直接发送', 'This connection cannot accept mid-turn instructions yet; draft kept to send when it finishes'));
            return;
          }
          owner?.ownerDocument?.defaultView?.pdRefreshActivity?.();
          toast(finished.length
            ? L('任务刚刚结束，请稍候或再次发送以继续会话', 'The task just finished; send again to continue the conversation')
            : L('任务尚未开始执行，请稍后再补充指令', 'The task has not started running yet; try again in a moment'));
          return;
        }
        const managerChoice = owner?.closest('#pmdoc') ? owner.ownerDocument.defaultView.pdWorkerChoice?.() : null;
        const images = await Promise.all(attachments.map(({file}) => new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve({name:file.name || 'pasted.png', data:reader.result});
          reader.onerror = () => reject(new Error(L('读取图片失败', 'Could not read image')));
          reader.readAsDataURL(file);
        })));
        const requestId = newSteerId();
        async function checkDelivery() {
          try {
            const rows = await api('/v1/agents/live');
            if (!finished && rows.some(r => r.tags?.preview_request_id === requestId
                && r.tags.conversation === uid + ':' + target.slice(0, 80))) acceptReply();
          } catch {}
          if (!finished && !accepted) pollTimer = setTimeout(checkDelivery, 2000);
        }
        pollTimer = setTimeout(checkDelivery, 2000);
        const result = await api(`/v1/users/${uid}/agents/ask`, {body:{conversation:target, history_from:target, preview_request_id:requestId,
          text:text || L('请查看图片', 'Please review the image'), ...(images.length ? {images} : {}), ...managerChoice}});
        if (result.error) throw new Error(result.error);
        acceptReply();
      } catch (err) { toast(err.message); }
      finally {
        finished = true;
        clearTimeout(pollTimer);
        if (!accepted) pending.delete(target);
        syncReplyState();
        if (focused && !pane.hidden && !form.hidden && key === target) input.focus?.();
      }
    };
    function place(anchor) {
      let source = anchor.ownerDocument.defaultView;
      const rect = anchor.getBoundingClientRect();
      let leftEdge, right, sourceCard, rowHeight = rect.height, middle = rect.top + rect.height / 2;
      while (source !== window && source.frameElement) {
        const frame = source.frameElement, bounds = frame.getBoundingClientRect();
        const scale = bounds.height / (frame.offsetHeight || 1);
        middle = bounds.top + (frame.clientTop + middle) * scale;
        rowHeight *= scale;
        if (frame.ownerDocument === document) sourceCard = frame.closest('.stnode');
        if (right === undefined) {
          const host = (frame.closest('.stnode, #managerPanel') || frame).getBoundingClientRect();
          leftEdge = host.left;
          right = host.right;
        } else {
          const scaleX = bounds.width / (frame.offsetWidth || 1);
          leftEdge = bounds.left + (frame.clientLeft + leftEdge) * scaleX;
          right = bounds.left + (frame.clientLeft + right) * scaleX;
        }
        source = frame.ownerDocument.defaultView;
      }
      const beside = right !== undefined;
      document.documentElement.classList.toggle('answer-docked', !beside);
      pane.classList.toggle('beside', beside);
      if (beside) {
        const margin = 6, gap = 8;
        let lo = margin, hi = innerWidth - margin;
        const fixed = sourceCard && window.ST?.chatPinLayoutKey && document.querySelector('#stnodes > .st-screen-pinned:not([hidden])');
        if (fixed && fixed !== sourceCard) {
          const pin = fixed.getBoundingClientRect();
          // Stay on the source window's side of the fixed conversation.
          const before = pin.left - gap - lo, after = hi - pin.right - gap;
          const onLeft = leftEdge + right < pin.left + pin.right;
          const useLeft = Math.min(before, after) < 180 ? before > after : onLeft;
          if (useLeft) hi = Math.max(lo, Math.min(hi, pin.left - gap));
          else lo = Math.min(hi, Math.max(lo, pin.right + gap));
        }
        const rightStart = Math.max(lo, right + gap);
        const leftEnd = Math.min(hi, leftEdge - gap);
        const rightSpace = hi - rightStart;
        const leftSpace = leftEnd - lo;
        const useLeft = rightSpace < 180 && leftSpace > rightSpace;
        const space = useLeft ? leftSpace : rightSpace;
        // When neither side fits, keep a floating card inside the viewport.
        const width = Math.min(440, space >= 180 ? space : hi - lo);
        const left = Math.max(lo, Math.min(useLeft ? leftEnd - width : rightStart, hi - width));
        pane.style.left = left + 'px';
        pane.style.width = width + 'px';
        const height = pane.offsetHeight;
        let top = middle - height / 2;
        if (fixed && fixed !== sourceCard && left < right && left + width > leftEdge) {
          // If the outer edge has no room, keep the hovered question accessible.
          const below = middle + rowHeight / 2 + gap;
          top = below + height <= innerHeight - margin ? below : middle - rowHeight / 2 - gap - height;
        }
        pane.style.top = Math.max(4, Math.min(top, innerHeight - height - 4)) + 'px';
      } else {
        pane.style.left = pane.style.top = pane.style.width = '';
      }
    }
    let previewState;
    function paintAnswer(content) {
      body.classList.toggle('md', !content.run);
      body.classList.toggle('ct', !content.run);
      body.classList.toggle('preview-progress', !!content.run);
      if (content.run) {
        const id = 'managerPreviewWork' + (pane.dataset?.windowId || '');
        let box = body.firstElementChild;
        if (!box || box.id !== id || previewState?.run.id !== content.run.id) {
          previewState = {preview:true};
          box = document.createElement('div');
          box.id = id;
          body.replaceChildren(box);
        }
        previewState.run = content.run;
        paintLiveCard(previewState, id, box);
      } else {
        previewState = null;
        body.innerHTML = md(content.text || '');
      }
      displayedText = content.text;
    }
    function display(anchor, content, refreshing = false) {
      if (!anchor?.isConnected || (pinned && !samePreviewRow(owner, anchor))) return;
      if (!refreshing) { clearTimeout(dismissTimer); dismissTimer = null; }
      if (samePreviewRow(owner, anchor) && !pane.hidden) {
        owner = anchor;
        const previousKey = key;
        if (content.key && content.key !== key) {
          if (document.activeElement === input && input.value) {
            drafts.set(content.key, input.value);
            drafts.delete(previousKey);
          } else if (!drafts.has(content.key) && drafts.has(previousKey)) {
            drafts.set(content.key, drafts.get(previousKey));
            drafts.delete(previousKey);
          }
          key = content.key;
        }
        const runChanged = !!activeRun !== !!content.run;
        activeRun = content.run || null;
        if (previousKey !== key || runChanged) syncReplyState();
        const timing = pane.querySelector('.answer-timing');
        if (timing.textContent !== (content.time || '')) timing.textContent = content.time || '';
        if (timing.hidden !== !content.time) timing.hidden = !content.time;
        if (!content.src && (content.run || previewState || content.text !== displayedText)) {
          const wait = Math.max(typingUntil - Date.now(), globalThis.liveInputDelay?.() || 0);
          if (wait > 0) {
            queuedAnswer = content;
            if (paintTimer == null) paintTimer = setTimeout(flushQueuedAnswer, wait);
          } else {
            cancelQueuedAnswer();
            paintAnswer(content);
          }
        } else if (queuedAnswer) cancelQueuedAnswer();
        return;
      }
      if (document.activeElement === input && key !== content.key && (input.value || imageDrafts.get(key)?.length)) return;
      cancelQueuedAnswer();
      typingUntil = 0;
      displayedText = content.text;
      owner = anchor;
      key = content.key;
      activeRun = content.run || null;
      input.value = drafts.get(key) || '';
      syncReplyState();
      pane.querySelector('header span').textContent = content.src ? L('图片预览', 'Image preview') : L('回答预览', 'Answer preview');
      pane.toggleAttribute('data-short-question', Array.from(content.title || '').length < 100);
      pane.querySelector('strong').textContent = content.title || L('模型回答', 'Model answer');
      const timing = pane.querySelector('.answer-timing');
      timing.textContent = content.time || '';
      timing.hidden = !content.time;
      pane.classList.toggle('picture', !!content.src);
      if (content.src) {
        paintAnswer({});
        const image = document.createElement('img');
        image.alt = content.title; image.src = content.src;
        body.replaceChildren(image);
      } else paintAnswer(content);
      pane.hidden = false;
      place(anchor);
      body.scrollTop = 0;
    }
    function trackPointer(target, nextAnchor) {
      if (!owner || pinned) return;
      // Allow the pointer to cross the small gap between the iframe and its preview.
      if (pending.has(key) || form.contains(document.activeElement) || nextAnchor || owner.contains(target) || pane.contains(target)) {
        clearTimeout(dismissTimer); dismissTimer = null;
      } else if (!dismissTimer) dismissTimer = setTimeout(hide, 80);
    }
    function hide() {
      clearTimeout(dismissTimer);
      if (pane.hidden) return false;
      cancelQueuedAnswer();
      typingUntil = 0;
      if (pinned) {
        windows.delete(controller);
        pane.remove();
        for (const files of imageDrafts.values()) for (const item of files) URL.revokeObjectURL(item.url);
      }
      owner = null;
      activeRun = null;
      pane.hidden = true;
      pane.removeAttribute('data-running');
      pane.removeAttribute('data-steer-uncertain');
      if (!pinned) document.documentElement.classList.remove('answer-docked');
      body.replaceChildren();
      return true;
    }
    let pinned = false;
    const pinButton = pane.querySelector('.preview-pin');
    function move(x, y) {
      pane.style.left = Math.max(0, Math.min(x, innerWidth - pane.offsetWidth)) + 'px';
      pane.style.top = Math.max(0, Math.min(y, innerHeight - pane.offsetHeight)) + 'px';
    }
    pinButton.onclick = () => {
      if (pinned) { hide(); return; }
      const rect = pane.getBoundingClientRect();
      pinned = true;
      clearTimeout(dismissTimer);
      pane.removeAttribute('id');
      pane.dataset.windowId = ++serial;
      const label = pane.querySelector('header span');
      label.id = 'pinnedPreviewLabel' + serial;
      pane.setAttribute('aria-labelledby', label.id);
      pane.classList.add('pinned-preview', 'beside');
      document.documentElement.classList.remove('answer-docked');
      pane.style.width = Math.min(rect.width, innerWidth, 480) + 'px';
      move(rect.left, rect.top);
      pinButton.setAttribute('aria-pressed', 'true');
      const header = pane.querySelector('header');
      header.onpointerdown = e => {
        if (e.button !== 0 || e.target.closest('button')) return;
        const bounds = pane.getBoundingClientRect();
        const dx = e.clientX - bounds.left, dy = e.clientY - bounds.top;
        header.setPointerCapture(e.pointerId);
        header.onpointermove = event => {
          if (event.pointerId === e.pointerId) move(event.clientX - dx, event.clientY - dy);
        };
        header.onlostpointercapture = () => { header.onpointermove = null; };
      };
      pane.onpointerdown = () => { pane.style.zIndex = ++layer; };
      pane.style.zIndex = ++layer;
      const next = template.cloneNode(true);
      pane.before(next);
      windows.add(controller);
      current = createPane(next);
    };
    const closeButton = pane.querySelector('.preview-close');
    closeButton.setAttribute('aria-label', L('关闭预览', 'Close preview'));
    closeButton.onclick = hide;
    function resize() {
      if (pinned) move(parseFloat(pane.style.left), parseFloat(pane.style.top));
      else if (owner?.isConnected) place(owner);
      else hide();
    }
    function refreshRow(doc) {
      if (!owner?.dataset.pdrow || owner.ownerDocument !== doc || pane.hidden) return;
      const row = doc.querySelector('#pmdoc [data-pdrow="' + CSS.escape(owner.dataset.pdrow) + '"]');
      if (row?.pdAnswer) display(row, contentAt(row), true); else if (!pinned) hide();
    }
    const controller = {display, hide, trackPointer, refreshRow, resize, release(doc) { if (owner?.ownerDocument === doc) hide(); }};
    return controller;
  }
  let layer = 100001, current = createPane(original);
  let followFrame;
  document.addEventListener('scroll', e => {
    if (e.target.id !== 'starena' || !window.ST?.chatPinLayoutKey || followFrame ||
        !document.querySelector('#answerPreview.beside:not([hidden])')) return;
    followFrame = requestAnimationFrame(() => { followFrame = 0; current.resize(); });
  }, {capture:true, passive:true});
  function openRow(row) { const content = contentAt(row); if (content) surface().display(row, content); }
  function close() { clearTimeout(hoverTimer); return surface().hide(); }
  window.addEventListener('resize', () => { current.resize(); windows.forEach(w => w.resize()); });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !e.defaultPrevented && !e.isComposing && !document.querySelector('.modal, dialog[open]') && close()) {
      e.preventDefault(); e.stopImmediatePropagation();
    }
  }, true);
  function contentAt(target) {
    if (!target?.closest || target.closest('#answerPreview, .pinned-preview')) return;
    if (target.closest(attachmentThumbnails)) return;
    const row = target.closest('#pmdoc [data-pdrow]');
    if (row?.pdAnswer) return {anchor:row, key:row.querySelector('[data-pdworker]')?.dataset.pdworker || row.dataset.pdgo, text:row.pdAnswer, run:row.pdRun, time:row.querySelector('.pd-answer-time')?.title, title:(row.querySelector('.pdbar-text') || row.querySelector('.pdpara'))?.textContent};
    const model = target.closest('#cdlgIn .cmsg.answer [data-agentp]');
    const mark = target.closest('.railrow .railmark, .railrow [data-source-chat]');
    if ((!model && !mark) || !(isQaFeed(S.chat) || taskFeedOf(S.chat))) return;
    const message = model?.closest('.cmsg'), turn = mark && railTaskAnswer(mark);
    const text = turn?.text || message?.querySelector('[data-trsrc]')?.dataset.trsrc || message?.querySelector('.ct')?.innerText;
    const thread = message?.closest('[data-preview-thread]')?.dataset.previewThread;
    if (text) return {anchor:mark || model, key:turn?.thread || mark?.dataset.sourceChat || mark?.dataset.railSource || thread || (!isQaFeed(S.chat) && S.chat), text, time:turn?.at ? new Date(turn.at).toLocaleString() : message?.closest('.chat')?.querySelector('.ctime')?.textContent || message?.closest('.chat')?.parentElement?.nextElementSibling?.dataset?.time || message?.closest('.chat')?.nextElementSibling?.dataset?.time, title:turn?.model || message?.querySelector('.cwho span')?.textContent};
  }
  function scheduleHover(target) {
    const content = contentAt(target);
    if (hovered && samePreviewRow(hovered, content?.anchor)) return;
    clearTimeout(hoverTimer);
    hovered = content?.anchor;
    if (content) surface().display(content.anchor, content);
  }
  function followPointer(e) {
    if (e.pointerType === 'touch' || e.buttons) return;
    // Opening the right column reflows a narrow list. Only a physical move
    // should select a different question at the same screen position.
    if (pointer && pointer.x === e.clientX && pointer.y === e.clientY) return;
    const sameTarget = pointer?.target === e.target;
    pointer = {x:e.clientX, y:e.clientY, target:e.target};
    if (!sameTarget) scheduleHover(e.target);
    // Keep the column open while the next preview waits for the pointer to settle.
    surface().trackPointer(e.target, hovered);
  }
  document.addEventListener('pointerover', followPointer, true);
  document.addEventListener('pointermove', followPointer, {capture:true, passive:true});
  document.addEventListener('pointerout', e => {
    if (e.pointerType === 'touch' || e.relatedTarget) return;
    surface().trackPointer(null);
    pointer = null; hovered = null; clearTimeout(hoverTimer);
  }, true);
  window.addEventListener('pagehide', () => {
    clearTimeout(hoverTimer);
    surface().release(document);
  });
  function release(doc) { current.release(doc); windows.forEach(w => w.release(doc)); }
  document.addEventListener('click', e => {
    if (!e.target.closest('#cdlgIn .cmsg.answer [data-agentp], .railrow [data-rail-source], .railrow [data-source-chat]')) return;
    const content = contentAt(e.target);
    if (!content?.text) return;
    e.preventDefault(); e.stopImmediatePropagation();
    surface().display(content.anchor, content);
  }, true);
  return {openRow, close, display:(...args) => current.display(...args), trackPointer:(...args) => current.trackPointer(...args), hide:() => current.hide(), release, refreshRow(doc) { current.refreshRow(doc); windows.forEach(w => w.refreshRow(doc)); }, refreshOpenRow() { surface().refreshRow(document); }};
})();
