/* ---------------------------------------------------------------- settings → models & API (standardized harness pipeline) */
const MTYPE = {
  openai: "OpenAI 兼容（/chat/completions）",
  anthropic: "Anthropic Messages API",
  claude_cli: "Claude Code CLI（官方 Harness）",
  gemini_cli: "Gemini CLI（官方 Harness）",
  antigravity_cli: "Antigravity CLI（Neon / Carbon）",
  fake: "离线假模型（测试）",
};
const MTIER = {
  1: ["一档 · 轻量", "分类 / 日常"],
  2: ["二档 · 标准", "默认主力"],
  3: ["三档 · 高级", "深度研究"],
};
const MAPPROVAL = [
  ["default", "每次确认（default）"],
  ["auto_edit", "自动编辑（auto_edit）"],
  ["yolo", "完全放行（yolo）"],
];
const MCATS = [
  ["serious", "严肃问题"],
  ["code", "代码"],
  ["quick", "日常快速"],
  ["office", "办公"],
];
const M = { data: null, edit: null, keys: {}, hermes: null, fast: null, fastStatus: "", fastStatusCls: "", models: {}, probes: {}, tested: {}, logins: {}, loginTimer: null, installs: {}, installTimer: null };
const MFAST_EFFORTS = [["", "默认"], ["none", "关闭"], ["minimal", "极低"], ["low", "低"], ["medium", "中"]];

function mIsHarness(type) {
  return (M.data?.harness_types || ["antigravity_cli", "gemini_cli", "claude_cli"]).includes(type);
}
function mHarnessMeta(type) {
  if (type === "antigravity_cli") return { bin: "agy", agent: "antigravity", adapter: "antigravity_local", title: "Antigravity CLI", brand: "Google / Antigravity", placeholder: "agy 或 ~/.local/bin/agy" };
  if (type === "gemini_cli") return { bin: "gemini", agent: "gemini", adapter: "gemini_local", title: "Gemini CLI", brand: "Google", placeholder: "gemini 或 /opt/homebrew/bin/gemini" };
  return { bin: "claude", agent: "claude", adapter: "claude_local", title: "Claude Code CLI", brand: "Claude", placeholder: "claude" };
}
function mDefaultHarness(type, p = {}) {
  const pr = M.data?.presets?.[type]?.harness || {};
  const meta = mHarnessMeta(type);
  return {
    enabled: pr.enabled ?? true,
    agent_id: pr.agent_id || meta.agent,
    adapter: pr.adapter || meta.adapter,
    role: pr.role || p.name || meta.agent,
    command: p.command || pr.command || meta.bin,
    approval_mode: pr.approval_mode || "auto_edit",
    sandbox: !!pr.sandbox,
    mcp: pr.mcp ?? true,
    capabilities: Array.isArray(pr.capabilities) ? [...pr.capabilities] : ["research", "review", "code", "general"],
    categories: Array.isArray(pr.categories) ? [...pr.categories] : ["serious", "code"],
    timeout_s: pr.timeout_s || 600,
    max_turns: pr.max_turns || 30,
    max_concurrent: pr.max_concurrent || 3,
  };
}
function mEnsureHarness(p) {
  if (!mIsHarness(p?.type)) return null;
  if (!p.harness || typeof p.harness !== "object") p.harness = mDefaultHarness(p.type, p);
  if (!p.command) p.command = p.harness.command || mHarnessMeta(p.type).bin;
  return p.harness;
}
function mAddProvider(presetKey) {
  const d = M.data;
  if (!d) return;
  const base = presetKey === "__new" ? "custom" : presetKey;
  let id = base, n = 2;
  while (d.providers[id]) id = base + "-" + n++;
  const pr = d.presets[base] || d.presets.custom;
  d.providers[id] = {
    name: pr.name,
    type: pr.type,
    base_url: pr.base_url || "",
    key_env: pr.key_env || "",
    command: pr.command || "",
    tiers: Object.assign({}, pr.tiers || {}),
    ...(pr.harness ? { harness: JSON.parse(JSON.stringify(pr.harness)) } : {}),
    key_set: false,
    key_hint: "",
  };
  M.edit = id;
  renderModels();
  if (mIsHarness(pr.type)) {
    mStatus("已添加官方 CLI 通道，正在探测本机 Harness 环境…", "");
    mProbe(id);
  } else {
    mStatus("已添加，填好后点「保存」", "");
  }
}

async function loadModels() {
  const box = $("#modelsBox");
  try {
    M.data = await api("/v1/models?quick=true", {signal:AbortSignal.timeout(12000)});
  } catch (err) {
    const detail = err.name === "TimeoutError" ? L("服务响应超时", "The service timed out") : err.message;
    box.innerHTML = `<p class="small muted">${L("读取失败", "Could not load settings")} · ${esc(detail)}</p>
      <button type="button" class="small" data-model-retry>${L("重新读取", "Retry")}</button>`;
    return;
  }
  if (!M.data.providers[M.edit]) M.edit = M.data.model.provider;
  M.keys = {};
  M.probes = {};
  for (const [pid, p] of Object.entries(M.data.providers || {})) {
    if (p.pipeline) M.probes[pid] = p.pipeline;
  }
  M.hermes = null;
  M.fast = null;
  M.fastStatus = ""; M.fastStatusCls = "";
  renderModels();
  // Update only these sections so a late response preserves the active editor.
  await Promise.all([
    api("/v1/models/hermes", {signal:AbortSignal.timeout(12000)}).then(data => {
      M.hermes = data;
      box.querySelector(".m-hermes-slot").innerHTML = renderHermes();
    }).catch(() => {}),
    api("/v1/agents/fast", {signal:AbortSignal.timeout(12000)}).then(data => {
      M.fast = data;
      box.querySelector(".m-fast-slot").innerHTML = renderFastTier();
    }).catch(() => {}),
  ]);
}
function mStatus(text, cls = "") { const el = $("#mStatus"); if (el) { el.textContent = text; el.className = "m-status " + cls; } }

function mStopLoginPoll() {
  if (M.loginTimer) {
    clearInterval(M.loginTimer);
    M.loginTimer = null;
  }
}

function mStopInstallPoll() {
  if (M.installTimer) {
    clearInterval(M.installTimer);
    M.installTimer = null;
  }
}

function renderInstallCard(id, p, probe, h) {
  const inst = M.installs[id];
  if (!inst || inst.status === "done") return "";
  const title = mHarnessMeta(p.type).title;
  if (inst.status === "failed") {
    return `
      <div class="m-pipe-login bad">
        <div class="m-login-head">
          <strong>${esc(title)} 自动安装未完成</strong>
          <div class="m-login-ops">
            <button type="button" class="small primary" data-mact="install">重试自动安装</button>
            <button type="button" class="ghost small" data-mact="install-dismiss">收起</button>
          </div>
        </div>
        <div class="m-login-desc">${esc(inst.detail || "安装失败，请检查网络或手动执行安装命令。")}</div>
      </div>`;
  }
  return `
    <div class="m-pipe-login waiting">
      <div class="m-login-head">
        <strong><i class="m-login-dot" aria-hidden="true"></i> 正在自动安装 ${esc(title)}…</strong>
        <span class="m-login-sec" data-minstall-sec="${esc(id)}">${esc(String(inst.seconds || 0))}s</span>
      </div>
      <div class="m-login-desc" data-minstall-detail="${esc(id)}">${esc(inst.detail || "正在下载并配置官方 CLI，完成后将自动探测环境…")}</div>
    </div>`;
}

