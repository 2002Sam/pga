function liveSnap(conversation, summary = false) {
  const root = typeof window === 'undefined' ? self : window;
  let h = root; try { if (root.top && root.top !== root && root.top.document) h = root.top; } catch {}
  // The shared request and its callbacks must outlive a reloaded/suspended chat frame.
  // A promise created by that frame can otherwise remain pending in the stage cache forever.
  if (h !== root && typeof h.liveSnap === 'function') return h.liveSnap(conversation, summary);
  const c = h.__pgaLive || (h.__pgaLive = {}), now = Date.now();
  if (h.document && h.Worker && !c.workerFailed) {
    try { return liveReadWorker(h, c, conversation, summary); }
    catch { c.workerFailed = true; }
  }
  if (h.WebSocket && !c.socket && now >= (c.retryAt || 0)) {
    const ws = c.socket = new h.WebSocket(`${h.location.protocol === "https:" ? "wss:" : "ws:"}//${h.location.host}/v1/agents/live-stream?delta=1&mesh=1`);
    let initialized = false;
    ws.onmessage = e => { try {
      if (c.socket !== ws) return;
      const data = JSON.parse(e.data);
      if (data?.type === 'mesh_revision') {
        if (c.meshRevision !== data.revision) {
          c.meshRevision = data.revision;
          if (h.document) liveNotifyMesh(h);
          else h.postMessage({mesh:true});
        }
        return;
      }
      const full = Array.isArray(data);
      if (full) {
        c.rows = new Map(); c.byConversation = new Map(); c.data = data;
        initialized = true;
      } else {
        if (!initialized || data?.type !== 'live_delta' || !Array.isArray(data.runs) || !Array.isArray(data.removed)) return;
        if (data.runs.length || data.removed.length) c.data = null;
      }
      const remove = id => {
        const old = c.rows.get(id);
        if (!old) return;
        c.rows.delete(id);
        const tag = old.tags?.conversation, bucket = c.byConversation.get(tag);
        if (bucket) { bucket.delete(id); if (!bucket.size) c.byConversation.delete(tag); }
      };
      for (const id of full ? [] : data.removed) remove(id);
      for (const row of full ? data : data.runs) {
        const tag = row.tags?.conversation;
        if (c.rows.get(row.id)?.tags?.conversation !== tag) remove(row.id);
        c.rows.set(row.id, row);
        if (tag) {
          if (!c.byConversation.has(tag)) c.byConversation.set(tag, new Map());
          c.byConversation.get(tag).set(row.id, row);
        }
      }
      c.received = Date.now();
    } catch {} };
    ws.onerror = () => ws.close();
    ws.onclose = () => { if (c.socket === ws) { c.socket = null; c.received = 0; c.retryAt = Date.now() + 5000; } };
  }
  if (c.received && now - c.received < 15000) {
    if (!c.pending) { c.p = null; c.httpIndex = null; } // Release the last full HTTP snapshot once the stream owns the data.
    if (conversation) {
      return Promise.resolve(liveSelectRuns(c.byConversation, conversation).sort((a,b) => a.started - b.started));
    }
    return Promise.resolve(c.data ??= [...c.rows.values()].sort((a,b) => a.started - b.started));
  }
  // Fallback for older servers/disconnections; never overlap a slow HTTP request.
  if (!c.pending && (!c.p || now - c.at >= 500)) {
    c.at = now; c.pending = true;
    const read = typeof api === 'function' ? api : async path => {
      const response = await fetch(path, {signal:AbortSignal.timeout(15000)});
      if (!response.ok) throw new Error(response.statusText);
      return response.json();
    };
    c.p = read('/v1/agents/live').catch(e => { c.at = 0; throw e; }).finally(() => { c.pending = false; });
  }
  if (!conversation) return c.p;
  return c.p.then(rows => {
    if (c.httpIndex?.rows !== rows) {
      const buckets = new Map();
      for (const row of rows) {
        const tag = row.tags?.conversation;
        if (!buckets.has(tag)) buckets.set(tag, []);
        buckets.get(tag).push(row);
      }
      c.httpIndex = {rows, buckets};
    }
    const result = liveSelectRuns(c.httpIndex.buckets, conversation);
    return typeof conversation === 'string' ? result : result.sort((a,b) => a.started - b.started);
  });
}

function liveSelectRuns(buckets, scope) {
  if (typeof scope === 'string') return Array.from(buckets.get(scope)?.values() || []);
  // Split answers watch a few exact lanes. Tree and regeneration runs acquire
  // their full conversation tag on the server, so match their known fragment.
  const tags = Array.isArray(scope) ? scope : [...buckets.keys()].filter(tag => tag?.includes(scope.contains));
  return tags.flatMap(tag => Array.from(buckets.get(tag)?.values() || []));
}

function liveNotifyMesh(host) {
  for (const page of [host, ...Array.from(host.frames)]) {
    try { page.refreshMeshChat?.(); } catch {}
  }
}

// One worker per top-level page owns the socket, HTTP fallback, and run index.
// A chat asks only for its own runs. Stage bookkeeping can request just status.
function liveReadWorker(host, cache, conversation, summary) {
  if (!cache.worker) {
    const worker = new host.Worker('/ui/app-live-transport.js');
    cache.worker = worker;
    cache.requests = new Map();
    cache.reads = new Map();
    cache.nextId = 0;
    worker.onmessage = ({data}) => {
      if (data.mesh) { liveNotifyMesh(host); return; }
      const request = cache.requests.get(data.id);
      if (!request) return;
      cache.requests.delete(data.id);
      cache.reads.delete(request.key);
      if (data.error) request.reject(new Error(data.error));
      else request.resolve(data.rows);
    };
    worker.onerror = worker.onmessageerror = () => {
      cache.workerFailed = true;
      worker.terminate();
      for (const request of cache.requests.values()) {
        request.resolve(liveSnap(request.conversation, request.summary));
      }
      cache.requests.clear();
      cache.reads.clear();
    };
  }
  const key = JSON.stringify([conversation, summary]);
  if (cache.reads.has(key)) return cache.reads.get(key);
  const id = ++cache.nextId;
  const result = new Promise((resolve, reject) => {
    cache.requests.set(id, {resolve, reject, conversation, summary, key});
  });
  cache.reads.set(key, result);
  cache.worker.postMessage({id, conversation, summary});
  return result;
}

if (typeof window === 'undefined' && typeof self !== 'undefined') {
  self.onmessage = async ({data:{id, conversation, summary}}) => {
    try {
      let rows = await liveSnap(conversation);
      if (summary) rows = rows.map(({id, tags, running, started, finished, ok, error, prompt, steps}) => ({
        id, tags, running, started, finished, ok, error,
        prompt: !tags?.task_title && tags?.conversation?.includes(':chat:mt-') ? prompt : undefined,
        steps: summary === 'screens' ? steps?.filter(step => step.images?.length) : undefined
      }));
      self.postMessage({id, rows});
    } catch (error) { self.postMessage({id, error:String(error.message || error)}); }
  };
}
