/* PGA app · a category's manager as a document (inside the manager's own frame; app-manager.js builds the panes).
   - You write on one sheet. Enter sends the paragraph the cursor is in (Shift+Enter inserts a new line); ⌘↵ sends the whole draft.
   - The server splits and schedules independent tasks, recording each one before launching its worker.
   - Assigned paragraphs link to the destination conversation that shows their output.
   Sent paragraphs are the manager conversation's own turns (a note each) and the parts its dispatch entries, so the
   document is the conversation, read differently. */

const PD = { pending: [], live: {}, errors: {}, open: new Set(), sig: "" };
const pdContinuing = new Set();
function pdNotice(t) {                              // a task the manager handed out came back: a reminder card, as for any page (app-core.js notice)
  const bad = S.dispatchLive[t.key] === "error";
  notice({ kind: bad ? "warn" : "done", key: t.key, project: PM.name, prio: 2, title: L(`管理员 · ${t.title || pdTitle(t.key)}`, `Manager · ${t.title || pdTitle(t.key)}`),
    text: bad ? L(`这一项没做成：${PD.errors[t.key] || ""}`, `This one failed: ${PD.errors[t.key] || ""}`).replace(/[：:] $/, "") : L("这一项做完了 · 点一下查看", "This one is done · click to see it"),
    onClick: () => { try { const top = window.top; top.stOpen?.(t.key); } catch {} } });
}
// Keep the choice outside the DOM: manager refreshes must not reset a question's strength.
const pdEffortChoices = new Map();
const pdConversationChoices = new Map();
const pdChoiceKey = () => S.uid + ':' + pdKey();
function pdConversationControl() {
  const defaults = PM.data?.defaults || {};
  return `<div class="pd-defaults">${Object.values(defaults).map(x => `<a href="?view=chats&c=${encodeURIComponent(x.key)}" data-pdgo="${esc(x.key)}">${esc(x.title)} ↗</a>`).join('')}</div>`;
}
function pdConversationSet(on) {
  pdConversationChoices.set(pdChoiceKey(), on);
  document.querySelectorAll('[data-pd-create]').forEach(b => { b.setAttribute('aria-pressed', String(on)); b.classList.toggle('on', on); });
}
const PD_EFFORTS = [
  ['', '自动', 'Auto'],
  ['fast', '快速', 'Fast'],
  ['low', '低', 'Low'], ['medium', '中', 'Medium'], ['high', '高', 'High'],
  ['xhigh', '极高', 'Extra high'], ['max', 'Max', 'Max'], ['ultra', 'Ultra', 'Ultra'],
];
const PD_MODEL_LEVELS = [PD_EFFORTS[0], PD_EFFORTS[1], ['off', '关闭', 'Off'], ['none', '关闭', 'None'], ['minimal', '极低', 'Minimal'], ...PD_EFFORTS.slice(2), ['on', '开启', 'On']];
const pdModels = new Map();
const pdModelRefresh = new Map();
const pdFastPrevModel = new Map();
function pdFastDefaultModel() {
  const cached = S.agentOpts?.deepseek;
  const found = cached?.models?.find(m => m.id === 'deepseek-chat') || cached?.models?.[0];
  if (found) return {...found, agent: 'deepseek', label: found.label || found.id || 'DeepSeek'};
  return {agent: 'deepseek', id: 'deepseek-chat', label: 'DeepSeek', efforts: []};
}
function pdSyncModelButton(model) {
  const span = document.querySelector?.('.pd-model-toggle span');
  if (span) span.textContent = model?.label || L('自动模型', 'Auto model');
}
function pdChosenModel(key = pdChoiceKey()) {
  if (!pdModels.has(key)) {
    let model = null;
    try { model = JSON.parse(localStorage.getItem('pga_manager_model:' + key)); } catch {}
    pdModels.set(key, model && typeof model.id === 'string' && typeof model.agent === 'string' ? model : null);
  }
  return pdModels.get(key);
}
function pdSaveModel(key, model) {
  pdModels.set(key, model);
  try { localStorage.setItem('pga_manager_model:' + key, JSON.stringify(model)); } catch {}
}
function pdEffortValue() {
  const key = pdChoiceKey(), choices = pdEfforts();
  if (!pdEffortChoices.has(key)) {
    let saved = '';
    try { saved = localStorage.getItem('pga_manager_effort:' + key) || ''; } catch {}
    pdEffortChoices.set(key, saved);
  }
  return Math.max(0, choices.findIndex(([id]) => id === pdEffortChoices.get(key)));
}
function pdSaveEffort(value, {autoSwitch = true} = {}) {
  const key = pdChoiceKey();
  const choices = pdEfforts();
  value = Math.max(0, Math.min(choices.length - 1, value));
  const prev = pdEffortChoices.get(key) || '';
  const id = choices[Math.round(value)][0];
  pdEffortChoices.set(key, id);
  // Store the ID: a model can expose a different set/order of slider positions.
  try { localStorage.setItem('pga_manager_effort:' + key, id); } catch {}
  if (!autoSwitch) return;
  const current = pdChosenModel(key);
  const canDeepSeek = !S.agents?.length || S.agents.some(a => a.name === 'deepseek' && a.enabled !== false && a.available !== false);
  if (id === 'fast' && prev !== 'fast') {
    if (current?.agent !== 'deepseek' && canDeepSeek) {
      const deepseek = pdFastDefaultModel();
      pdFastPrevModel.set(key, current);
      pdSaveModel(key, deepseek);
      pdSyncModelButton(deepseek);
    }
  } else if (id !== 'fast' && pdFastPrevModel.has(key)) {
    const restored = pdFastPrevModel.get(key);
    pdFastPrevModel.delete(key);
    if (current?.agent === 'deepseek') {
      pdSaveModel(key, restored);
      pdSyncModelButton(restored);
    }
  }
}
function pdEffortsForModel(model) {
  // Saved choices from older versions advertised manual levels for Orchestrator.
  if (/^gemini-pro-orchestrator(?:-|$)/.test(model?.id || '')) return [PD_EFFORTS[0], PD_EFFORTS[1]];
  if (!model) return PD_EFFORTS;
  const available = new Map((model.efforts || []).map(e => [e.id, e.label || e.id]));
  const levels = PD_MODEL_LEVELS.filter(([id]) => !id || id === 'fast' || available.has(id));
  for (const [id, label] of available) {
    if (!levels.some(level => level[0] === id)) levels.push([id, label, id]);
  }
  return levels;
}
function pdEfforts() {
  const key = pdChoiceKey();
  const model = pdChosenModel(key);
  if (pdFastPrevModel.has(key) && model?.agent === 'deepseek') {
    return pdEffortsForModel(pdFastPrevModel.get(key));
  }
  return pdEffortsForModel(model);
}
function pdModelControl() {
  const selected = pdChosenModel();
  if (selected) void pdRefreshSavedModel(pdChoiceKey(), selected);
  return `<button type="button" class="pd-model-toggle" popovertarget="pdModelMenu" aria-label="${esc(L('选择模型', 'Select model'))}"><span>${esc(selected?.label || L('自动模型', 'Auto model'))}</span> ▴</button><div id="pdModelMenu" popover="auto"></div>`;
}
const pdAgentName = (name) => typeof mrKind === 'function' ? mrKind({agent:name}) : typeof agentLabel === 'function' ? agentLabel(name) : name;
function pdSameModel(a, b) { return !!a && !!b && (a.id || '') === (b.id || '') && (a.agent || '') === (b.agent || ''); }
function pdGroupEffortVariants(models, defaultModel, via) {
  const families = new Map(), result = [];
  for (const model of models) {
    const match = /^(.*)-(low|medium|high|xhigh|max)$/.exec(model.id);
    const variant = via === 'antigravity cli' || (!via && model.agent === 'antigravity');
    if (!match || !variant) {
      result.push(model);
      continue;
    }
    const [, id, effort] = match;
    let family = families.get(id);
    if (!family) {
      const label = model.label && model.label !== model.id
        ? model.label.replace(/\s*[(（](?:low|medium|high|xhigh|max)[)）]$/i, '')
        : id.split('-').map(part => part[0].toUpperCase() + part.slice(1)).join(' ');
      family = {...model, id, label,
        efforts:[], variants:{}, defaultId:model.id};
      families.set(id, family);
      result.push(family);
    }
    family.efforts.push({id:effort});
    family.variants[effort] = model.id;
    if (model.id === defaultModel || (effort === 'high' && family.defaultId !== defaultModel)) family.defaultId = model.id;
  }
  return result;
}
function pdRequestModel(model, effort) {
  return model.variants?.[effort] || model.defaultId || model.id;
}
function pdCatalogModels(name, options) {
  const models = (options?.models || []).filter(m => typeof m.id === 'string').map(m =>
    ({...m, label:m.label || m.id || L('默认模型', 'Default model'), agent:name}));
  return pdGroupEffortVariants(models, options?.default_model, options?.via);
}
function pdRefreshChoice(key, models) {
  const current = pdChosenModel(key);
  if (!current || key !== pdChoiceKey()) return;
  const fresh = models.find(m => pdSameModel(m, current) || (m.agent === current.agent &&
    (m.aliases?.includes(current.id) || Object.values(m.variants || {}).includes(current.id))));
  if (!fresh || JSON.stringify(current) === JSON.stringify(fresh)) return;
  pdSaveModel(key, fresh);
  const control = document.querySelector('.pd-model-toggle');
  if (control) {
    control.previousElementSibling.outerHTML = pdEffortControl();
    control.querySelector('span').textContent = fresh.label;
  }
}
async function pdRefreshSavedModel(key, selected) {
  const identity = JSON.stringify([key, selected.agent, selected.id]);
  if ((pdModelRefresh.get(identity) || 0) > Date.now()) return;
  pdModelRefresh.set(identity, Date.now() + 600000);
  try {
    const options = await api(`/v1/agents/${encodeURIComponent(selected.agent)}/options`);
    if (pdSameModel(pdChosenModel(key), selected)) pdRefreshChoice(key, pdCatalogModels(selected.agent, options));
  } catch { pdModelRefresh.delete(identity); }
}
// Group the models advertised by each connected worker.
async function pdModelGroups(onUpdate) {
  let agents = S.agents || [];
  // Embedded manager frames may not have received the parent's pool snapshot yet.
  // Refresh the real pool rather than silently reducing the menu to Codex.
  try {
    const pool = await api('/v1/agents');
    if (pool.agents) agents = Object.entries(pool.agents).map(([name, config]) => ({...config, ...(pool.status?.[name] || {}), name}));
  } catch { /* Keep the last known connected pool when discovery is unavailable. */ }
  const names = [...new Set(agents.filter(a => a.enabled !== false && a.available !== false).map(a => a.name))];
  const partial = new Map();
  const loaded = await Promise.all(names.map(async name => {
    try {
      const options = await api(`/v1/agents/${encodeURIComponent(name)}/options`);
      const models = pdCatalogModels(name, options);
      if (!models.length) return null;
      const group = {agent:name, models};
      partial.set(name, group);
      onUpdate?.(names.filter(n => partial.has(n)).map(n => partial.get(n)));
      return group;
    } catch { return null; }
  }));
  return loaded.filter(Boolean);
}
async function pdOpenModels(button) {
  const menu = document.getElementById('pdModelMenu'), key = pdChoiceKey();
  const rect = button.getBoundingClientRect();
  menu.style.bottom = (innerHeight - rect.top + 5) + 'px';
  menu.style.right = Math.max(4, Math.min(innerWidth - Math.min(272, innerWidth - 8), innerWidth - rect.right)) + 'px';
  menu.style.maxHeight = Math.max(30, rect.top - 10) + 'px';
  const history = mrSavedModels();
  const request = Symbol();
  menu.modelRequest = request;
  let more;
  function draw(groups, status = '') {
    if (menu.modelRequest !== request) return;
    pdRefreshChoice(key, groups.flatMap(g => g.models));
    const expanded = more?.open || false;
    menu.replaceChildren();
    const add = (model, text, parent = menu, meta = '') => {
      const row = document.createElement('button');
      row.type = 'button';
      const name = document.createElement('span');
      name.className = 'pd-model-name';
      name.textContent = text;
      row.append(name);
      if (meta) {
        const tag = document.createElement('span');
        tag.className = 'pd-model-agent';
        tag.textContent = meta;
        row.append(tag);
      }
      row.setAttribute('aria-pressed', String(model ? pdSameModel(model, pdChosenModel(key)) : !pdChosenModel(key)));
      row.onclick = () => {
        if (key !== pdChoiceKey()) return;
        const effort = pdSelectedEffort();
        pdFastPrevModel.delete(key);
        pdSaveModel(key, model);
        if (model) {
          mrRemember({agent:model.agent, model:pdRequestModel(model, effort)});
        }
        pdSaveEffort(Math.max(0, pdEfforts().findIndex(([id]) => id === effort)), {autoSwitch: false});
        button.previousElementSibling.outerHTML = pdEffortControl();
        const label = button.querySelector('span');
        if (label) label.textContent = model?.label || text;
        menu.hidePopover(); button.focus();
      };
      parent.append(row);
    };
    add(null, L('自动模型', 'Auto model'));
    const models = groups.flatMap(group => group.models);
    const recent = [...new Set(history.map(p => models.find(m => m.agent === p.agent && (m.id === p.model || Object.values(m.variants || {}).includes(p.model)))).filter(Boolean))].slice(0, 5);
    if (recent.length) {
      const heading = document.createElement('small');
      heading.className = 'pd-model-section';
      heading.textContent = L('最近使用', 'Recently used');
      menu.append(heading);
      for (const model of recent) add(model, model.label, menu, pdAgentName(model.agent));
    }
    more = document.createElement('details');
    more.open = expanded;
    const summary = document.createElement('summary');
    summary.textContent = L('更多模型', 'More models');
    more.append(summary);
    for (const group of groups) {
      const remaining = group.models.filter(model => !recent.includes(model));
      if (!remaining.length) continue;
      const heading = document.createElement('small');
      heading.className = 'pd-model-group';
      heading.textContent = pdAgentName(group.agent);
      more.append(heading);
      for (const model of remaining) add(model, model.label, more);
    }
    if (models.length > recent.length) menu.append(more);
    if (status) {
      const message = document.createElement('small');
      message.className = 'pd-model-status';
      message.textContent = status; menu.append(message);
    }
  }
  draw([], L('正在加载…', 'Loading…'));
  try {
    const groups = await pdModelGroups(groups => {
      if (key === pdChoiceKey() && menu.isConnected && menu.matches(':popover-open')) draw(groups, L('其他通道加载中…', 'Loading other agents…'));
    });
    if (key === pdChoiceKey() && menu.isConnected) draw(groups, groups.length ? '' : L('暂无可选模型', 'No models available'));
  } catch {
    if (key === pdChoiceKey() && menu.isConnected) draw([], L('加载失败，请重新打开', 'Could not load models. Reopen to retry.'));
  }
}
document.addEventListener('click', e => {
  const button = e.target.closest('.pd-model-toggle');
  if (button && !document.getElementById('pdModelMenu').matches(':popover-open')) void pdOpenModels(button);
});
function pdEffortControl() {
  const value = pdEffortValue();
  const [, zh, en] = pdEfforts()[Math.round(value)];
  const label = esc(L(zh, en));
  return `<label class="pd-effort"><span>${L('思考强度', 'Reasoning')}</span><input type="range" min="0" max="${pdEfforts().length - 1}" step="any" value="${value}" ${pdEfforts().length === 1 ? 'disabled' : ''} data-pd-effort aria-label="${L('思考强度', 'Reasoning')}" aria-valuetext="${label}"><output>${label}</output></label>`;
}
function pdEffortSet(control, value) {
  pdSaveEffort(value);
  const input = control.querySelector('[data-pd-effort]');
  input.value = String(value);
  const [, zh, en] = pdEfforts()[Math.round(value)];
  const label = L(zh, en);
  input.setAttribute('aria-valuetext', label);
  control.querySelector('output').textContent = label;
}
function pdSelectedEffort() {
  const [effort] = pdEfforts()[Math.round(pdEffortValue())];
  return effort;
}
document.addEventListener('input', e => {
  if (e.target.matches?.('[data-pd-effort]')) pdEffortSet(e.target.closest('.pd-effort'), Number(e.target.value));
});
document.addEventListener('click', e => {
  if (e.target.closest('[data-pd-create]')) { e.preventDefault(); pdConversationSet(!pdConversationChoices.get(pdChoiceKey())); return; }
});
const PD_MARK = "〔管理员任务 #";                       // a part the manager answers itself: asked in its own conversation, shown as a comment
const pdKey = () => S.chat;
const pdOn = () => !!document.querySelector("#pmdoc");
function pdVisible() {                           // category managers stay mounted in the stage pane; hidden documents need not poll
  if (!pdOn() || document.hidden) return false;
  try { for (let e = window.frameElement; e; e = e.parentElement) if (e.hidden) return false; } catch {}
  return true;
}
const pdDraftKey = () => "pga_pmdoc_draft:" + pdKey();
const pdPendingDrafts = new Map();
let pdDraftTimer;
function pdFlushDrafts() {
  clearTimeout(pdDraftTimer);
  for (const [key, value] of pdPendingDrafts) {
    try { localStorage.setItem(key, value); } catch {}
  }
  pdPendingDrafts.clear();
}
function pdSaveDraft(ta, flush = false) {
  pdPendingDrafts.set(ta._pdDraftKey || pdDraftKey(), ta.value);
  clearTimeout(pdDraftTimer);
  if (flush) pdFlushDrafts();
  else pdDraftTimer = setTimeout(pdFlushDrafts, 300);
}
window.addEventListener?.('pagehide', pdFlushDrafts);
const pdTitle = (k) => PM.m?.names.get(k) || PM.m?.by.get(k)?.title || (typeof stTitle === "function" ? stTitle(k) : "") || L("新对话", "New conversation");
const pdPlain = (t) => String(t || "").replace(/```[\s\S]*?```/g, " ").replace(/[#*_`>|-]+/g, " ").replace(/\s+/g, " ").trim();
const pdActivityState = (a) => a.status === 'SUCCEEDED' ? 'done' : ['FAILED', 'INTERRUPTED', 'TIMEOUT', 'STOPPED', 'SKIPPED'].includes(a.status) ? 'error' : 'running';

/* ------------------------------------------------ what the document holds */
function pdModel() {
  const key = pdKey(), turns = S.chatTurns[key] || [], entries = S.chatDispatch?.[key] || [];
  const answer = new Map(), mine = new Map();
  for (const t of turns) {
    if (t.role !== "user" && t.run) answer.set(t.run, t);
    const m = t.role === "user" && String(t.text || "").startsWith(PD_MARK) && String(t.text).slice(PD_MARK.length).match(/^(\w+)〕/);
    if (m) mine.set(m[1], t.run);
  }
  // Match shared-conversation tasks by their durable task ID. Legacy one-off tasks
  // use their first input; later inputs and steering remain separate rows.
  const activity = PD.activity || [], firstInput = new Map(), represented = new Set();
  const byTask = new Map(activity.filter(a => a.manager_task_id && !String(a.id || '').includes(':steer:')).map(a => [a.manager_task_id, a]));
  for (const a of activity) {
    if (String(a.id || '').includes(':steer:')) continue;
    const first = firstInput.get(a.key);
    if (!first || String(a.at || '').localeCompare(String(first.at || '')) < 0) firstInput.set(a.key, a);
  }
  const dispatchByRun = new Map();
  for (const entry of entries) if (!dispatchByRun.has(entry.run)) dispatchByRun.set(entry.run, entry);
  const rows = [];
  for (const t of turns) {
    if (t.role !== "user" || String(t.text || "").startsWith(PD_MARK)) continue;
    const entry = dispatchByRun.get(t.run);
    const notes = entry ? entry.tasks.map((x, i) => {
      const a = !x.manager && (x.task_id ? byTask.get(x.task_id) : firstInput.get(x.key));
      if (a) represented.add(a.id);
      return pdTaskNote(entry, x, i, answer, mine, a);
    }) : answer.has(t.run) ? [pdAnswerNote(answer.get(t.run), t.run)] : [];
    if (entry?.tasks.length > 1) {
      entry.tasks.forEach((task, i) => rows.push({id:(t.run || t.at) + ':' + i,
        text:task.text || task.title, original:t.text, pictures:i === 0 ? t.manager_pictures : null, at:t.at, notes:[notes[i]]}));
    } else rows.push({ id: t.run || t.at, text: t.text, pictures:t.manager_pictures, at: t.at, notes });
  }
  for (const a of activity) {
    if (represented.has(a.id)) continue;
    rows.push({id: 'activity:' + a.id, text: a.text, at: a.at, notes: [{
      ...pdConversationInfo(a.key), id: a.id, key: a.key, run: String(a.id || '').includes(':') ? '' : a.id, find: a.text, who: pdTitle(a.key), title: L(`在「${pdTitle(a.key)}」`, `In “${pdTitle(a.key)}”`), why: pdPlain(a.answer).slice(0, 300),
      st: pdActivityState(a), answeredAt:a.answered_at, startedAt:a.at, unread: a.result_unread, archived: a.archived, body:a.answer || a.error || '',
      dispatched:!!a.manager_task_id && !String(a.id).includes(':steer:'), taskId:a.manager_task_id, worker:a.worker, agent:a.agent, model:a.model, effort:a.effort, requested_effort:a.requested_effort,
      progress:a.progress || [], standalone:a.create_conversations === true
    }]});
  }
  rows.sort((a,b) => String(a.at || '').localeCompare(String(b.at || '')));
  for (const p of PD.pending.filter(p => p.key === key && p.uid === S.uid)) rows.push({ id: p.id, text: p.text, pictures:p.body?.images?.map(im=>({url:im.data, paragraph:im.paragraph || 0})), notes: [{ id: p.id + ":p", who: L("管理员", "Manager"), st: p.error ? "error" : "running", title: p.error ? L("没能分配", "Could not assign") : p.phase, retry: p.error ? p.id : "", body: p.error || "" }] });
  return rows;
}
function pdAnswerNote(a, id) {
  return { id: "a:" + id, key:pdKey(), who: L("管理员", "Manager"), dispatched:!!a.manager_task_id && !String(a.id).includes(':steer:'), taskId:a.manager_task_id, worker:a.worker, agent:a.agent, model:a.model, effort:a.effort,
    answeredAt:a.at, progress:a.progress || [], st: a.error && !a.text ? "error" : "done", title: L("管理员已回复", "The manager replied"), body: a.text || a.error || "" };
}
function pdConversationInfo(key) {
  const [conversationKind, destination] = Object.entries(PM.data?.defaults || {}).find(([, d]) => d.key === key) || [];
  return {conversationKind, conversationTitle: destination?.title || pdTitle(key)};
}
function pdTaskNote(entry, x, i, answer, mine, activity) {
  if (typeof isQaFeed === 'function' && isQaFeed(x.key)) x = {...x, key:unifiedFeedKey(x.key)};
  const id = entry.id + ":" + i;
  if (x.manager) {
    const run = mine.get(entry.id), a = run && answer.get(run);
    const st = a ? (a.error && !a.text ? "error" : "done") : PD.live[entry.id] === "error" ? "error" : "running";
    return { id, key:pdKey(), who: L("管理员", "Manager"), st, answeredAt:a?.at, title: x.title, body: a ? a.text || a.error || "" : "" };
  }
  const s = !x.task_id && typeof taskState === "function" ? taskState(x.key) : { st: "running" };
  const sw = S.dispatchSwitch?.[x.key], name = (a) => typeof agentLabel === "function" ? agentLabel(a) : a;
  const why = sw ? L(`${sw.failed.map((f) => name(f.agent)).join("、")} 没完成${sw.to ? `，已改由 ${name(sw.to)} 处理` : "，后面的 agent 也都没完成"}`,
    `${sw.failed.map((f) => name(f.agent)).join(", ")} failed${sw.to ? `; ${name(sw.to)} took over` : "; no agent could finish it"}`) : x.why || "";
  const reports = activity?.dispatch_reports || sw?.failed?.map(f => ({...f, to:sw.to})) || [];
  const report = reports.map(f => `${name(f.agent)}：${f.error || "执行失败"}；${f.to ? `已切换 ${name(f.to)}` : "无可用替补，已停止"}`).join("；");
  const check = activity?.start_check;
  return { ...pdConversationInfo(x.key), report: [report, check ? `10 秒回查：${check.message}` : "", reports.length ? (activity?.status === 'SUCCEEDED' ? '替换后已完成' : activity && pdActivityState(activity) === 'error' ? '替换任务未完成' : '替换任务处理中') : ""].filter(Boolean).join(" · "), id, key: x.key, worker:x.worker || activity?.worker, taskId:x.task_id, dispatched:true, run: activity?.id || '', find: activity?.text || x.text || x.title, who: L('管理员', 'Manager'), agent: activity?.agent || s.last?.agent || x.agent, why,
    planner:entry.planner, model:activity?.model || s.last?.model || x.model, effort:activity ? activity.effort : s.last?.actual_effort || s.last?.how?.effort,
    requested_effort:activity?.requested_effort || x.effort || entry.effort,
    answeredAt:activity?.answered_at || (!activity || activity.id === s.last?.run ? s.last?.at : null), startedAt:activity?.at,
    progress:activity?.progress || s.last?.progress || [], standalone:x.create_conversations === true || entry.create_conversations === true,
    st: x.task_id ? (activity ? pdActivityState(activity) : "running") : PD.errors[x.key] ? "error" : activity ? pdActivityState(activity) : s.st, title: x.title, unread: activity?.result_unread, archived: activity?.archived,
    body: PD.errors[x.key] || (activity ? activity.answer || activity.error : s.last?.text || s.last?.error) || "" };
}

/* ------------------------------------------------ drawing */
function pdTargetAttrs(n) {
  const key = n?.worker || n?.key;
  return key ? `data-pdgo="${esc(key)}" data-pdrun="${esc(n.run || '')}" data-pdfind="${esc(String(n.find || '').slice(0, 200))}"` : '';
}
function pdBindDraftSize(paper) {
  const grip = paper.querySelector('.pd-draft-resize');
  const key = 'pga_pm_draft_height:' + pdChoiceKey();
  let percent = 30;
  function set(value) {
    percent = Math.max(15, Math.min(75, Math.round(value)));
    paper.style.setProperty('--pd-draft-share', percent + '%');
    grip.setAttribute('aria-valuenow', String(percent));
    grip.setAttribute('aria-valuetext', percent + '%');
  }
  function save() { try { localStorage.setItem(key, String(percent)); } catch {} }
  try {
    const stored = Number(localStorage.getItem(key));
    if (stored >= 15 && stored <= 75) percent = stored;
  } catch {}
  set(percent);
  grip.onpointerdown = e => {
    if (e.button !== 0) return;
    e.preventDefault();
    grip.setPointerCapture(e.pointerId);
  };
  grip.onpointermove = e => {
    if (!grip.hasPointerCapture(e.pointerId)) return;
    const bounds = paper.getBoundingClientRect();
    if (bounds.height) set(100 * (bounds.bottom - e.clientY - grip.offsetHeight / 2) / bounds.height);
  };
  grip.onlostpointercapture = save;
  grip.onkeydown = e => {
    const delta = {ArrowUp:5, ArrowDown:-5}[e.key];
    if (!delta) return;
    e.preventDefault(); set(percent + delta); save();
  };
  grip.ondblclick = () => { set(30); save(); };
}
function pdScrollBind(box) {
  if (box._pdScroll) return;
  const key = 'pga_pm_scroll:' + S.uid + ':' + pdKey();
  let saved;
  try { saved = JSON.parse(localStorage.getItem(key)); } catch {}
  box._pdScroll = saved && Number.isFinite(saved.top) ? {top:Math.max(0,saved.top), bottom:!!saved.bottom} : {top:0,bottom:true};
  const button = document.createElement('button');
  button.className = 'pd-to-bottom'; button.type = 'button'; button.hidden = true;
  button.textContent = L('↓ 一键到底', '↓ Jump to bottom');
  button.addEventListener('click', () => window.pdScrollBottom());
  box.parentNode.appendChild(button); box._pdBottomButton = button;
  box._pdSaveScroll = () => { try { localStorage.setItem(key, JSON.stringify(box._pdScroll)); } catch {} };
  box.addEventListener('scroll', () => {
    if (!box.clientHeight) return;
    if (box.scrollTop !== box._pdProgramTop) {
      box._pdScroll = {top:box.scrollTop, bottom:box.scrollHeight-box.clientHeight-box.scrollTop < 40};
      box._pdSaveScroll();
    }
    pdScrollButton(box);
  }, {passive:true});
  const observer = new ResizeObserver(() => pdScrollRestore(box));
  observer.observe(box); observer.observe(box.querySelector('.pdhistory-content'));
  box._pdScrollObserver = observer;
}
function pdScrollButton(box) {
  if (box._pdBottomButton) box._pdBottomButton.hidden = !box.clientHeight || box.scrollHeight-box.clientHeight-box.scrollTop < 40;
}
function pdScrollRestore(box) {
  if (!box?._pdScroll || !box.clientHeight) return;
  const max = Math.max(0, box.scrollHeight - box.clientHeight);
  const top = box._pdScroll.bottom ? max : Math.min(max, box._pdScroll.top);
  if (Math.abs(box.scrollTop - top) >= 1) box.scrollTop = top;
  box._pdProgramTop = box.scrollTop;
  pdScrollButton(box);
}
window.pdRestoreScroll = function () {
  pdRender(); pdScrollRestore(document.querySelector('#pmdoc .pdhistory'));
};
window.pdScrollBottom = function () {
  const box = document.querySelector('#pmdoc .pdhistory'); if (!box) return;
  pdScrollBind(box); box._pdScroll = {top:0,bottom:true};
  pdScrollRestore(box); box._pdSaveScroll();
};
function pdExecution(n) {
  const agent = n.agent && n.agent !== 'auto' ? (typeof agentLabel === 'function' ? agentLabel(n.agent) : n.agent) : L('待分配', 'Pending');
  const value = n.effort || n.requested_effort;
  const level = PD_MODEL_LEVELS.find(([key]) => key === value);
  const label = value === 'default' ? L('模型默认', 'Model default') : level && value ? L(level[1], level[2]) : value;
  const effort = n.effort ? label : label ? L('请求值 · ', 'Requested · ') + label
    : n.st === 'running' ? L('等待上报', 'Awaiting report') : L('未记录', 'Unrecorded');
  const planner = n.planner === 'rules' ? L('本地规则', 'Local rules') : n.planner === 'fast' ? L('快速直达', 'Fast direct') : n.planner;
  const details = [planner && L('任务规划：', 'Task planning: ') + planner, agent, n.model, L('推理强度：', 'Reasoning effort: ') + effort].filter(Boolean).join(' · ');
  const shortEffort = n.effort ? label : label && L('请求' + label, 'Requested ' + label);
  const displayModel = n.agent === 'codex' && n.model ? n.model.replace(/^gpt(?=-|$)/i, 'codex') : n.model || agent;
  const summary = [displayModel, shortEffort].filter(Boolean).join(' · ');
  return `<span class="pdexecution" title="${esc(details)}">${esc(summary)}</span>`;
}
const pdSeenResults = new Set();
function pdMarkResultSeen(e) {
  const target = e.target.closest?.('#pmdoc [data-pdrun]');
  const run = target?.dataset.pdrun;
  if (!run) return;
  const row = target.closest('[data-pdrow]');
  const badges = [...(row?.querySelectorAll('.pd-unread') || [])]
    .filter(el => el.closest('[data-pdrun]')?.dataset.pdrun === run);
  if (!badges.length || pdSeenResults.has(run)) return;
  pdSeenResults.add(run);
  // Keep the pressed link mounted so its click can still open the conversation.
  for (const badge of badges) badge.remove();
  api(`/v1/users/${S.uid}/task-results/${run}/seen`, {method:'POST'}).catch(() => {
    pdSeenResults.delete(run);
    PD.sig = '';
    pdRender();
  });
}
document.addEventListener('pointerover', e => {
  if (e.pointerType === 'mouse') pdMarkResultSeen(e);
}, true);
document.addEventListener('pointerdown', e => {
  if (e.button === 0) pdMarkResultSeen(e);
}, true);
function pdNoteHtml(n) {
  const feedLoading = n.st === 'running' && n.key && typeof isQaFeed === 'function' && isQaFeed(n.key);
  const state = n.st === 'running' ? `<span class="spin"></span>` : n.st === 'error' ? '⚠' : '✓';
  const status = n.st === 'running' ? L('等待或处理中', 'Queued or working') : n.st === 'error' ? L('未完成', 'Not completed') : L('已完成', 'Done');
  const key = n.worker || n.key;
  const label = n.worker ? L("打开对话", "Open conversation") : n.conversationTitle || n.title || (key ? pdTitle(key) : status);
  return `<div class="pdnote pdroute ${n.st}" ${pdTargetAttrs(n)}>${feedLoading ? '' : `<span class="pdst" title="${esc(status)}">${state}</span>`}
    ${key ? `<a class="pdresultlink" href="?view=chats&c=${encodeURIComponent(key)}" ${pdTargetAttrs(n)} aria-label="${esc(label)} · ${esc(status)}" title="${esc(label)} · ${esc(status)}">${n.worker ? '' : esc(label) + ' '}${feedLoading ? '<span class="pd-feed-spinner" aria-hidden="true"></span>' : '↗'}</a>` : `<span>${esc(label)}${n.st === 'error' && n.body ? ' · ' + esc(n.body) : ''}</span>`}
    ${n.st === 'done' && n.unread && !pdSeenResults.has(n.run) ? `<strong class="pd-unread">${L('待查看', 'Unread')}</strong>` : ''}
    ${n.retry ? `<button type="button" class="pdretry" data-pdretry="${esc(n.retry)}" aria-label="${L('重新分配', 'Retry assignment')}" title="${L('重新分配', 'Retry assignment')}">↻</button>` : ''}
    </div>`;
}
const pdTimeFormat = new Intl.DateTimeFormat(L('zh-CN','en-US'), {
  year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23'
});
const pdClockFormat = new Intl.DateTimeFormat(L('zh-CN','en-US'), {hour:'2-digit', minute:'2-digit', hourCycle:'h23'});
function pdAnswerTime(note, askedAt) {
  if (note?.st !== 'done' || !note.body || !note.answeredAt) return '';
  // SQLite can return stored UTC timestamps without an offset.
  const utc = value => /^\d{4}-\d\d-\d\dT[\d:.]+$/.test(value) ? value + 'Z' : value;
  const end = new Date(utc(note.answeredAt));
  if (!Number.isFinite(end.getTime())) return '';
  const when = pdTimeFormat.format(end);
  const start = Date.parse(utc(note.startedAt || askedAt));
  const elapsed = end.getTime() - start;
  const seconds = Math.round(elapsed / 1000);
  const timing = elapsed >= 0 ? L(` · 用时 ${seconds} 秒`, ` · ${seconds}s elapsed`) : '';
  const summary = pdClockFormat.format(end) + (elapsed >= 0 ? L(` · ${seconds}秒`, ` · ${seconds}s`) : '');
  return `<time class="pd-answer-time" datetime="${esc(end.toISOString())}" title="${esc(L('回答于 ', 'Answered ') + when + timing)}">${esc(summary)}</time>`;
}
function pdMetadata(note, askedAt) {
  const fields = [note.dispatched || note.taskId ? pdExecution(note) : '', pdAnswerTime(note, askedAt)].filter(Boolean);
  return fields.length ? `<div class="pdmeta">${fields.join(' · ')}</div>` : '';
}
function pdPreviewText(note) {
  if (note?.st === 'done') return note.body || '';
  if (note?.st !== 'running') return '';
  return L('等待运行输出…', 'Waiting for output…');
}
function pdPreviewRun(note, row) {
  if (note?.st !== 'running') return null;
  const progress = note.progress || [];
  const commentary = progress.findLast(step => step.type === 'commentary');
  const steps = progress.filter(step => step !== commentary).map(step =>
    step.type === 'tool' ? {...step, t:'tool', title:step.text} : {...step, t:'note'});
  return {id:String(note.run || row.id), running:true, started:Date.parse(note.startedAt || row.at) / 1000,
    agent:note.agent, env:{model:note.model, effort:note.effort}, steps, text:commentary?.text || '',
    taskId:note.taskId || ''};
}
function pdRowHtml(r) {
  const target = r.notes.find(n => n.key);
  const original = r.original ? `<details class="pdoriginal"><summary>${L("完整需求", "Original request")}</summary>${esc(r.original)}</details>` : '';
  const paragraphs = (r.original || r.text || '').split(/\n(?:[^\S\n]*\n)+/);
  const gallery = !r.pictures?.length ? '' : paragraphs.map((paragraph,i) => {
    const images = r.pictures.filter(pic=>pic.paragraph === i);
    if (!images.length) return '';
    return `<div class="pd-gallery">${paragraphs.length > 1 ? `<div>${esc(paragraph)}</div>` : ''}<div class="thumbs">${images.map(pic=>`<img loading="lazy" src="${esc(pic.url)}" alt="${L('附图','Attached image')}">`).join('')}</div></div>`;
  }).join('');
  const short = Array.from(r.text || '').length < 100 ? 'data-short-question' : '';
  const rowId = `${short} data-pdrow="${esc(r.id || '')}" ${pdTargetAttrs(target)}`;
  if (target?.conversationTitle) {
    const color = target.conversationKind === 'all' ? 'var(--blue)' : `hsl(${hueOf(target.key)} 55% 55%)`;
    const text = esc(r.text);
    const previewable = target.st === 'running' || (target.st === 'done' && target.body);
    const question = previewable
      ? `<span class="pdbar-text" role="button" tabindex="0">${text}</span>`
      : `<span class="pdbar-text" title="${text}">${text}</span>`;
    return `<div class="pdrow pdassigned" ${rowId}><div class="pdpara pdbar" style="--pd-color:${color}" data-pdworker="${esc(target.worker || '')}" ${pdTargetAttrs(target)}>
      ${question}${pdNoteHtml(target)}</div>${pdMetadata(target, r.at)}${original}${gallery}</div>`;
  }
  return `<div class="pdrow" ${rowId}><div class="pdpara" ${target?.worker ? `data-pdworker="${esc(target.worker)}" ` : ''}${pdTargetAttrs(target)}>${esc(r.text)}</div>${original}${gallery}<div class="pdnotes">${r.notes.map(n => pdNoteHtml(n) + pdMetadata(n, r.at)).join('')}</div></div>`;
}
window.pdRender = function () {
  if (S.stageDormant || S.stageMotion) { PD.renderPending = true; return; }
  PD.renderPending = false;
  const box = document.querySelector("#pmdoc");
  if (!box) {
    const row = document.querySelector('#chatText')?.closest('.cbar');
    if (String(S.chat || '').startsWith('chat:pm-') && row && !row.querySelector('.pd-effort')) { row.insertAdjacentHTML('beforeend', pdEffortControl() + pdModelControl() + pdConversationControl()); }
    return;
  }
  const activityKey = S.uid + ':' + PM.name + ':' + pdKey();
  if (PD.activityKey !== activityKey) {
    PD.activityKey = activityKey; PD.activity = []; PD.sig = '';
    pdRefreshActivity();
  }
  if (!box.querySelector(".pdpaper")) {
    PD.sig = '';
    box.innerHTML = `<div class="pdpaper"><div class="pdhistory"><div class="pdhistory-content">${pdConversationControl()}<div class="pdrows"></div><div class="pdpreviews"></div></div></div>
      <button type="button" role="separator" class="pd-draft-resize" aria-orientation="horizontal" aria-controls="pdDraftArea" aria-valuemin="15" aria-valuemax="75" aria-label="${L('调整输入区高度', 'Resize input area')}" title="${L('上下拖动调整输入区，双击恢复 30%', 'Drag to resize the input area; double-click for 30%')}"></button>
      <div class="pdrow pddraftrow" id="pdDraftArea"><div class="pdpara"><textarea id="pdDraft" rows="3" placeholder="${L("Enter 发送这一段，Shift+Enter 换行；点击下方空白写下一段。", "Enter sends this paragraph; Shift+Enter adds a line. Click below to write the next paragraph.")}"></textarea></div>
      <div class="pdnotes"><div class="atts pdatts"></div><button type="button" class="pdattach" data-pdattach title="${L("附上图片或文档（也可以粘贴或拖进来）", "Attach images or documents (or paste / drop them)")}">📎 ${L("附件", "Attach")}</button>${pdEffortControl()}${pdModelControl()}<button type="button" class="pdsend" data-pdsend>${L("发送", "Send")}</button></div></div></div>`;
    pdBindDraftSize(box.querySelector(".pdpaper"));
    const ta = box.querySelector("#pdDraft");
    ta._pdDraftKey = pdDraftKey();
    try { ta.value = pdPendingDrafts.get(ta._pdDraftKey) ?? localStorage.getItem(ta._pdDraftKey) ?? ""; } catch {}
    pdWire(ta); pdAttWire(box); if (pdParts.has(pdChoiceKey())) pdRenderParts(ta);
    if (pdVisible() && document.activeElement === document.body) {
      (box.querySelector('textarea[data-part]') || ta).focus({preventScroll:true});
    }
  }
  const shortcuts = box.querySelector('.pd-defaults');
  if (shortcuts) {
    const html = pdConversationControl();
    if (shortcuts.outerHTML !== html) shortcuts.outerHTML = html;
  }
  const history = box.querySelector(".pdhistory");
  pdScrollBind(history);
  pdRefreshDrafts();
  const rows = pdModel();
  const sig = JSON.stringify([rows, [...PD.open]]);
  if (sig === PD.sig) { pdScrollButton(history); return; } PD.sig = sig;
  const anchor = pdEditorAnchor(history);
  const list = box.querySelector(".pdrows");
  // Updating another task must not detach the row under the pointer.
  const existing = new Map(Array.from(list.children, el => [el.dataset.pdrow, el]));
  rows.forEach((row, i) => {
    const id = String(row.id || ''), html = pdRowHtml(row);
    let el = existing.get(id);
    existing.delete(id);
    if (!el || el.pdMarkup !== html) {
      const template = document.createElement('template');
      template.innerHTML = html;
      const next = template.content.firstElementChild;
      el?.replaceWith(next);
      el = next; el.pdMarkup = html;
    }
    if (el !== list.children[i]) list.insertBefore(el, list.children[i] || null);
    const note = row.notes[0];
    el.pdAnswer = pdPreviewText(note);
    el.pdRun = pdPreviewRun(note, row);
  });
  for (const el of existing.values()) el.remove();
  if (!rows.length) list.innerHTML = `<div class="pdempty">${L("在下方写下需求；点击任务入口切换到对应对话。", "Write below to assign a task to this category's conversations.")}</div>`;
  if (anchor) {
    pdRestoreEditor(history, anchor);
    if (!history._pdScroll.bottom) history._pdScroll.top = history.scrollTop;
  }
  pdScrollRestore(history);
  window.answerPreview?.refreshOpenRow();
};
const pdFit = (ta) => {
  const style = getComputedStyle(ta), signature = [ta.value, ta.clientWidth, style.font, style.lineHeight].join('\0');
  if (ta._pdFitSignature === signature) return;
  ta._pdFitSignature = signature;
  // Measure out of flow: shrinking the live textarea temporarily clamps its parent's scroll position.
  const probe = ta.cloneNode(false);
  probe.setAttribute('aria-hidden', 'true');
  probe.tabIndex = -1; probe.value = ta.value;
  Object.assign(probe.style, {position:'absolute', visibility:'hidden', pointerEvents:'none', height:'0px', minHeight:'0px', width:style.width});
  ta.parentNode.appendChild(probe);
  const height = Math.max(72, probe.scrollHeight + (ta.offsetHeight - ta.clientHeight));
  probe.remove();
  if (ta.style.height !== height + 'px') ta.style.height = height + 'px';
};
function pdEditorAnchor(box) {
  const input = document.activeElement;
  return box.contains(input) && input?.matches('textarea') ? {input, top:input.getBoundingClientRect().top} : null;
}
function pdRestoreEditor(box, anchor) {
  if (!anchor?.input.isConnected) return;
  const delta = anchor.input.getBoundingClientRect().top - anchor.top;
  if (Math.abs(delta) >= 1) box.scrollTop += delta;
}
// Read the live composers, including IME text and programmatic clears after sending.
// Drafts remain local previews: never write them to history or dispatch them to an agent.
function pdDraftRows() {
  const host = pmHost(), rows = [];
  if (!PM.name || typeof host.stGroupOf !== 'function') return rows;
  for (const n of host.ST?.nodes || []) {
    if (n.type !== 'win' || n.managerProject || n.key?.startsWith('chat:pm-')) continue;
    try {
      const frame = n.el?.querySelector('iframe[src]'), state = frame?.contentWindow?.S;
      if (!state || state.uid !== S.uid || (state.chat && n.key && state.chat !== n.key)) continue;
      const text = frame.contentDocument?.querySelector('#chatText')?.value || '';
      if (text.trim() && host.stGroupOf(n)?.id === 'pj:' + PM.name) rows.push({id:n.id, key:n.key, text, title:pdTitle(n.key)});
    } catch {} // inaccessible or unloading frames have no preview
  }
  return rows;
}
function pdRefreshDrafts() {
  if (S.stageDormant || S.stageMotion || globalThis.liveInputDelay?.() || !pdVisible()) return;
  const box = document.querySelector('#pmdoc .pdhistory'), list = box?.querySelector('.pdpreviews');
  if (!list) return;
  const anchor = pdEditorAnchor(box);
  const rows = pdDraftRows();
  const wanted = new Set(rows.map(r => r.id));
  for (const el of list.querySelectorAll('[data-pdpreview]')) {
    if (!wanted.has(el.dataset.pdpreview)) {
      const source = pdDraftSource(el.dataset.pdpreview), input = el.querySelector('[data-pdedit]');
      if (el.contains(document.activeElement) && source) {
        if (!input._pdComposing && input.value !== source.input.value) input.value = source.input.value;
      } else el.remove();
    }
  }
  for (const r of rows) {
    let el = [...list.children].find(e => e.dataset.pdpreview === r.id);
    if (!el) {
      el = document.createElement('div'); el.className = 'pdrow'; el.dataset.pdpreview = r.id;
      el.innerHTML = `<div class="pdpara"><textarea data-pdedit rows="2"></textarea></div><div class="pdnotes"><div class="pdnote draft"><div class="pdnh"><span class="pdst">✎</span><span class="pdnt"></span><button type="button" data-pddraftsend>${L('发送', 'Send')}</button></div></div></div>`;
      list.appendChild(el);
    }
    const input = el.querySelector('[data-pdedit]');
    if (input.value !== r.text && !input._pdComposing) input.value = r.text;
    const label = L('未发送 · ', 'Unsent · ') + r.title;
    if (input.getAttribute('aria-label') !== label) {
      input.setAttribute('aria-label', label);
      el.querySelector('.pdnt').textContent = label;
    }
    pdFit(input);
  }
  if (anchor) pdRestoreEditor(box, anchor);
  // The content ResizeObserver follows the bottom when a draft actually changes height.
}
function pdDraftSource(id) {
  const host = pmHost(), n = host.ST?.nodes.find(n => n.id === id);
  if (!n || n.managerProject || host.stGroupOf?.(n)?.id !== 'pj:' + PM.name) return null;
  try {
    const w = n.el?.querySelector('iframe')?.contentWindow, input = w?.document.querySelector('#chatText');
    if (!input || w.S?.uid !== S.uid || (w.S.chat && n.key && w.S.chat !== n.key)) return null;
    return {w, input};
  } catch { return null; }
}
function pdEditDraft(input) {
  const source = pdDraftSource(input.closest('[data-pdpreview]').dataset.pdpreview);
  if (!source) return;
  source.input.value = input.value; source.w.S.chatDraft = input.value;
  source.input.dispatchEvent(new source.w.Event('input', {bubbles:true}));
  pdFit(input);
}
document.addEventListener('input', e => { if (e.target.matches?.('[data-pdedit]')) pdEditDraft(e.target); });
document.addEventListener('compositionstart', e => { if (e.target.matches?.('[data-pdedit]')) e.target._pdComposing = true; });
document.addEventListener('compositionend', e => { if (e.target.matches?.('[data-pdedit]')) { e.target._pdComposing = false; pdEditDraft(e.target); } });
document.addEventListener('click', async e => {
  const button = e.target.closest('[data-pddraftsend]'); if (!button || button.disabled) return;
  const row = button.closest('[data-pdpreview]'), source = pdDraftSource(row.dataset.pdpreview);
  if (!source) return;
  pdEditDraft(row.querySelector('[data-pdedit]'));
  button.disabled = true;
  try {
    const send = source.w.S.lineView ? source.w.lineSend : source.w.S.imp ? source.w.impSend : source.w.chatSend;
    await send?.call(source.w);
  } catch (err) { toast(err.message); }
  finally { button.disabled = false; if (!source.input.value.trim()) row.remove(); pdRefreshDrafts(); }
});
setInterval(pdRefreshDrafts, 150);
function pdFenceOpen(line) {
  let m;
  if ((m = line.match(/^ {0,3}(<{3,})[ \t]*$/))) return { ch: '<', len: m[1].length };
  if ((m = line.match(/^ {0,3}(`{3,})[^`]*$/))) return { ch: '`', len: m[1].length };
  if ((m = line.match(/^ {0,3}(~{3,}).*$/))) return { ch: '~', len: m[1].length };
  return null;
}
function pdFenceClose(line, fence) {
  const re = fence.ch === '<' ? /^ {0,3}(>{3,})[ \t]*$/ : fence.ch === '`' ? /^ {0,3}(`{3,})[ \t]*$/ : /^ {0,3}(~{3,})[ \t]*$/;
  const m = line.match(re);
  return !!(m && m[1].length >= fence.len);
}
function pdBlankGaps(v) {
  const src = String(v || ''), gaps = [];
  let pos = 0, fence = null, gapStart = -1;
  while (pos <= src.length) {
    const nl = src.indexOf('\n', pos), end = nl < 0 ? src.length : nl;
    const line = src.slice(pos, end).replace(/\r$/, '');
    const blank = !fence && /^[ \t]*$/.test(line);
    if (blank) {
      if (gapStart < 0 && pos > 0) gapStart = pos - 1; // include the preceding '\n'
    } else {
      if (gapStart >= 0) { gaps.push({ index: gapStart, length: pos - gapStart }); gapStart = -1; }
      if (fence) { if (pdFenceClose(line, fence)) fence = null; }
      else fence = pdFenceOpen(line);
    }
    if (nl < 0) break;
    pos = nl + 1;
  }
  if (gapStart >= 0) gaps.push({ index: gapStart, length: src.length - gapStart });
  return gaps;
}
function pdSplitByBlankGaps(v) {
  const src = String(v || ''), gaps = pdBlankGaps(src), chunks = [];
  let start = 0;
  for (const g of gaps) { chunks.push(src.slice(start, g.index)); start = g.index + g.length; }
  chunks.push(src.slice(start));
  return { chunks, gaps };
}
function pdUnwrapPasteFences(v) {
  const lines = String(v || '').replace(/\r\n?/g, '\n').split('\n'), out = [];
  let codeFence = null, pasteLen = 0, pasteOpen = '', pasteBuf = [];
  for (const line of lines) {
    if (pasteLen) {
      if (pdFenceClose(line, { ch: '<', len: pasteLen })) { out.push(...pasteBuf); pasteLen = 0; pasteOpen = ''; pasteBuf = []; }
      else pasteBuf.push(line);
      continue;
    }
    if (codeFence) {
      out.push(line);
      if (pdFenceClose(line, codeFence)) codeFence = null;
      continue;
    }
    const opened = pdFenceOpen(line);
    if (opened && opened.ch === '<') { pasteLen = opened.len; pasteOpen = line; pasteBuf = []; }
    else { if (opened) codeFence = opened; out.push(line); }
  }
  if (pasteLen) out.push(pasteOpen, ...pasteBuf);
  return out.join('\n');
}
function pdInsideFence(v, offset) {
  const before = String(v || '').slice(0, Math.max(0, offset)).replace(/\r\n?/g, '\n');
  let fence = null;
  for (const line of before.split('\n')) {
    if (fence) { if (pdFenceClose(line, fence)) fence = null; }
    else fence = pdFenceOpen(line);
  }
  return !!fence;
}
function pdWrapPastedText(plain, fullText, selStart, selEnd) {
  const norm = String(plain || '').replace(/\r\n?/g, '\n');
  const trimmed = norm.trim();
  if (!/\n[ \t]*\n/.test(trimmed)) return null;
  if (!pdBlankGaps(trimmed).length) return null;
  if (pdInsideFence(fullText, selStart)) return null;
  const body = norm.replace(/^\n+|\n+$/g, '');
  let k = 3;
  for (const line of body.split('\n')) {
    const m = line.match(/^ {0,3}(<{3,}|>{3,})[ \t]*$/);
    if (m) k = Math.max(k, m[1].length + 1);
  }
  const before = String(fullText || '').slice(0, selStart), after = String(fullText || '').slice(selEnd);
  const pre = before && !before.endsWith('\n') ? '\n' : '';
  const post = after && !after.startsWith('\n') ? '\n' : '';
  return `${pre}${'<'.repeat(k)}\n${body}\n${'>'.repeat(k)}${post}`;
}
function pdInsertText(el, text, start, end) {
  const prev = el.value;
  if (typeof document !== 'undefined' && typeof document.execCommand === 'function') {
    try {
      el.focus?.();
      el.setSelectionRange?.(start, end);
      if (document.execCommand('insertText', false, text) && el.value !== prev) return;
    } catch {}
  }
  if (typeof el.setRangeText === 'function') el.setRangeText(text, start, end, 'end');
  else {
    el.value = prev.slice(0, start) + text + prev.slice(end);
    el.setSelectionRange?.(start + text.length, start + text.length);
  }
}
function pdSelectedRange(ta) {
  if (!ta || ta.selectionStart == null || ta.selectionEnd == null || ta.selectionEnd <= ta.selectionStart) return null;
  const raw = String(ta.value || '').slice(ta.selectionStart, ta.selectionEnd);
  if (!raw.trim()) return null;
  return { start: ta.selectionStart, end: ta.selectionEnd, text: raw.trim() };
}
function pdWire(ta) {
  ta.addEventListener("input", () => pdSaveDraft(ta));
  ta.addEventListener("blur", pdFlushDrafts);
  ta.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229 || e.repeat || e.key !== "Enter") return;
    if (!e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) { // Enter: selection if any, else current paragraph
      e.preventDefault();
      const sel = pdSelectedRange(ta);
      if (sel) { pdTake(ta, sel.end, sel.start); pdSend(pdUnwrapPasteFences(sel.text)); return; }
      const p = pdParaAt(ta.value, ta.selectionStart); if (!p.text) return;
      pdTake(ta, p.end, p.start); pdSend(pdUnwrapPasteFences(p.text)); return;
    }
    if (e.metaKey || e.ctrlKey) {
      e.preventDefault();
      const sel = pdSelectedRange(ta);
      if (sel) { pdTake(ta, sel.end, sel.start); pdSend(pdUnwrapPasteFences(sel.text)); return; }
      const t = ta.value.trim(); if (t) { pdTake(ta, ta.value.length); pdSend(pdUnwrapPasteFences(t)); }
    }
  });
}
/* Attachments of the next send: pictures and documents go with every task it is split into (agents/ask takes them). */
const pdParts = new Map();
function pdRenderPartFiles(input, part) {
  let pics = input.nextElementSibling;
  if (!pics?.matches('.atts')) pics = null;
  if (!part.files.length) { pics?.remove(); return; }
  if (!pics) {
    pics = document.createElement('div'); pics.className = 'atts'; input.after(pics);
  }
  pics.innerHTML = part.files.map((a,i)=>`<span class="att">${a.type.startsWith('image/') && a.data ? `<img src="${esc(a.data)}" alt="${esc(a.name)}">` : esc(a.name)}<button type="button" data-pdremove="${i}" data-part-index="${input.dataset.part}" aria-label="${L('移除附件','Remove attachment')}">×</button></span>`).join('');
}
function pdRenderParts(ta, focus = 0, caret = null) {
  const parts = pdParts.get(pdChoiceKey());
  let list = ta.parentElement.querySelector('.pd-parts');
  if (!parts?.length) { list?.remove(); ta.hidden = false; return; }
  ta.hidden = true;
  if (!list) { list = document.createElement('div'); list.className = 'pd-parts'; ta.after(list); }
  list.replaceChildren();
  for (const [index, part] of parts.entries()) {
    const input = document.createElement('textarea');
    input.rows = 1; input.value = part.text; input.dataset.part = index;
    input.setAttribute('aria-label', L('草稿段落','Draft paragraph'));
    list.append(input);
    pdRenderPartFiles(input, part);
    if (index === focus && caret !== null) { input.focus(); input.setSelectionRange(caret,caret); }
  }
}
function pdSyncParts(ta,parts, flush = false) {
  ta.value = parts.map(p=>p.text).join('\n\n');
  pdSaveDraft(ta, flush);
}
function pdSendParts(ta,index) {
  const parts = pdParts.get(pdChoiceKey());
  if (!parts) return false;
  const selected = index == null ? parts : parts.slice(index,index+1);
  if (selected.some(p=>p.files.some(a=>!a.data))) { toast(L('附件正在读取','Loading attachment')); return true; }
  if (selected.some(p=>p.files.length && !p.text.trim())) { toast(L('请在附图所在段落输入文字','Add text to the paragraph with the attachment')); return true; }
  const used = selected.filter(p=>p.text.trim());
  if (!used.length) return true;
  const images=[], files=[];
  used.forEach((p,paragraph)=>p.files.forEach(a=>(a.type.startsWith('image/') ? images : files).push({name:a.name,data:a.data,paragraph})));
  const remaining = parts.filter(p=>!selected.includes(p));
  pdSyncParts(ta,remaining,true);
  if (remaining.some(p=>p.files.length)) pdParts.set(pdChoiceKey(),remaining);
  else pdParts.delete(pdChoiceKey());
  pdRenderParts(ta,Math.max(0,Math.min(index || 0,remaining.length-1)),0);
  if (!ta.hidden) ta.focus();
  pdSend(used.map(p=>pdUnwrapPasteFences(p.text).trim()).join('\n\n'),{images,files}); return true;
}
function pdAttWire(box) {
  if (box._pdAtt) return; box._pdAtt = true;
  const ta = box.querySelector('#pdDraft');
  let active = 0;
  function add(files, fromPaste = false) {
    const key = pdChoiceKey();
    let parts = pdParts.get(key);
    let caret = null;
    if (!parts) {
      const { chunks, gaps: allGaps } = pdSplitByBlankGaps(ta.value);
      const gaps = allGaps.filter(m=>m.index+m.length<=ta.selectionStart);
      active = gaps.length;
      const last = gaps.at(-1);
      if (fromPaste) caret = ta.selectionStart - (last ? last.index + last.length : 0);
      parts = chunks.map(text=>({text,files:[]}));
    }
    active = Math.min(active,parts.length-1);
    const part = parts[active];
    const previousCount = part.files.length;
    for (const file of [...files].slice(0,Math.max(0,6-parts.reduce((n,p)=>n+p.files.length,0)))) {
      if (file.size>20e6) { toast(L('附件超过 20 MB','Attachment exceeds 20 MB')); continue; }
      const item = {name:file.name || 'pasted.png',type:file.type || 'application/octet-stream'};
      part.files.push(item);
      const reader = new FileReader();
      reader.onload = ()=>{item.data=reader.result; finishRead(item);};
      reader.onerror = ()=>{finishRead(item, true); toast(L('读取附件失败','Could not read attachment'));};
      reader.readAsDataURL(file);
    }
    if (part.files.length === previousCount) return;
    if (!pdParts.has(key)) {
      pdParts.set(key,parts);
      pdRenderParts(ta,active,caret);
    } else {
      const input = box.querySelector(`textarea[data-part="${active}"]`);
      pdRenderPartFiles(input, part);
      if (fromPaste) input.focus();
    }

    function finishRead(item, failed = false) {
      // Editing can split or merge paragraphs while the clipboard image is loading.
      const current = pdParts.get(key);
      const index = current?.findIndex(p=>p.files.includes(item)) ?? -1;
      if (index < 0) return;
      const owner = current[index];
      if (failed) owner.files.splice(owner.files.indexOf(item),1);
      if (key !== pdChoiceKey()) return;
      const input = document.querySelector(`#pmdoc textarea[data-part="${index}"]`);
      if (input) pdRenderPartFiles(input, owner);
    }
  }
  box.addEventListener('focusin',e=>{if(e.target.matches('textarea[data-part]'))active=Number(e.target.dataset.part);});
  box.addEventListener('input',e=>{
    const input=e.target;if(!input.matches('textarea[data-part]'))return;
    const parts=pdParts.get(pdChoiceKey()), i=Number(input.dataset.part), part=parts[i];
    part.text=input.value;
    const { chunks, gaps: allGaps } = pdSplitByBlankGaps(input.value);
    if (chunks.length>1 && !e.isComposing) {
      const next=allGaps.filter(m=>m.index+m.length<=input.selectionStart);
      const offset=next.length ? next.at(-1).index+next.at(-1).length : 0;
      const keep=chunks.findIndex(text=>text.trim());
      parts.splice(i,1,...chunks.map((text,j)=>({text,files:j===Math.max(0,keep)?part.files:[]})));
      pdRenderParts(ta,i+next.length,input.selectionStart-offset);
    }
    pdSyncParts(ta,parts);
  });
  box.addEventListener('keydown',e=>{
    if (!e.target.matches('textarea[data-part]')) return;
    const input=e.target, i=Number(input.dataset.part), parts=pdParts.get(pdChoiceKey());
    if (e.key==='Backspace' && i>0 && input.selectionStart===0 && input.selectionEnd===0 && !e.isComposing) {
      e.preventDefault();
      const before=parts[i-1], caret=before.text.length;
      before.text+=parts[i].text; before.files.push(...parts[i].files); parts.splice(i,1);
      pdSyncParts(ta,parts); pdRenderParts(ta,i-1,caret); return;
    }
    if (e.key!=='Enter' || e.isComposing || e.keyCode===229 || e.repeat) return;
    if (!e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) {
      const sel = pdSelectedRange(input);
      if (sel && sel.text !== input.value.trim()) {
        e.preventDefault();
        pdTake(input, sel.end, sel.start);
        parts[i].text = input.value;
        pdSyncParts(ta, parts);
        pdSend(pdUnwrapPasteFences(sel.text));
        return;
      }
    }
    if(e.ctrlKey || e.metaKey || (!e.shiftKey && !e.altKey)){e.preventDefault();pdSendParts(ta,e.metaKey||e.ctrlKey?null:Number(e.target.dataset.part));}
  });
  box.addEventListener('paste',e=>{
    const files = [...(e.clipboardData?.files || [])];
    if (!files.length) {
      for (const item of e.clipboardData?.items || []) {
        const file = item.kind === 'file' && item.getAsFile();
        if (file) files.push(file);
      }
    }
    const images = files.filter(file => file.type.startsWith('image/'));
    const preview = images.length && e.target.closest?.('[data-pdpreview]');
    if (preview && images.length) {
      const source = pdDraftSource(preview.dataset.pdpreview);
      if (source) {
        e.preventDefault();
        source.w.addFiles(images);
      }
      return;
    }
    if (!e.target.matches('#pdDraft,textarea[data-part]')) return;
    const plain = e.clipboardData?.getData('text/plain') || '';
    if (files.length && (!plain || files.some(f=>f.type.startsWith('image/')))) {
      e.preventDefault();
      add(files, true);
      return;
    }
    if (!plain) return;
    const el = e.target;
    const start = el.selectionStart ?? el.value.length, end = el.selectionEnd ?? start;
    const wrapped = pdWrapPastedText(plain, el.value, start, end);
    if (!wrapped) return;
    e.preventDefault();
    pdInsertText(el, wrapped, start, end);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    if (typeof toast === 'function') toast(L("已将粘贴的多段内容合并为单条输入（删去 <<< >>> 可拆分）", "Kept pasted paragraphs as one input (remove <<< >>> to split)"));
  });
  box.addEventListener('dragover',e=>{if([...e.dataTransfer.types].includes('Files')){e.preventDefault();e.stopPropagation();}});
  box.addEventListener('drop',e=>{if(e.dataTransfer?.files.length){e.preventDefault();e.stopPropagation();if(e.target.matches('textarea[data-part]'))active=Number(e.target.dataset.part);document.body.classList.remove('dropping');add(e.dataTransfer.files);}});
  box.addEventListener('click',e=>{
    if(e.target.closest('[data-pdattach]')){const picker=document.createElement('input');picker.type='file';picker.multiple=true;picker.onchange=()=>add(picker.files);picker.click();}
    const btn=e.target.closest('[data-pdremove]');
    if(btn){
      const index = Number(btn.dataset.partIndex), part = pdParts.get(pdChoiceKey())[index];
      part.files.splice(Number(btn.dataset.pdremove),1);
      pdRenderPartFiles(box.querySelector(`textarea[data-part="${index}"]`), part);
    }
  });
}
// Reuse the trailing empty paragraph; repeated blank clicks must not add empty rows.
function pdNextParagraph(ta) {
  const parts = pdParts.get(pdChoiceKey());
  if (parts?.length) {
    if (parts.at(-1).text.trim() || parts.at(-1).files.length) parts.push({text:'',files:[]});
    pdSyncParts(ta,parts);
    pdRenderParts(ta,parts.length-1,parts.at(-1).text.length);
    ta.parentElement.querySelector('.pd-parts textarea:last-of-type')?.scrollIntoView({block:'nearest'});
  } else {
    if (ta.value.trim() && !/\n[^\S\n]*\n\s*$/.test(ta.value)) ta.value += '\n\n';
    ta.dispatchEvent(new Event('input',{bubbles:true}));
    ta.focus({preventScroll:true});
    ta.setSelectionRange(ta.value.length,ta.value.length);
    ta.scrollIntoView({block:'nearest'});
  }
}
function pdParaAt(v, c) {                            // paragraphs are separated by blank lines outside fenced blocks
  let start = 0;
  for (const gap of pdBlankGaps(v)) {
    const next = gap.index + gap.length;
    if (c < next || (c === next && !v.slice(next).trim())) {
      return {start, end:gap.index, text:v.slice(start, gap.index).trim()};
    }
    start = next;
  }
  return {start, end:v.length, text:v.slice(start).trim()};
}
function pdTake(ta, end, start = 0) {
  let left = ta.value.slice(0, start);
  const right = ta.value.slice(end).replace(/^\n(?:[^\S\n]*\n)*/, '');
  if (!right) left = left.replace(/\n(?:[^\S\n]*\n)*$/, '');
  ta.value = left + right;
  ta.setSelectionRange(left.length, left.length);
  pdSaveDraft(ta, true);
}

function pdWorkerChoice() {
  const effort = pdSelectedEffort(), model = pdChosenModel();
  return {...(effort ? {effort} : {}),
    ...(model ? {agent:model.agent, model:pdRequestModel(model, effort), manager_manual_model:true} : {})};
}
let pdSubmissionId = 0;
async function pdSend(text, at = {images:[],files:[]}) {
  text = pdUnwrapPasteFences(text).trim();
  const key = pdKey(); if (!key || !text) return;
  const {agent, model, effort} = pdWorkerChoice();
  const p = { id: "p" + ++pdSubmissionId, key, uid:S.uid, text,
    body:{conversation:key, text, images:at.images, files:at.files, effort:effort || 'auto',
      ...(agent ? {manager_manual_model:true, manager_agent:agent, manager_model:model} : {})},
    phase:L("正在分配…", "Assigning…") };
  PD.pending.push(p);
  pdRender();
  return pdSubmitPending(p);
}
function pdRetry(id) {
  const p = PD.pending.find(p => p.id === id && p.key === pdKey() && p.uid === S.uid);
  if (!p?.error) return;
  const {agent, model, effort} = pdWorkerChoice();
  const next = {...p.body, effort:effort || 'auto'};
  if (agent) {
    next.manager_manual_model = true;
    next.manager_agent = agent;
    next.manager_model = model;
  } else {
    delete next.manager_manual_model;
    delete next.manager_agent;
    delete next.manager_model;
  }
  p.body = next;
  return pdSubmitPending(p);
}
async function pdSubmitPending(p) {
  delete p.error;
  pdRender();
  let result;
  try {
    result = await api(`/v1/users/${p.uid}/chats/manager-submit`, {body:p.body});
  } catch (err) {
    p.error = err.message || L('提交失败', 'Submission failed');
    pdRender();
    return;
  }
  PD.pending = PD.pending.filter(x => x !== p);
  if (p.key !== pdKey() || p.uid !== S.uid) return;
  if (result.defaults && PM.data) PM.data.defaults = result.defaults;
  const entry = result.entry;
  if (entry.run) {
    const turns = (S.chatTurns ||= {})[p.key] ||= [];
    if (!turns.some(t => t.run === entry.run && t.role === 'user')) {
      turns.push({role:'user', run:entry.run, text:p.text, at:entry.at, manager_pictures:result.manager_pictures});
    }
    const entries = (S.chatDispatch ||= {})[p.key] ||= [];
    if (!entries.some(e => e.run === entry.run)) entries.push(entry);
    pdRender();
  }
  try { await loadChat(p.key, {force:true}); boardRefresh(p.key); }
  catch (err) { toast(err.message); }
  pdRender();
}
// The normal manager composer uses the same dispatch policy as its document input.
const pdOriginalSend = chatSend;
chatSend = async function (...args) {
  if (!String(S.chat || '').startsWith('chat:pm-')) return pdOriginalSend(...args);
  const input=document.querySelector('#chatText'), text=input?.value.trim();
  if (!text) return;
  input.value=''; S.chatDraft='';
  const at = takeAtts(); rerenderComposer();
  return pdSend(text, at);
};
window.pdBeside = function (key, run, find) {       // the conversation stands right beside the manager on the stage, at the input it is about
  const host = pmHost(); if (!key) return;
  const source = typeof pmSourceKey === 'function' ? pmSourceKey() : pdKey();
  host.document.querySelector('#pmfullscreen')?._close?.();
  if (typeof Q !== 'undefined' && Q.get('pmpanel') && host === window.parent && host.S?.view === 'chats')
    return host.pjGo(key, run || '', find || '');
  if (typeof host.stBringBeside === 'function') {
    if (host.S?.view !== 'stage') host.show?.('stage');
    const n = host.stBringBeside(key, source);
    if (run || find) pdJumpIn(host, key, run, find);
    return n;
  }
  return run || find ? pjGo(key, run || "", find || "") : mgGo(key);
};
// Once its page has loaded, scroll the conversation to that input (pjJump, app-project.js): by its run, else by its first words.
// Looked at again a few times, as a page still loading re-renders.
function pdJumpIn(host, key, run, find) {
  let tries = 0, found = 0;
  const go = () => {
    let ok = false;
    try {
      const n = host.ST.nodes.find((x) => x.type === "win" && x.key === key);
      ok = !!n?.el?.querySelector("iframe")?.contentWindow?.pjJump?.(run || "", find || "", found > 0);
    } catch {}
    if (ok) { if (++found < 4) setTimeout(go, 800); return; }
    if (++tries < 30) setTimeout(go, 400);
  };
  setTimeout(go, 300);
}

// Resolve the exact question before branching, so later replies never enter the edit branch.
function pdEditPoint(turns, run, find) {
  let i = run ? turns.findIndex(t => t.role === "user" && t.run === run) : -1;
  if (i < 0 && find) i = turns.findIndex(t => t.role === "user" && String(t.text || "").startsWith(find));
  if (i < 0) return null;
  const previous = turns.slice(0, i).reverse().find(t => t.role !== "user" && t.run);
  return { upto: previous?.run || "0", text: turns[i].text || "" };
}
async function pdWaitFor(read) {
  for (let i = 0; i < 120; i++) {
    const value = read(); if (value) return value;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error(L("对话尚未加载完成，请稍后重试", "Conversation is still loading. Please retry."));
}
function pdContinueButtons(key, busy) {
  document.querySelectorAll('[data-pdcontinue]').forEach(b => {
    if (b.dataset.pdcontinue !== key) return;
    b.disabled = busy; b.setAttribute('aria-busy', String(busy));
    b.textContent = busy ? L('正在打开…', 'Opening…') : L('继续对话', 'Continue conversation');
  });
}
// Focus only after the original conversation has loaded. Never replace its
// draft, branch it, or send a new task merely because the user opens a reply.
function pdFocusComposer(w, key, uid) {
  if (w?.S?.uid !== uid || w.S.chat !== key || w.S.view !== 'chats') return false;
  if (w.S.chatLoadErrors?.[key]) throw new Error(w.S.chatLoadErrors[key]);
  if (!w.S.chatTurns?.[key] || w.S.chatLoads?.[key]) return false;
  const manager = key.startsWith('chat:pm-');
  const input = (manager && w.document.querySelector('.pd-parts textarea')) || w.document.querySelector(manager ? '#pdDraft' : '#chatText');
  if (!input || input.disabled || !input.getClientRects().length) return false;
  if (manager) input.scrollIntoView({block:'nearest'});
  else {
    const history = w.document.querySelector('#cdlg');
    if (history) history.scrollTop = history.scrollHeight;
  }
  input.focus({preventScroll:true});
  input.setSelectionRange(input.value.length, input.value.length);
  return true;
}
// Native manager windows open separate web views through the existing bridge.
// A short-lived focus request also reaches a newly created view after it loads,
// without requiring a desktop update or affecting other conversations' focus.
const pdNativeContinueKey = 'pga_continue_chat';
let pdNativeFocusing = '', pdContinueIntent = 0;
function pdTakeNativeContinue() {
  if (!window.PGA_NATIVE?.float || window.PGA_NATIVE.manager) return;
  let raw, request;
  try { raw = localStorage.getItem(pdNativeContinueKey); request = JSON.parse(raw); } catch { return; }
  if (!request || !Number.isFinite(request.at) || request.key !== pdKey() || Date.now() - request.at > 15000 || raw === pdNativeFocusing) return;
  pdNativeFocusing = raw;
  void pdWaitFor(() => {
    if (localStorage.getItem(pdNativeContinueKey) !== raw || Date.now() - request.at > 15000 || S.uid && S.uid !== request.uid) return true;
    return pdFocusComposer(window, request.key, request.uid);
  }).catch(err => toast(err.message)).finally(() => {
    try { if (localStorage.getItem(pdNativeContinueKey) === raw) localStorage.removeItem(pdNativeContinueKey); } catch {}
    if (pdNativeFocusing === raw) pdNativeFocusing = '';
  });
}
window.addEventListener?.('storage', e => { if (e.key === pdNativeContinueKey) pdTakeNativeContinue(); });
if (window.PGA_NATIVE?.float && !window.PGA_NATIVE.manager) setTimeout(pdTakeNativeContinue, 0);
async function pdContinue(key) {
  const uid = S.uid, id = uid + ':' + key;
  if (!key || pdContinuing.has(id)) return;
  const intent = ++pdContinueIntent;
  pdContinuing.add(id); pdContinueButtons(key, true);
  try {
    if (key === pdKey() && pdFocusComposer(window, key, uid)) return;
    if (window.PGA_NATIVE?.manager) {
      try { localStorage.setItem(pdNativeContinueKey, JSON.stringify({uid, key, at:Date.now(), intent})); } catch {}
    }
    const host = pmHost(), node = pdBeside(key);
    // The desktop manager's navigation bridge opens/focuses a native window.
    if (!node && window.PGA_NATIVE?.manager) return;
    await pdWaitFor(() => {
      if (S.uid !== uid || intent !== pdContinueIntent) return true;
      const n = node || host.ST?.nodes?.find(n => n.type === 'win' && n.key === key);
      if (n) {
        if (!host.ST?.nodes?.includes(n)) return true;
        return pdFocusComposer(n.el?.querySelector('iframe')?.contentWindow, key, uid);
      }
      return pdFocusComposer(host, key, uid);
    });
  } catch (err) { toast(err.message); }
  finally { pdContinuing.delete(id); if (S.uid === uid) pdContinueButtons(key, false); }
}
const pdEditing = new Set();
async function pdEditBranch(key, run, find) {
  const id = JSON.stringify([key, run, find]);
  if (pdEditing.has(id)) return;
  pdEditing.add(id);
  try {
    const host = pmHost(), n = pdBeside(key);
    if (!n || typeof host.stBranchAt !== "function") throw new Error(L("请在台面中打开管理员后重试", "Open the manager on the stage and retry."));
    const turns = await pdWaitFor(() => {
      const cw = n.el?.querySelector("iframe")?.contentWindow;
      return cw?.S?.chat === key && cw.S.chatTurns?.[key];
    });
    const point = pdEditPoint(turns, run, find);
    if (!point) throw new Error(L("未找到这条输入，暂时无法从这里修改", "Could not locate this input to edit."));
    const child = await host.stBranchAt(n, key, point.upto);
    if (!child) return;
    const cw = await pdWaitFor(() => {
      const w = child.el?.querySelector("iframe")?.contentWindow;
      return w?.S?.chat === child.key && w.S.chatTurns?.[child.key] && w.document.querySelector("#chatText") && w;
    });
    const input = cw.document.querySelector("#chatText");
    cw.S.chatDraft = input.value = point.text;
    input.dispatchEvent(new cw.Event("input", { bubbles: true }));
    input.focus(); input.setSelectionRange(input.value.length, input.value.length);
  } catch (err) { toast(err.message); }
  finally { pdEditing.delete(id); }
}
document.addEventListener('keydown', e => {
  if ((e.key === 'Enter' || e.key === ' ') && e.target.matches?.('.pdbar-text[role="button"]')) {
    e.preventDefault();
    e.target.click();
  }
});
let pdClickTimer;
document.addEventListener("click", (e) => {
  if (!pdOn()) return;
  // The whitespace below the document is a writing surface too.
  const box = e.target.closest('#pmdoc');
  const draft = box?.querySelector('.pd-parts textarea:last-of-type') || box?.querySelector('#pdDraft');
  const draftRow = draft?.closest('.pddraftrow');
  const blank = box && (e.target === box || e.target.matches('.pdpaper, .pddraftrow, .pddraftrow > .pdpara, .pd-parts'));
  if (blank && draftRow && e.clientY >= draftRow.getBoundingClientRect().top && !window.getSelection()?.toString()) {
    clearTimeout(pdClickTimer);
    e.preventDefault(); e.stopPropagation();
    pdNextParagraph(box.querySelector('#pdDraft'));
    return;
  }
  const retry = e.target.closest('[data-pdretry]');
  if (retry) { e.preventDefault(); void pdRetry(retry.dataset.pdretry); return; }
  const send = e.target.closest('[data-pdsend]');
  if (send) {
    const ta = document.querySelector('#pdDraft'), text = ta?.value.trim();
    if (pdSendParts(ta,null)) return;
    const sel = pdSelectedRange(ta);
    if (sel) { pdTake(ta, sel.end, sel.start); void pdSend(pdUnwrapPasteFences(sel.text)); return; }
    if (text) { pdTake(ta, ta.value.length); void pdSend(pdUnwrapPasteFences(text)); }
    return;
  }
  const process = e.target.closest('[data-pdprocess]');
  if (process) { e.preventDefault(); const id = process.dataset.pdprocess; PD.open.has(id) ? PD.open.delete(id) : PD.open.add(id); pdRender(); return; }
  const next = e.target.closest('[data-pdcontinue]');
  if (next) {
    clearTimeout(pdClickTimer); e.preventDefault(); e.stopPropagation();
    void pdContinue(next.dataset.pdcontinue); return;
  }
  const more = e.target.closest("[data-pdmore]");
  if (more) { const id = more.dataset.pdmore; PD.open.has(id) ? PD.open.delete(id) : PD.open.add(id); pdRender(); return; }
  const restore = e.target.closest("[data-pdrestore]");
  if (restore) {                                    // an archived task conversation back in the lists (app-recycle.js archived it)
    clearTimeout(pdClickTimer); e.preventDefault(); restore.disabled = true;
    api(`/v1/users/${S.uid}/chats/archive`, { body: { key: restore.dataset.pdrestore, archived: false } })
      .then(() => { toast(L("已恢复，管理员不会再自动归档它", "Restored; the manager will not archive it again")); return pdRefreshActivity(); })
      .catch((err) => { restore.disabled = false; toast(err.message); });
    return;
  }
  const link = e.target.closest('a[data-pdgo]');
  if (link) { clearTimeout(pdClickTimer); e.preventDefault(); pdBeside(link.dataset.pdgo, link.dataset.pdrun, link.dataset.pdfind); return; }
  if (e.target.closest("a, button, textarea, input, select, summary, .pdoriginal, .pd-gallery") || window.getSelection?.()?.toString()) return;
  const go = e.target.closest("[data-pdgo]"); if (!go) return;
  clearTimeout(pdClickTimer);
  const a = go.querySelector("a[data-pdgo]") || go;
  const { pdgo: key, pdrun: run, pdfind: find } = a.dataset;
  if (e.detail >= 2) return;
  const row = go.closest?.('[data-pdrow]');
  const answer = row?.pdAnswer;
  if (answer) {
    if (!e.detail || e.pointerType === 'touch') answerPreview.openRow(row);
    else pdClickTimer = setTimeout(() => { if (row.isConnected && row.matches?.(':hover')) answerPreview.openRow(row); }, 300);
    return;
  }
  pdClickTimer = setTimeout(() => pdBeside(key, run, find), 300);
});
document.addEventListener("dblclick", e => {
  if (!pdOn() || e.target.closest("a, button, textarea, input")) return;
  const para = e.target.closest(".pdpara[data-pdgo]"); if (!para) return;
  clearTimeout(pdClickTimer); e.preventDefault();
  const { pdgo, pdrun, pdfind } = para.dataset;
  void pdEditBranch(pdgo, pdrun, pdfind);
});
// Keep receiving activity while the user types. Only batch background DOM work.
let pdBackgroundTimer;
function pdBackgroundRender() {
  const wait = globalThis.liveInputDelay?.();
  if (wait) {
    if (pdBackgroundTimer == null) pdBackgroundTimer = setTimeout(() => {
      pdBackgroundTimer = null;
      pdBackgroundRender();
    }, wait);
    return;
  }
  if (pdBackgroundTimer != null) clearTimeout(pdBackgroundTimer);
  pdBackgroundTimer = null;
  pdRender();
}
setInterval(() => { if (!S.stageDormant && !S.stageMotion && (pdOn() || PD.renderPending)) pdBackgroundRender(); }, 3000);   // dispatched parts report in via taskState (app-dispatch.js polls them)

const pdActivityRequests = new Map();
// An already running server may still return activity without answer timestamps.
// Read one such conversation per poll and reuse its per-run times on later polls.
const pdLegacyTimes = new Map();
function pdApplyAnswerTimes(rows, uid) {
  let missingKey;
  for (const row of rows) {
    if ('answered_at' in row || row.status !== 'SUCCEEDED' || !row.answer) continue;
    const id = uid + ':' + row.id.split(':steer:')[0];
    if (pdLegacyTimes.has(id)) row.answered_at = pdLegacyTimes.get(id);
    else missingKey = row.key;
  }
  return missingKey;
}
async function pdRefreshActivity() {
  if (S.stageDormant || S.stageMotion || !PM.name || globalThis.liveInputDelay?.() || !pdVisible()) return;
  const name = PM.name, uid = S.uid, key = pdKey(), identity = uid + ':' + name + ':' + key;
  if (pdActivityRequests.has(identity)) return;
  pdActivityRequests.set(identity, true);
  try {
    const rows = await api('/v1/users/' + uid + '/project-activity?project=' + encodeURIComponent(name));
    if (PM.name === name && S.uid === uid && pdKey() === key && pdVisible()) {
      const activity = Array.isArray(rows) ? rows : [];
      const missing = pdApplyAnswerTimes(activity, uid);
      PD.activityKey = identity; PD.activity = activity; pdBackgroundRender();
      if (missing) {
        const chat = await api('/v1/users/' + uid + '/chats/' + encodeURIComponent(missing));
        const times = new Map();
        for (const turn of chat.turns || []) if (turn.role === 'agent') {
          for (const answer of turn.versions?.length ? turn.versions : [turn]) times.set(answer.run, answer.at);
        }
        for (const row of activity) if (row.key === missing && row.status === 'SUCCEEDED' && row.answer) {
          const run = row.id.split(':steer:')[0];
          pdLegacyTimes.set(uid + ':' + run, times.get(run) || null);
        }
        if (PD.activity === activity && S.uid === uid && pdKey() === key && pdVisible()) {
          pdApplyAnswerTimes(activity, uid); pdBackgroundRender();
        }
      }
    }
  } catch (err) { console.warn('Manager activity refresh failed', err); }
  finally { pdActivityRequests.delete(identity); }
}
setInterval(pdRefreshActivity, 1000); // bounded polling also repairs missed updates after reconnecting