function renderLoginCard(id, p, probe, h) {
  const lg = M.logins[id];
  if (!lg || lg.status === "done" || lg.status === "cancelled") return "";
  const brand = mHarnessMeta(p.type).brand;
  if (lg.status === "failed") {
    return `
      <div class="m-pipe-login bad">
        <div class="m-login-head">
          <strong>${brand} 浏览器验证未完成</strong>
          <div class="m-login-ops">
            <button type="button" class="small primary" data-mact="login">重新打开浏览器验证 ↗</button>
            <button type="button" class="ghost small" data-mact="login-dismiss">收起</button>
          </div>
        </div>
        <div class="m-login-desc">${esc(lg.detail || "登录进程提前退出，请重试或填写 API Key。")}</div>
      </div>`;
  }
  const waitingText = lg.url
    ? (lg.needs_code
        ? `${lg.opened_browser ? "已打开浏览器授权页，" : "请点下方按钮打开授权页，"}完成 Google 登录并将页面显示的<strong>验证码或跳转后的完整网址</strong>粘贴到下方提交：`
        : (lg.opened_browser
            ? `已自动拉起系统浏览器，请在打开的 ${brand} 页面完成授权；完成后此处会自动更新状态。如果浏览器未自动弹出，可直接点下方按钮：`
            : `验证链接已生成，请点击下方按钮打开 ${brand} 页面完成授权；完成后此处会自动更新状态：`))
    : `正在启动 ${esc(probe.command || h.command)} 获取浏览器验证链接…`;
  return `
    <div class="m-pipe-login waiting">
      <div class="m-login-head">
        <strong><i class="m-login-dot" aria-hidden="true"></i> 正在等待 ${brand} 浏览器验证…</strong>
        <span class="m-login-sec" data-mlogin-sec="${esc(id)}">${esc(String(lg.seconds || 0))}s</span>
      </div>
      <div class="m-login-desc">${waitingText}</div>
      <div class="m-login-ops">
        ${lg.url ? `<a class="m-login-link" href="${esc(lg.url)}" target="_blank" rel="noopener noreferrer">打开验证页面 ↗</a>` : ""}
        ${lg.url ? `<button type="button" class="ghost small" data-mact="copy-login-url">复制验证链接</button>` : ""}
        <button type="button" class="ghost small" data-mact="login-refresh">刷新状态</button>
        <button type="button" class="ghost small" data-mact="login-cancel">取消验证</button>
      </div>
      ${lg.url && lg.needs_code ? `<div class="m-login-code-row">
        <input type="text" data-mlogin-code placeholder="粘贴授权页上的验证码，或直接粘贴跳转后的完整网址" autocomplete="off" spellcheck="false">
        <button type="button" class="small primary" data-mact="login-submit-code">提交完成验证</button>
      </div>` : ""}
    </div>`;
}

function renderPipeline(id, p) {
  const h = mEnsureHarness(p);
  const probe = M.probes[id] || p.pipeline || {};
  const tiers = p.tiers || {};
  const step1Ok = Boolean(p.name && (tiers[1] || tiers[2] || tiers[3]));
  const cliOk = Boolean(probe.cli_found);
  const authOk = Boolean(probe.auth_ready || p.key_set || (p.key_env && M.keys[p.key_env]));
  const step2Ok = cliOk && authOk;
  const tested = M.tested[id];
  const step3Ok = Boolean(tested?.ok);
  const step4Ok = Boolean(probe.agent_synced);
  const cats = new Set(Array.isArray(h.categories) ? h.categories : []);
  const cls = (ok, warn = false) => (ok ? "ok" : warn ? "warn" : "");
  const lg = M.logins[id];
  const loginActive = Boolean(lg && (lg.status === "starting" || lg.status === "waiting" || lg.status === "failed"));
  const meta = mHarnessMeta(p.type);
  const loginBtnLabel = (p.type === "gemini_cli" || p.type === "antigravity_cli") ? "打开浏览器做验证 ↗" : "打开浏览器验证登录 ↗";
  return `
    <section class="m-pipeline" aria-label="标准化 Harness 接入流水线">
      <div class="m-pipe-head">
        <strong>标准化接入流水线 · ${esc(meta.title)}</strong>
        <span class="m-pipe-sub">${step4Ok ? `已接入 Agent 池（${esc(probe.agent_id || h.agent_id)}）` : "配置 → 探测 → 测试 → 一键同步到 PGA Agent 池"}</span>
      </div>
      <ol class="m-pipe-steps">
        <li class="m-pipe-step ${cls(step1Ok)}"><b>1. 通道与档位</b><span>${step1Ok ? esc(tiers[2] || tiers[1] || tiers[3]) : "待填写模型"}</span></li>
        <li class="m-pipe-step ${cls(step2Ok, !cliOk || !authOk)}"><b>2. CLI 与凭据</b><span>${cliOk ? (probe.version || "已检测到 CLI") : "未检测到命令"}${authOk ? (probe.auth_account ? ` · ${esc(probe.auth_account)}` : " · 凭据就绪") : " · 待登录/填 Key"}</span></li>
        <li class="m-pipe-step ${cls(step3Ok, tested && !tested.ok)}"><b>3. 连通测试</b><span>${tested ? (tested.ok ? `通过 · ${tested.ms}ms` : "测试未通过") : "点击「测试连接」"}</span></li>
        <li class="m-pipe-step ${cls(step4Ok)}"><b>4. 接入 PGA</b><span>${step4Ok ? `已同步 · ${esc((probe.agent_categories || []).join(" / ") || h.agent_id)}` : "待同步至 agents.yaml"}</span></li>
      </ol>
      ${!cliOk && probe.install_hint && !(M.installs[id] && M.installs[id].status !== "done") ? `<div class="m-pipe-hint m-pipe-hint-action"><span>未在本机找到 <code>${esc(probe.command || h.command)}</code>，可直接一键自动安装，或在下方填写 CLI 绝对路径后点「探测环境」。</span><button type="button" class="small primary m-login-btn" data-mact="install">一键自动安装 CLI</button></div>` : ""}
      ${!cliOk ? renderInstallCard(id, p, probe, h) : ""}
      ${cliOk && !authOk && !loginActive ? `<div class="m-pipe-hint m-pipe-hint-action"><span>${esc(probe.auth_detail || "请填写 API Key，或点击右侧按钮通过浏览器完成登录验证。")}</span><button type="button" class="small primary m-login-btn" data-mact="login">${loginBtnLabel}</button></div>` : ""}
      ${cliOk ? renderLoginCard(id, p, probe, h) : ""}
      <div class="m-harness">
        <label class="mf"><span>CLI 命令 / 路径</span><input type="text" data-mh="command" value="${esc(h.command || p.command || "")}" placeholder="${esc(meta.placeholder)}" spellcheck="false"></label>
        <label class="mf"><span>Agent 池 ID <small>agents.yaml</small></span><input type="text" data-mh="agent_id" value="${esc(h.agent_id || "")}" placeholder="${esc(meta.agent)}" spellcheck="false"></label>
        <label class="mf"><span>Harness 审批模式</span><select data-mh="approval_mode">${MAPPROVAL.map(([v, lbl]) => `<option value="${v}" ${v === h.approval_mode ? "selected" : ""}>${esc(lbl)}</option>`).join("")}</select></label>
        <label class="mf"><span>角色名称 <small>对话栏显示</small></span><input type="text" data-mh="role" value="${esc(h.role || "")}" placeholder="Gemini CLI · 官方 Harness"></label>
        <label class="mf"><span>超时（秒）</span><input type="number" min="30" max="7200" data-mh="timeout_s" value="${esc(h.timeout_s ?? 600)}"></label>
        <label class="mf"><span>最大并发数</span><input type="number" min="1" max="16" data-mh="max_concurrent" value="${esc(h.max_concurrent ?? 3)}"></label>
        <div class="mf wide m-checks">
          <span>Harness 选项</span>
          <div class="m-check-row">
            <label><input type="checkbox" data-mhb="enabled" ${h.enabled !== false ? "checked" : ""}> 同步启用到 Agent 池</label>
            <label><input type="checkbox" data-mhb="sandbox" ${h.sandbox ? "checked" : ""}> 启用沙箱（-s）</label>
            <label><input type="checkbox" data-mhb="mcp" ${h.mcp !== false ? "checked" : ""}> 允许 MCP</label>
          </div>
        </div>
        <div class="mf wide m-checks">
          <span>接入 PGA 路由分类（自动加入对应任务池）</span>
          <div class="m-check-row">
            ${MCATS.map(([ck, lbl]) => `<label><input type="checkbox" data-mhcat="${ck}" ${cats.has(ck) ? "checked" : ""}> ${esc(lbl)}</label>`).join("")}
          </div>
        </div>
      </div>
    </section>`;
}

function renderFastTier() {
  if (!M.fast) return "";
  const agents = M.fast.agents || [];
  const targets = M.fast.targets || [];
  const agentOpts = (selected) => agents.map((a) =>
    `<option value="${esc(a.name)}" ${a.name === selected ? "selected" : ""}>${esc(a.name)}${a.enabled === false ? "（已停用）" : ""}</option>`
  ).join("");
  return `
    <section class="m-card m-fast-card" aria-label="快速档位模型配置">
      <div class="m-fast-head">
        <div>
          <strong>⚡ 快速档位（思考强度 → 快速）</strong>
          <p class="m-fast-sub">用于快速回复简单/不重要的问题。按顺序优先调用第一个可用模型，可自由增删、排序与开关。</p>
        </div>
        <div class="m-fast-ops">
          <button type="button" class="ghost small" data-mact="fast-add">＋ 添加模型</button>
          <button type="button" class="small primary" data-mact="fast-save">保存快速档位</button>
        </div>
      </div>
      <div class="m-fast-list">
        ${targets.length ? targets.map((t, i) => `
          <div class="m-fast-row ${t.enabled === false ? "off" : ""}">
            <label class="m-fast-en" title="启用/停用"><input type="checkbox" data-fast-en="${i}" ${t.enabled !== false ? "checked" : ""}><span>${i + 1}</span></label>
            <select data-fast-agent="${i}" aria-label="Agent">${agentOpts(t.agent)}</select>
            <input type="text" data-fast-model="${i}" value="${esc(t.model || "")}" placeholder="模型 id（留空=默认，如 deepseek-chat / gpt-6-luna）" spellcheck="false" aria-label="模型 id">
            <select data-fast-effort="${i}" aria-label="底层思考强度">${MFAST_EFFORTS.map(([v, lbl]) => `<option value="${v}" ${(t.effort || "") === v ? "selected" : ""}>${esc(lbl)}</option>`).join("")}</select>
            <div class="m-fast-btns">
              <button type="button" class="ghost small" data-fast-up="${i}" ${i === 0 ? "disabled" : ""} title="上移">↑</button>
              <button type="button" class="ghost small" data-fast-down="${i}" ${i === targets.length - 1 ? "disabled" : ""} title="下移">↓</button>
              <button type="button" class="ghost small" data-fast-del="${i}" title="移除">×</button>
            </div>
          </div>`).join("") : `<div class="m-fast-empty">暂未配置快速档位模型，点击「＋ 添加模型」添加（默认将回退到日常快速路由）。</div>`}
      </div>
      ${M.fastStatus ? `<div class="m-status ${esc(M.fastStatusCls)}" id="mFastStatus">${esc(M.fastStatus)}</div>` : `<div class="m-status" id="mFastStatus"></div>`}
    </section>`;
}

function renderHermes() {
  const h = M.hermes && M.hermes.found ? M.hermes : null, hp = h ? Object.keys(h.providers || {}) : [];
  return h ? `<div class="m-hermes">检测到 Hermes Agent 配置（<span class="mono">~/.hermes/config.yaml</span>）：主模型 <b>${esc(h.model.default || "—")}</b> · 通道 <b>${esc(h.model.provider || "—")}</b>${h.model.api_mode ? `（${esc(h.model.api_mode)}，需 Hermes 自己的登录，不能直接用）` : ""}。
      ${hp.length ? `可导入的 OpenAI 兼容通道：<b>${hp.map(esc).join("、")}</b>。
      <div class="actions"><button type="button" class="ghost small" data-mact="hermes">导入这些通道</button>
      <label class="m-hermes-check"><input type="checkbox" id="mHermesKeys"> 同时把对应密钥复制到 PGA 的 .env</label></div>` : "没有可导入的自定义通道。"}</div>` : "";
}

function renderModels() {
  const d = M.data, act = d.model.provider, id = M.edit, p = d.providers[id] || {};
  const presets = Object.entries(d.presets).filter(([k]) => !d.providers[k]).map(([k, v]) => `<option value="${k}">${esc(v.name)}</option>`).join("");
  const isHarness = mIsHarness(p.type);
  const probe = isHarness ? (M.probes[id] || p.pipeline || {}) : {};
  const cliOk = Boolean(probe.cli_found);
  const authOk = Boolean(probe.auth_ready || p.key_set || (p.key_env && M.keys[p.key_env]));
  const needsUrl = p.type === "openai" || p.type === "anthropic";
  const isGoogleCli = p.type === "gemini_cli" || p.type === "antigravity_cli";
  const needsKey = p.type === "openai" || p.type === "anthropic" || isGoogleCli;
  const hasGemini = Object.values(d.providers).some((x) => x.type === "gemini_cli");
  const hasAgy = Object.values(d.providers).some((x) => x.type === "antigravity_cli");
  const list = M.models[id] || p.models || [];
  const keyPlaceholder = p.key_set
    ? "留空 = 保持不变"
    : (p.type === "antigravity_cli"
        ? "留空 = 使用本机 Google 登录"
        : (p.type === "gemini_cli" ? "个人账号需填 GEMINI_API_KEY（企业账号可留空）" : "粘贴密钥"));
  const keyBadge = p.key_set
    ? `<em>已设置 ${esc(p.key_hint)}</em>`
    : `<em>${p.type === "antigravity_cli" ? "可选 · 留空走本机登录" : (p.type === "gemini_cli" ? "个人账号必填（或改用 Antigravity CLI）" : (p.key_env ? "未设置" : "本机服务可留空"))}</em>`;
  $("#modelsBox").innerHTML = `
    <div class="m-top-bar">
      <label class="m-add-provider"><strong>＋ 添加通道</strong> <select data-madd aria-label="添加通道"><option value="">选择服务商…</option>${presets}<option value="__new">空白 · OpenAI 兼容</option></select></label>
      ${!hasAgy && d.presets?.antigravity_cli ? `<button type="button" class="small m-quick-add" data-mquick="antigravity_cli">✦ 一键接入 Antigravity CLI（Neon / Carbon）</button>` : (!hasGemini && d.presets?.gemini_cli ? `<button type="button" class="small m-quick-add" data-mquick="gemini_cli">✦ 一键接入 Gemini CLI（官方 Harness）</button>` : "")}
    </div>
    <div class="m-chips">${Object.keys(d.providers).map((k) => {
      const pv = d.providers[k];
      const badge = mIsHarness(pv.type) && (M.probes[k]?.agent_synced || pv.pipeline?.agent_synced) ? `<em class="m-chip-pipe">Harness</em>` : "";
      return `<button type="button" class="m-chip ${k === id ? "on" : ""} ${k === act ? "act" : ""}" data-mp="${esc(k)}">${esc(pv.name || k)}${badge}${k === act ? "<i>使用中</i>" : ""}</button>`;
    }).join("")}
</div>
    <div class="m-card">
      <div class="m-form">
        <label class="mf"><span>名称</span><input type="text" data-mf="name" value="${esc(p.name || "")}"></label>
        <label class="mf"><span>接口类型</span><select data-mf="type">${d.types.map((t) => `<option value="${t}" ${t === p.type ? "selected" : ""}>${MTYPE[t] || t}</option>`).join("")}</select></label>
        ${needsUrl ? `<label class="mf wide"><span>base_url${p.type === "anthropic" ? "<small>留空 = 官方地址</small>" : ""}</span><input type="text" data-mf="base_url" value="${esc(p.base_url || "")}" placeholder="https://…/v1" spellcheck="false"></label>` : ""}
        ${needsKey ? `<label class="mf"><span>环境变量名 <small>.env</small></span><input type="text" data-mf="key_env" value="${esc(p.key_env || "")}" placeholder="${isGoogleCli ? "GEMINI_API_KEY" : "MY_PROVIDER_API_KEY"}" spellcheck="false"></label>
        <label class="mf"><span>API Key ${keyBadge}</span><input type="password" data-mkey placeholder="${keyPlaceholder}" autocomplete="off" spellcheck="false" value="${esc(M.keys[p.key_env] || "")}"></label>` : ""}
        <div class="m-tiers">${[1, 2, 3].map((t) => `<label class="mf"><span>${MTIER[t][0]}<small>${MTIER[t][1]}</small></span><input type="text" data-mt="${t}" list="mlist" value="${esc((p.tiers || {})[t] || "")}" placeholder="模型 id" spellcheck="false"></label>`).join("")}</div>
        <datalist id="mlist">${list.map((m) => `<option value="${esc(m)}">`).join("")}</datalist>
      </div>
    </div>
    ${isHarness ? renderPipeline(id, p) : ""}
    <div class="actions">
      ${id !== act ? `<button type="button" class="small" data-mact="use">设为使用中</button>` : ""}
      ${isHarness && cliOk ? (!authOk
        ? `<button type="button" class="small m-login-action" data-mact="login">打开浏览器做验证 ↗</button>`
        : `<button type="button" class="ghost small" data-mact="relogin">重新浏览器验证</button>`) : ""}
      ${isHarness ? `<button type="button" class="small" data-mact="probe">探测环境</button>` : ""}
      <button type="button" class="small" data-mact="test">测试连接</button>
      ${p.type !== "fake" ? `<button type="button" class="ghost small" data-mact="discover">获取模型列表</button>` : ""}
      ${id !== act ? `<button type="button" class="ghost small" data-mact="remove">删除此通道</button>` : ""}
      <span class="grow"></span>
      ${isHarness ? `<button type="button" class="ghost small" data-mact="save">仅保存</button><button type="button" class="small primary" data-mact="sync">保存并接入流水线</button>` : `<button type="button" class="small primary" data-mact="save">保存</button>`}
    </div>
    <div class="m-status" id="mStatus">${d.configured ? "" : "还没有 models.yaml：当前显示 policy.yaml 默认配置，点击「保存」后生成。"}</div>
    <div class="m-fast-slot">${renderFastTier()}</div>
    <div class="m-hermes-slot">${renderHermes()}</div>
    <div class="m-file mono">${esc(d.file)}</div>`;
}
function mCurrent() {                                                     // the provider being edited, without display-only fields
  const p = Object.assign({}, M.data.providers[M.edit]);
  delete p.key_set; delete p.key_hint; delete p.pipeline;
  return p;
}
function mBody() {
  const d = M.data, providers = {};
  for (const [k, v] of Object.entries(d.providers)) {
    const c = Object.assign({}, v);
    delete c.key_set; delete c.key_hint; delete c.pipeline;
    providers[k] = c;
  }
  const act = providers[d.model.provider] || {};
  return { model: { provider: d.model.provider, default: (act.tiers || {})[2] || "", tiers: act.tiers || {} }, providers, keys: M.keys };
}
async function mRefreshAfterChange() {
  window.refreshProvider?.();
  try {
    if (typeof loadAgents === "function") await loadAgents();
    else if (typeof S === "object" && S) {
      const av = await api("/v1/agents");
      if (av?.agents) {
        S.agents = Object.entries(av.agents).map(([name, cfg]) => ({ name, ...cfg, ...(av.status?.[name] || {}) }));
        S.agentOpts = {};
      }
    }
  } catch {}
}
async function mSave(msg = "已保存") {
  try {
    M.data = await api("/v1/models", { method: "PUT", body: mBody() });
    M.keys = {};
    for (const [pid, p] of Object.entries(M.data.providers || {})) if (p.pipeline) M.probes[pid] = p.pipeline;
    renderModels();
    mStatus(msg, "ok");
    mRefreshAfterChange();
    return true;
  } catch (e) { mStatus("保存失败：" + e.message, "bad"); return false; }
}
async function mProbe(id = M.edit) {
  const p = M.data?.providers?.[id];
  if (!p || !mIsHarness(p.type)) return;
  const clean = Object.assign({}, p);
  delete clean.key_set; delete clean.key_hint; delete clean.pipeline;
  try {
    const r = await api("/v1/models/pipeline/probe", { body: { id, provider: clean, key: M.keys[clean.key_env] || undefined } });
    M.probes[id] = r;
    renderModels();
    if (r.cli_found) mStatus(`已检测到 ${r.exe}${r.version ? `（${r.version}）` : ""} · ${r.auth_detail}`, r.auth_ready ? "ok" : "");
    else mStatus(`未找到 ${r.command}：可先执行 ${r.install_hint}，或填写 CLI 路径`, "bad");
  } catch (err) {
    mStatus("探测失败：" + err.message, "bad");
  }
}
async function mPollLoginOnce(id, lid) {
  try {
    const r = await api(`/v1/models/pipeline/login/${encodeURIComponent(lid)}`);
    const prev = M.logins[id];
    if (!prev || prev.id !== lid) return;
    if (r.status === "done") {
      mStopLoginPoll();
      if (r.probe) M.probes[id] = r.probe;
      delete M.logins[id];
      renderModels();
      mStatus(r.detail || "浏览器登录验证成功，本机凭据已就绪！可点击「测试连接」验证。", "ok");
      mRefreshAfterChange();
      if (!r.probe) mProbe(id);
      return;
    }
    if (r.status === "failed" || r.status === "cancelled") {
      mStopLoginPoll();
      M.logins[id] = r;
      renderModels();
      mStatus(r.detail || (r.status === "cancelled" ? "已取消浏览器验证" : "浏览器登录验证失败"), r.status === "failed" ? "bad" : "");
      return;
    }
    const changed = prev.status !== r.status || prev.url !== r.url || prev.opened_browser !== r.opened_browser;
    M.logins[id] = r;
    if (changed && M.edit === id) {
      renderModels();
    } else if (M.edit === id) {
      const sec = document.querySelector(`[data-mlogin-sec="${CSS.escape(id)}"]`);
      if (sec) sec.textContent = `${r.seconds || 0}s`;
    }
  } catch {
    mStopLoginPoll();
  }
}

function mStartLoginPoll(id, lid) {
  mStopLoginPoll();
  M.loginTimer = setInterval(() => {
    const dialog = $("#modelSettings");
    if (!dialog || dialog.hidden || S.view !== "settings") { mStopLoginPoll(); return; }
    const cur = M.logins[id];
    if (!cur || cur.id !== lid || (cur.status !== "starting" && cur.status !== "waiting")) {
      mStopLoginPoll();
      return;
    }
    mPollLoginOnce(id, lid);
  }, 1500);
}

async function mStartBrowserLogin(id = M.edit, { force = false } = {}) {
  const p = M.data?.providers?.[id];
  if (!p || !mIsHarness(p.type)) return;
  const clean = Object.assign({}, p);
  delete clean.key_set; delete clean.key_hint; delete clean.pipeline;
  const isDesktopWebView = Boolean(window.webkit?.messageHandlers);
  let authWin = null;
  if (!isDesktopWebView) {
    try {
      authWin = window.open("", "_blank");
      if (authWin && !authWin.closed) {
        authWin.document.title = "正在跳转验证页面…";
        authWin.document.body.innerHTML = `<div style="font-family:-apple-system,BlinkMacSystemFont,sans-serif;padding:48px 24px;text-align:center;color:#333;">
          <h3 style="margin:0 0 10px;">正在准备 ${mHarnessMeta(p.type).brand} 登录验证页面…</h3>
          <p style="margin:0;color:#666;font-size:14px;">请稍候 1–3 秒，即将自动跳转。</p>
        </div>`;
      }
    } catch { authWin = null; }
  }
  const closeAuthWin = () => { try { if (authWin && !authWin.closed) authWin.close(); } catch {} };
  M.logins[id] = { status: "starting", seconds: 0, url: null, opened_browser: false };
  renderModels();
  mStatus("正在启动 CLI 并准备浏览器验证页面…", "");
  try {
    const r = await api("/v1/models/pipeline/login", { method: "POST", body: { id, provider: clean, open_browser: !authWin, force } });
    if (r.status === "done") {
      closeAuthWin();
      mStopLoginPoll();
      if (r.probe) M.probes[id] = r.probe;
      delete M.logins[id];
      renderModels();
      mStatus(r.detail || "浏览器登录验证成功，本机凭据已就绪！可点击「测试连接」验证。", "ok");
      mRefreshAfterChange();
      if (!r.probe) mProbe(id);
      return;
    }
    if (r.status === "failed" || r.status === "cancelled") {
      closeAuthWin();
      mStopLoginPoll();
      M.logins[id] = r;
      renderModels();
      mStatus(r.detail || "浏览器登录验证未能完成", "bad");
      return;
    }
    if (r.url && authWin && !authWin.closed) {
      try {
        authWin.location.replace(r.url);
        r.opened_browser = true;
      } catch { closeAuthWin(); }
    } else if (!r.url) {
      closeAuthWin();
    }
    M.logins[id] = r;
    renderModels();
    mStartLoginPoll(id, r.id);
    mStatus(r.opened_browser
      ? "已在浏览器打开验证页，请完成授权（此处将自动检测结果）…"
      : "验证链接已就绪，请点击「打开验证页面 ↗」完成授权…", "");
  } catch (err) {
    closeAuthWin();
    mStopLoginPoll();
    const rawMsg = String(err?.message || err || "");
    const msg = /404|not found/i.test(rawMsg)
      ? "当前 PGA 后端服务尚未重启，未加载浏览器验证接口（404）。请先重启 PGA 后端后再点击验证。"
      : rawMsg;
    M.logins[id] = { status: "failed", detail: msg };
    renderModels();
    mStatus("启动浏览器验证失败：" + msg, "bad");
  }
}

async function mSubmitLoginCode(id = M.edit) {
  const lg = M.logins[id];
  const inp = $("#modelsBox")?.querySelector("[data-mlogin-code]");
  const code = (inp?.value || "").trim();
  if (!lg?.id) return;
  if (!code) { mStatus("请先粘贴授权页上的验证码或跳转后的完整网址", "bad"); inp?.focus(); return; }
  mStatus("正在提交授权码并完成验证…", "");
  try {
    const r = await api(`/v1/models/pipeline/login/${encodeURIComponent(lg.id)}/code`, { method: "POST", body: { code } });
    if (r.status === "done") {
      mStopLoginPoll();
      if (r.probe) M.probes[id] = r.probe;
      delete M.logins[id];
      renderModels();
      mStatus(r.detail || "浏览器登录验证成功，本机凭据已就绪！可点击「测试连接」验证。", "ok");
      mRefreshAfterChange();
      if (!r.probe) mProbe(id);
      return;
    }
    M.logins[id] = r;
    renderModels();
    if (r.status === "failed" || r.status === "cancelled") {
      mStopLoginPoll();
      mStatus(r.detail || "授权码验证失败，请重新打开浏览器验证", "bad");
    } else {
      mStartLoginPoll(id, r.id);
    }
  } catch (err) {
    mStatus("提交授权码失败：" + err.message, "bad");
  }
}

async function mPollInstallOnce(id, iid) {
  try {
    const r = await api(`/v1/models/pipeline/install/${encodeURIComponent(iid)}`);
    const prev = M.installs[id];
    if (!prev || prev.id !== iid) return;
    if (r.status === "done") {
      mStopInstallPoll();
      delete M.installs[id];
      if (r.probe) M.probes[id] = r.probe;
      renderModels();
      mStatus("官方 CLI 自动安装完成！接下来可直接点击「打开浏览器做验证 ↗」完成登录。", "ok");
      if (!r.probe) mProbe(id);
      return;
    }
    if (r.status === "failed") {
      mStopInstallPoll();
      M.installs[id] = r;
      renderModels();
      mStatus("自动安装失败：" + (r.detail || "未知错误"), "bad");
      return;
    }
    M.installs[id] = r;
    if (M.edit === id) {
      const sec = document.querySelector(`[data-minstall-sec="${CSS.escape(id)}"]`);
      if (sec) sec.textContent = `${r.seconds || 0}s`;
      const det = document.querySelector(`[data-minstall-detail="${CSS.escape(id)}"]`);
      if (det && r.detail) det.textContent = r.detail;
    }
  } catch {
    mStopInstallPoll();
  }
}

function mStartInstallPoll(id, iid) {
  mStopInstallPoll();
  M.installTimer = setInterval(() => {
    const dialog = $("#modelSettings");
    if (!dialog || dialog.hidden || S.view !== "settings") { mStopInstallPoll(); return; }
    const cur = M.installs[id];
    if (!cur || cur.id !== iid || cur.status !== "running") { mStopInstallPoll(); return; }
    mPollInstallOnce(id, iid);
  }, 1500);
}

async function mStartAutoInstall(id = M.edit) {
  const p = M.data?.providers?.[id];
  if (!p || !mIsHarness(p.type)) return;
  const clean = Object.assign({}, p);
  delete clean.key_set; delete clean.key_hint; delete clean.pipeline;
  M.installs[id] = { status: "running", seconds: 0, detail: "正在启动官方安装脚本…" };
  renderModels();
  mStatus("正在后台全自动安装官方 CLI，请稍候…", "");
  try {
    const r = await api("/v1/models/pipeline/install", { method: "POST", body: { id, provider: clean } });
    if (r.status === "done") {
      mStopInstallPoll();
      delete M.installs[id];
      if (r.probe) M.probes[id] = r.probe;
      renderModels();
      mStatus("官方 CLI 自动安装完成！", "ok");
      if (!r.probe) mProbe(id);
      return;
    }
    M.installs[id] = r;
    renderModels();
    if (r.status === "running" && r.id) mStartInstallPoll(id, r.id);
    else mStatus("自动安装失败：" + (r.detail || "未知错误"), "bad");
  } catch (err) {
    mStopInstallPoll();
    M.installs[id] = { status: "failed", detail: err.message };
    renderModels();
    mStatus("启动自动安装失败：" + err.message, "bad");
  }
}

async function mCancelBrowserLogin(id = M.edit) {
  const lg = M.logins[id];
  mStopLoginPoll();
  if (lg?.id) {
    try { await api(`/v1/models/pipeline/login/${encodeURIComponent(lg.id)}`, { method: "DELETE" }); } catch {}
  }
  delete M.logins[id];
  renderModels();
  mStatus("已取消浏览器验证", "");
}

async function mSyncPipeline() {
  const id = M.edit;
  const p = mCurrent();
  if (!mIsHarness(p.type)) return mSave();
  mStatus("正在保存配置并同步到 Agent 池（agents.yaml）…");
  try {
    const res = await api("/v1/models/pipeline/sync", { method: "POST", body: { id, ...mBody() } });
    const sync = res.sync || {};
    delete res.sync;
    M.data = res;
    M.keys = {};
    for (const [pid, pv] of Object.entries(M.data.providers || {})) if (pv.pipeline) M.probes[pid] = pv.pipeline;
    renderModels();
    mStatus(`已接入 PGA 流水线：Agent「${sync.agent_id || id}」（${sync.adapter || ""}）已写入 agents.yaml${sync.categories?.length ? ` · 分类：${sync.categories.join("、")}` : ""}`, "ok");
    mRefreshAfterChange();
    return true;
  } catch (err) {
    mStatus("接入失败：" + err.message, "bad");
    return false;
  }
}

function bindModels() {
  const box = $("#modelsBox");
  box.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.matches("input")) {
      e.preventDefault();
      if (e.target.hasAttribute("data-mlogin-code")) mSubmitLoginCode(M.edit);
    }
  });   // Enter would close the dialog
  box.addEventListener("input", (e) => {
    const el = e.target;
    if (el.dataset.fastModel !== undefined && M.fast?.targets?.[Number(el.dataset.fastModel)]) {
      M.fast.targets[Number(el.dataset.fastModel)].model = el.value.trim();
      return;
    }
    const p = M.data?.providers[M.edit]; if (!p) return;
    if (el.dataset.mf && el.tagName === "INPUT") p[el.dataset.mf] = el.value.trim();
    if (el.dataset.mt) { p.tiers = Object.assign({}, p.tiers); if (el.value.trim()) p.tiers[el.dataset.mt] = el.value.trim(); else delete p.tiers[el.dataset.mt]; }
    if (el.dataset.mh) {
      const h = mEnsureHarness(p);
      if (h) {
        const k = el.dataset.mh;
        if (k === "timeout_s" || k === "max_concurrent" || k === "max_turns") h[k] = Number(el.value) || h[k];
        else h[k] = el.value.trim();
        if (k === "command") p.command = h.command;
      }
    }
    if (el.hasAttribute("data-mkey")) {
      if (!p.key_env) { p.key_env = M.edit.toUpperCase().replace(/[^A-Z0-9]+/g, "_") + "_API_KEY"; const k = box.querySelector('[data-mf="key_env"]'); if (k) k.value = p.key_env; }
      M.keys[p.key_env] = el.value.trim(); if (!el.value.trim()) delete M.keys[p.key_env];
    }
  });
  box.addEventListener("change", (e) => {
    const el = e.target, d = M.data; if (!d) return;
    const p = d.providers[M.edit];
    if (el.dataset.mf === "type" && p) {
      p.type = el.value;
      if (mIsHarness(p.type)) {
        mEnsureHarness(p);
        if ((p.type === "gemini_cli" || p.type === "antigravity_cli") && !p.key_env) p.key_env = "GEMINI_API_KEY";
      }
      renderModels();
      if (mIsHarness(p.type)) mProbe(M.edit);
      return;
    }
    if (el.dataset.mh && p) {
      const h = mEnsureHarness(p);
      if (h) h[el.dataset.mh] = el.value;
      return;
    }
    if (el.dataset.mhb && p) {
      const h = mEnsureHarness(p);
      if (h) h[el.dataset.mhb] = Boolean(el.checked);
      return;
    }
    if (el.dataset.mhcat && p) {
      const h = mEnsureHarness(p);
      if (h) {
        const set = new Set(Array.isArray(h.categories) ? h.categories : []);
        if (el.checked) set.add(el.dataset.mhcat); else set.delete(el.dataset.mhcat);
        h.categories = [...set];
      }
      return;
    }
    if (el.dataset.fastEn !== undefined && M.fast?.targets?.[Number(el.dataset.fastEn)]) {
      M.fast.targets[Number(el.dataset.fastEn)].enabled = Boolean(el.checked);
      renderModels();
      return;
    }
    if (el.dataset.fastAgent !== undefined && M.fast?.targets?.[Number(el.dataset.fastAgent)]) {
      M.fast.targets[Number(el.dataset.fastAgent)].agent = el.value;
      return;
    }
    if (el.dataset.fastEffort !== undefined && M.fast?.targets?.[Number(el.dataset.fastEffort)]) {
      M.fast.targets[Number(el.dataset.fastEffort)].effort = el.value;
      return;
    }
    if (el.hasAttribute("data-madd") && el.value) mAddProvider(el.value);
  });
  box.addEventListener("click", async (e) => {
    if (e.target.closest("[data-model-retry]")) { renderSettingsPage("models"); return; }
    const fUp = e.target.closest("[data-fast-up]");
    if (fUp && M.fast?.targets) {
      const i = Number(fUp.dataset.fastUp);
      if (i > 0) { [M.fast.targets[i - 1], M.fast.targets[i]] = [M.fast.targets[i], M.fast.targets[i - 1]]; renderModels(); }
      return;
    }
    const fDown = e.target.closest("[data-fast-down]");
    if (fDown && M.fast?.targets) {
      const i = Number(fDown.dataset.fastDown);
      if (i < M.fast.targets.length - 1) { [M.fast.targets[i], M.fast.targets[i + 1]] = [M.fast.targets[i + 1], M.fast.targets[i]]; renderModels(); }
      return;
    }
    const fDel = e.target.closest("[data-fast-del]");
    if (fDel && M.fast?.targets) {
      M.fast.targets.splice(Number(fDel.dataset.fastDel), 1);
      renderModels();
      return;
    }
    const quick = e.target.closest("[data-mquick]");
    if (quick) { mAddProvider(quick.dataset.mquick); return; }
    const chip = e.target.closest("[data-mp]"); if (chip) { M.edit = chip.dataset.mp; renderModels(); return; }
    const b = e.target.closest("[data-mact]"); if (!b) return;
    const act = b.dataset.mact, d = M.data, p = mCurrent();
    if (act === "fast-add" && M.fast) {
      const firstAgent = (M.fast.agents || []).find((a) => a.name === "deepseek")?.name || M.fast.agents?.[0]?.name || "deepseek";
      (M.fast.targets ||= []).push({ agent: firstAgent, model: "", effort: "", enabled: true });
      M.fastStatus = ""; M.fastStatusCls = "";
      renderModels();
      return;
    }
    if (act === "fast-save" && M.fast) {
      b.disabled = true;
      try {
        const r = await api("/v1/agents/fast", { method: "PUT", body: { targets: M.fast.targets || [] } });
        M.fast.targets = r.targets || [];
        M.fastStatus = "快速档位已保存，立即生效"; M.fastStatusCls = "ok";
        renderModels();
      } catch (err) {
        M.fastStatus = "保存失败：" + err.message; M.fastStatusCls = "bad";
        renderModels();
      } finally { b.disabled = false; }
      return;
    }
    if (act === "save") return mSave();
    if (act === "sync") { b.disabled = true; try { await mSyncPipeline(); } finally { b.disabled = false; } return; }
    if (act === "probe") { b.disabled = true; try { await mProbe(M.edit); } finally { b.disabled = false; } return; }
    if (act === "login") { b.disabled = true; try { await mStartBrowserLogin(M.edit, { force: false }); } finally { b.disabled = false; } return; }
    if (act === "relogin") { b.disabled = true; try { await mStartBrowserLogin(M.edit, { force: true }); } finally { b.disabled = false; } return; }
    if (act === "login-submit-code") { b.disabled = true; try { await mSubmitLoginCode(M.edit); } finally { b.disabled = false; } return; }
    if (act === "login-cancel") { b.disabled = true; try { await mCancelBrowserLogin(M.edit); } finally { b.disabled = false; } return; }
    if (act === "login-dismiss") { delete M.logins[M.edit]; renderModels(); return; }
    if (act === "install") { b.disabled = true; try { await mStartAutoInstall(M.edit); } finally { b.disabled = false; } return; }
    if (act === "install-dismiss") { delete M.installs[M.edit]; renderModels(); return; }
    if (act === "login-refresh") {
      const lg = M.logins[M.edit];
      b.disabled = true;
      try {
        if (lg?.id) await mPollLoginOnce(M.edit, lg.id);
        await mProbe(M.edit);
      } finally { b.disabled = false; }
      return;
    }
    if (act === "copy-login-url") {
      const url = M.logins[M.edit]?.url;
      if (url && navigator.clipboard?.writeText) {
        try { await navigator.clipboard.writeText(url); mStatus("已复制验证链接，可粘贴到任意浏览器打开", "ok"); }
        catch { mStatus("复制失败，请直接点击「打开验证页面 ↗」", "bad"); }
      }
      return;
    }
    if (act === "use") { const prev = d.model.provider; d.model.provider = M.edit; if (!(await mSave(`已切换到 ${p.name || M.edit}`))) d.model.provider = prev; return; }
    if (act === "remove") { delete d.providers[M.edit]; M.edit = d.model.provider; return mSave("已删除通道"); }
    if (act === "test") {
      const model = (p.tiers || {})[1] || (p.tiers || {})[2] || (p.tiers || {})[3];
      if (!model && p.type !== "fake") return mStatus("先填一个模型 id", "bad");
      mStatus(`正在用 ${model || "fake"} 测试…`); b.disabled = true;
      try {
        const r = await api("/v1/models/test", { body: { id: M.edit, provider: p, model, key: M.keys[p.key_env] || undefined } });
        M.tested[M.edit] = r;
        renderModels();
        mStatus(r.ok ? `连接正常 · ${r.ms} ms · ${r.model} 回复「${r.reply}」` : `连接失败：${r.error}`, r.ok ? "ok" : "bad");
      } catch (err) {
        M.tested[M.edit] = { ok: false, error: err.message };
        renderModels();
        mStatus("连接失败：" + err.message, "bad");
      } finally { b.disabled = false; }
    }
    if (act === "discover") {
      mStatus("正在获取模型列表…"); b.disabled = true;
      try { const r = await api("/v1/models/discover", { body: { id: M.edit, provider: p, key: M.keys[p.key_env] || undefined } }); M.models[M.edit] = r.models; const keep = Object.assign({}, M.keys); renderModels(); M.keys = keep; mStatus(`找到 ${r.models.length} 个模型，在三档输入框里可直接选`, "ok"); }
      catch (err) { mStatus(err.message, "bad"); } finally { b.disabled = false; }
    }
    if (act === "hermes") {
      try { M.data = await api(`/v1/models/hermes/import?copy_keys=${$("#mHermesKeys")?.checked ? "true" : "false"}`, { method: "POST" }); renderModels(); mStatus("已从 Hermes 导入通道（使用中的通道没有改变）", "ok"); }
      catch (err) { mStatus("导入失败：" + err.message, "bad"); }
    }
  });
}

function openModelSettings() { show("settings", {section: "models"}); }
window.openPgaSettings = () => show("settings", {section: "general"});

const workspaceSettings = document.getElementById("workspaceSettings");
if (workspaceSettings) {
  workspaceSettings.title = L("设置", "Settings");
  workspaceSettings.setAttribute("aria-label", workspaceSettings.title);
  workspaceSettings.onclick = () => window.openPgaSettings();
}

function updateWorkspaceGrant(mesh, device, allowed) {
  return new Promise((resolve, reject) => {
    const socket = new WebSocket("ws://127.0.0.1:" + mesh.workspace_settings_port);
    const fail = () => reject(new Error(L("请在接收设备的本机 PGA 设置中操作，并确认两端已更新。", "Open PGA settings on the receiving computer and check that both devices are updated.")));
    const timer = setTimeout(() => { fail(); socket.close(); }, 10000);
    socket.onopen = () => socket.send(JSON.stringify({receiver: mesh.iroh_endpoint_id, peer: device.endpoint_id, allowed}));
    socket.onmessage = event => {
      try { JSON.parse(event.data).allowed === allowed ? resolve() : fail(); }
      catch { fail(); }
      finally { socket.close(); }
    };
    socket.onerror = fail;
    socket.onclose = () => { clearTimeout(timer); fail(); };
  });
}

async function renderDeviceSettings() {
  const box = $("#deviceSettingsList"), status = $("#deviceSettingsStatus");
  const links = document.createElement("div"), paired = document.createElement("div");
  box.replaceChildren(links, paired);
  status.textContent = L("正在读取设备…", "Loading devices…");
  const linked = pgLinkedEnvironments(links);
  try {
    const mesh = await api("/v1/mesh/status");
    await linked;
    if (!box.contains(paired)) return;
    status.textContent = mesh.enabled
      ? [mesh.node, mesh.transport].filter(Boolean).join(" · ") || L("协同已启用", "Device collaboration enabled")
      : L("本机尚未启用组网", "Mesh networking is off");
    const self = "device-" + mesh.iroh_endpoint_id?.slice(0, 32);
    for (const device of mesh.devices || []) {
      if (device.id === self) continue;
      const button = document.createElement("button");
      button.type = "button"; button.className = "sm"; button.textContent = device.name;
      button.onclick = () => pgRouteDevice(device.id);
      const row = document.createElement("div");
      row.append(button);
      row.className = "workspace-grant-row";
      paired.append(row);
      if (!mesh.workspace_settings_port || !device.endpoint_id) continue;
      const grant = document.createElement("button");
      grant.type = "button"; grant.className = "sm";
      const label = () => {
        grant.textContent = device.allow_workspace
          ? L("撤销在本机执行命令的授权", "Revoke access to run commands here")
          : L("授权在本机执行命令", "Allow running commands here");
        grant.setAttribute("aria-label", device.name + " · " + grant.textContent);
      };
      label();
      row.append(grant);
      grant.onclick = async () => {
        const allowed = !device.allow_workspace;
        if (allowed && !confirm(L(
          `允许「${device.name}」以 PGA 服务账号在「${mesh.node}」上执行命令和读写文件？`,
          `Allow ${device.name} to run commands and access files on ${mesh.node} as the PGA service user?`))) return;
        grant.disabled = true;
        try {
          await updateWorkspaceGrant(mesh, device, allowed);
          device.allow_workspace = allowed;
          label();
          status.textContent = device.name + (allowed ? L(" 已获准在本机执行命令", " can now run commands here") : L(" 的执行授权已撤销", " can no longer run commands here"));
        } catch (err) { status.textContent = err.message; }
        finally { grant.disabled = false; }
      };
    }
    if (!box.querySelector("button")) paired.textContent = L("暂无可打开的设备工作区", "No device workspaces available");
  } catch {
    if (box.contains(paired)) status.textContent = L("设备状态读取失败，可以刷新重试", "Could not load device status. Refresh to try again.");
  }
}

function bindDevicePairing() {
  const form = $("#devicePairing"), input = $("#devicePairCode"), invite = $("#deviceInvitation");
  const output = invite.querySelector("textarea"), status = $("#devicePairStatus");
  async function submit(join) {
    if (join && !input.value.trim()) { input.focus(); return; }
    const buttons = [...form.querySelectorAll("button")];
    buttons.forEach(button => button.disabled = true);
    invite.hidden = true;
    output.value = "";
    status.textContent = join ? L("正在配对…", "Pairing…") : L("正在生成…", "Generating…");
    try {
      const result = await api("/v1/mesh/settings/" + (join ? "join" : "invite"),
        {body: join ? {code:input.value.trim()} : {}});
      if (join) {
        input.value = "";
        status.textContent = L("配对成功", "Paired");
        await renderDeviceSettings();
      } else {
        output.value = result.code;
        invite.hidden = false;
        status.textContent = L("在另一台设备的同一页面粘贴此码，15 分钟内有效。", "Paste this code on the other device within 15 minutes.");
      }
    } catch (err) { status.textContent = err.message; }
    finally { buttons.forEach(button => button.disabled = false); }
  }
  form.onsubmit = e => { e.preventDefault(); submit(true); };
  $("#deviceInvite").onclick = () => submit(false);
  invite.querySelector("button").onclick = () => copyText(output.value);
}

function renderSettingsPage(section) {
  const page = $("#vSettings");
  if (!page.dataset.bound) {
    PGAShell.mount($("#settingsPreferences"), true, "appearance");
    PGAShell.mount($("#fontPreferences"), true, "fonts");
    page.querySelector("[data-devices-refresh]").onclick = renderDeviceSettings;
    bindModels();
    bindDevicePairing();
    page.querySelector(".settings-nav").addEventListener("click", e => {
      const tab = e.target.closest("[data-section]");
      if (tab) renderSettingsPage(tab.dataset.section);
      if (e.target.closest("[data-standalone-chat]")) {
        if (S.settingsFrom === "stage") conversationSidebar.standalone();
        else show("chats");
      }
      if (e.target.closest("#settingsBack")) show(S.settingsFrom || "stage");
    });
    page.dataset.bound = "1";
  }
  const target = section || S.settingsSection;
  S.settingsSection = ["general", "models", "fonts", "devices", "updates"].includes(target) ? target : "general";
  const models = S.settingsSection === "models";
  for (const pane of page.querySelectorAll("[data-settings-pane]")) pane.hidden = pane.dataset.settingsPane !== S.settingsSection;
  if (S.settingsSection === "devices") void renderDeviceSettings();
  page.querySelectorAll("[data-section]").forEach(b => b.setAttribute("aria-current", b.dataset.section === S.settingsSection ? "page" : "false"));
  page.querySelector(".settings-content").scrollTop = 0;
  document.title = L("设置 · PGA", "Settings · PGA");
  history.replaceState(null, "", qs());
  if (models && !M.data && !M.loading) {
    $("#modelsBox").textContent = L("正在读取配置…", "Loading settings…");
    M.loading = loadModels().finally(() => { M.loading = null; });
  }
}

if (document.getElementById("versionApply")) {
  const status = document.getElementById("versionStatus"), apply = document.getElementById("versionApply");
  let applying = false, generation = 0, applied = "";
  async function refresh(install = false) {
    if (applying) return;
    const id = ++generation;
    if (install) {
      apply.disabled = applying = true;
      status.textContent = L("正在检查并更新…", "Checking for and applying updates…");
    }
    try {
      const state = install ? await api("/v1/updates/apply", {body:{}}) : await api("/v1/updates");
      if (id !== generation) return;
      if (state.updated) applied = state.current;
      const version = (state.current || "").slice(0, 8);
      if (!state.checkout) {
        status.textContent = L("发布包安装，请下载对应系统的新版安装包。", "Download the release package for your system to update this installation.");
      } else if (applied && applied === state.current && !state.available) {
        status.textContent = L("源码已更新，请在任务结束后重启服务。涉及依赖或数据库变更时，请运行安装器。", "Source updated. Restart after active tasks finish. Run the installer for dependency or database changes.") + " · " + version;
      } else {
        status.textContent = state.available
          ? L("本地 ", "Installed ") + version + L(" · 远程 ", " · Remote ") + state.remote.slice(0, 8)
          : L("已是最新版本", "Up to date") + " · " + version;
      }
      if (state.available && store.get("pga:update-notified") !== state.remote) {
        toast(L("PGA 有版本变化，请查看设置 → 版本更新", "PGA version changed. See Settings → Software update."));
        store.set("pga:update-notified", state.remote);
      }
    } catch (err) {
      if (id === generation) status.textContent = /not found|404/i.test(err.message)
        ? L("当前服务尚未加载更新功能，请在任务结束后重启 PGA 后端。", "Restart the PGA backend after active tasks finish to enable updates.")
        : err.message;
    } finally {
      if (install) apply.disabled = applying = false;
    }
  }
  apply.onclick = () => refresh(true);
  setTimeout(() => refresh(), 3500);
  setInterval(() => { if (!document.hidden) refresh(); }, 300000);
}
