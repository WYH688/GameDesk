"use strict";

const ui = (id) => document.getElementById(id);
const stateNames = {
  creating: "准备中",
  ready: "就绪",
  running: "运行中",
  waiting: "等待指令",
  paused: "已暂停",
  manual: "人工接管",
  completed: "已完成",
  stopped: "已停止",
  error: "发生错误",
};
const memoryNames = {
  rules: "规则",
  rule: "规则",
  strategy: "策略",
  note: "笔记",
  episode: "每局经验",
  experience: "经验",
};
const eventNames = {
  created: "创建桌面",
  ready: "桌面就绪",
  started: "开始运行",
  start: "开始运行",
  observation: "观察游戏",
  decision: "模型决策",
  actions: "执行操作",
  action: "执行操作",
  memory: "保存记忆",
  rules: "读取规则",
  paused: "已暂停",
  manual: "人工接管",
  resumed: "继续运行",
  stopped: "已停止",
  completed: "运行完成",
  error: "发生错误",
  budget: "达到运行限额",
  episode: "保存本局经验",
};
let sessions = [];
let current = null;
let selectedId = localStorage.getItem("game-desk-session") || "";
let controlToken = "";
let polling = false;
let detailGeneration = 0;
let selectionGeneration = 0;
let traceSummaryGeneration = 0;
let traceDetailGeneration = 0;
let traceImageGeneration = 0;
let traceSummaryRequest = null;
let traceDetailRequest = null;
let traceSummariesSession = "";
let traceSummaries = [];
let selectedTraceId = "";
let traceListSignature = "";
const traceDetails = new Map();
const learningExperienceNames = { candidate: "候选", verified: "已验证", disputed: "有反例", revoked: "已停用" };
const learningExecutionNames = { executed: "已执行", error: "执行出错", interrupted: "已中断" };
const learningResultNames = { success: "成功", failure: "失败", uncertain: "不确定" };
const learningFailureNames = { strategy: "策略", execution: "执行", environment: "环境", unknown: "未知" };
const learningRevocations = new Set();
let learningState = { sessionId: selectedId, data: null, request: null, detail: null };
let noticeTimer;
let screenshotTimer;
let visibleMemories = [];
const conversationDrafts = new Map();
const conversationCache = new Map();
const conversationRequests = new Map();
const conversationErrors = new Map();
const conversationLoadErrors = new Map();
const conversationScroll = new Map();
const pendingMessages = new Set();
const followConversation = new Set();
const memoryDrafts = new Map();
const rulesDrafts = new Map();
let renderedMessageSignature = "";
let focusedEditor = null;
const defaultBudget = { max_steps: 30, max_calls: 30, max_seconds: 300 };
const budgetFields = ["max_steps", "max_calls", "max_seconds"];
const budgetDrafts = new Map();
const pendingActions = new Map();
const pendingDeletes = new Set();
let sessionListRevision = 0;
let renderedBudgetSession = "";
let modelConfigured = true;
let healthGeneration = 0;
let settingsSnapshot = null;
let settingsDirty = false;
let settingsRevision = 0;
let settingsLoadGeneration = 0;
let settingsMutation = 0;
let settingsPending = false;
let keyPending = false;
let createDraftActive = false;
let createBudgetDirty = false;
let createDefaultsPending = false;
let createSubmitting = false;

function renderCreateSubmit() {
  ui("create-submit").disabled = createSubmitting || createDefaultsPending;
  ui("create-reset-budget").disabled = !settingsSnapshot || createSubmitting;
  ui("create-submit").textContent = createSubmitting ? "正在创建…" : createDefaultsPending ? "读取默认值…" : "创建桌面 ↗";
}

function budgetInputId(prefix, field) {
  return prefix + field.replaceAll("_", "-");
}

function readBudget(prefix) {
  const values = Object.fromEntries(budgetFields.map((field) =>
    [field, Number(ui(budgetInputId(prefix, field)).value)]));
  if (budgetFields.some((field) => !Number.isInteger(values[field]) ||
      values[field] < 1 || values[field] > (field === "max_seconds" ? 3600 : 1000))) {
    throw new Error("步骤和调用须为 1–1000 的整数，秒数须为 1–3600 的整数。");
  }
  return values;
}

function writeBudget(prefix, values) {
  for (const field of budgetFields) {
    const input = ui(budgetInputId(prefix, field));
    const value = String(values[field] ?? defaultBudget[field]);
    if (input.value !== value) input.value = value;
  }
}

function sessionBudgetDraft(session) {
  if (!budgetDrafts.has(session.id)) {
    budgetDrafts.set(session.id, { values: { ...(session.budget || defaultBudget) },
      revision: 0, dirty: false, pending: false, feedback: "", focus: null });
  }
  return budgetDrafts.get(session.id);
}

function renderBudget(session) {
  const draft = sessionBudgetDraft(session);
  if (!draft.dirty && !draft.pending) draft.values = { ...(session.budget || defaultBudget) };
  writeBudget("", draft.values);
  ui("budget-save").disabled = draft.pending;
  ui("budget-save").textContent = draft.pending ? "保存中…" : "保存本局设置";
  ui("budget-feedback").textContent = draft.feedback;
  if (renderedBudgetSession !== session.id && draft.focus) {
    const input = ui(draft.focus);
    input.focus({ preventScroll: true });
  }
  renderedBudgetSession = session.id;
}

const settingsFieldIds = {
  base_url: "settings-base-url", model: "settings-model", vision: "settings-vision",
  json_mode: "settings-json-mode",
  request_timeout: "settings-timeout",
};

function settingsFeedback(id, message, error = false) {
  ui(id).textContent = message;
  ui(id).classList.toggle("error", error);
}

function renderSettings() {
  const data = settingsSnapshot;
  for (const [field, id] of Object.entries(settingsFieldIds)) {
    ui(id).disabled = !data || Boolean(data.read_only?.[field]);
  }
  for (const field of budgetFields) {
    ui(budgetInputId("settings-", field)).disabled = !data || Boolean(data.read_only?.default_budget);
  }
  ui("settings-save").disabled = !data || settingsPending || keyPending;
  ui("settings-reset").disabled = !data || settingsPending || keyPending;
  ui("settings-save").textContent = settingsPending ? "保存中…" : "保存设置";
  const keyLocked = !data || Boolean(data.key_read_only);
  ui("settings-api-key").disabled = keyLocked || keyPending;
  ui("settings-key-save").disabled = keyLocked || settingsPending || keyPending;
  ui("settings-key-clear").disabled = keyLocked || !data?.has_api_key || settingsPending || keyPending;
  if (!data) return;
  const sourceLabels = { environment: "环境变量 · 只读", config: "已保存配置", default: "内置默认值" };
  for (const field of [...Object.keys(settingsFieldIds), "default_budget"]) {
    ui(`settings-source-${field.replaceAll("_", "-")}`).textContent =
      sourceLabels[data.sources?.[field]] || "已保存配置";
  }
  ui("settings-key-status").textContent = data.has_api_key ? "已设置" : "未设置";
  ui("settings-key-source").textContent = ({ environment: "environment · 环境变量", dpapi: "dpapi · 本机加密保存", none: "none · 无密钥" })[data.api_key_source] || "none · 无密钥";
  ui("settings-key-note").textContent = data.key_read_only
    ? "当前有效密钥来自环境变量。请在启动环境中更改；此处无法替换或清除。"
    : "密钥仅用于写入，不会回填。保存普通设置不会更改密钥；清除后正在运行的本局仍可继续。";
}

function fillSettingsDraft() {
  if (!settingsSnapshot) return;
  for (const [field, id] of Object.entries(settingsFieldIds)) {
    if (field === "vision" || field === "json_mode") ui(id).checked = Boolean(settingsSnapshot[field]);
    else if (ui(id).value !== String(settingsSnapshot[field])) ui(id).value = settingsSnapshot[field];
  }
  writeBudget("settings-", settingsSnapshot.default_budget || defaultBudget);
}

function acceptSettings(data, { fillDraft = false, initializeCreate = false } = {}) {
  // Read only the public allowlist. Never copy an API-key value into UI state.
  settingsSnapshot = {
    ...Object.fromEntries(Object.keys(settingsFieldIds).map((field) => [field, data[field]])),
    default_budget: { ...(data.default_budget || defaultBudget) },
    sources: { ...data.sources }, read_only: { ...data.read_only },
    has_api_key: Boolean(data.has_api_key), api_key_source: data.api_key_source,
    key_read_only: Boolean(data.key_read_only),
  };
  if (fillDraft) fillSettingsDraft();
  if (initializeCreate && createDraftActive && createDefaultsPending) {
    if (!createBudgetDirty) writeBudget("create-", settingsSnapshot.default_budget);
    createDefaultsPending = false;
    renderCreateSubmit();
  }
  renderSettings();
}

async function loadSettings() {
  if (settingsPending || keyPending) return;
  const generation = ++settingsLoadGeneration;
  const mutation = settingsMutation;
  if (!settingsSnapshot && createDraftActive) {
    createDefaultsPending = true;
    renderCreateSubmit();
  }
  settingsFeedback("settings-load-status", "正在读取设置…");
  renderSettings();
  try {
    const data = await api("/api/settings");
    if (generation !== settingsLoadGeneration || mutation !== settingsMutation) return;
    acceptSettings(data, { fillDraft: !settingsDirty, initializeCreate: true });
    settingsFeedback("settings-load-status", "设置已读取。未保存的修改会保留。 ");
  } catch {
    if (generation !== settingsLoadGeneration || mutation !== settingsMutation) return;
    settingsFeedback("settings-load-status", "无法读取设置，请稍后重新打开重试。", true);
    if (createDraftActive && createDefaultsPending) {
      createDefaultsPending = false;
      renderCreateSubmit();
      ui("create-error").textContent = "无法读取全局默认值，请确认本局限额后创建，或重新打开重试。";
      ui("create-error").hidden = false;
    }
  }
}

function ordinarySettingsValues() {
  const values = {};
  for (const [field, id] of Object.entries(settingsFieldIds)) {
    if (settingsSnapshot.read_only?.[field]) continue;
    values[field] = (field === "vision" || field === "json_mode") ? ui(id).checked :
      field === "request_timeout" ? Number(ui(id).value) : ui(id).value.trim();
  }
  if ("base_url" in values) {
    let valid = false;
    try {
      const url = new URL(values.base_url);
      valid = ["http:", "https:"].includes(url.protocol) && !url.username && !url.password;
    } catch { /* The form shows a sanitized validation message below. */ }
    if (!valid) throw new Error("API 根地址须为不含用户名和密码的 HTTP(S) 地址。");
  }
  if ("model" in values && !values.model) throw new Error("请填写模型名称。");
  if ("request_timeout" in values && (!Number.isFinite(values.request_timeout) ||
      values.request_timeout <= 0 || values.request_timeout > 600)) {
    throw new Error("请求超时须大于 0 且不超过 600 秒。");
  }
  if (!settingsSnapshot.read_only?.default_budget) values.default_budget = readBudget("settings-");
  return values;
}

async function saveSettings() {
  if (!settingsSnapshot || settingsPending || keyPending) return;
  let values;
  try { values = ordinarySettingsValues(); }
  catch (error) { settingsFeedback("settings-feedback", error.message, true); return; }
  const revision = settingsRevision;
  const operation = ++settingsMutation;
  settingsLoadGeneration += 1;
  settingsPending = true;
  settingsFeedback("settings-feedback", "正在保存设置…");
  renderSettings();
  try {
    const data = await api("/api/settings", "PATCH", values);
    if (operation !== settingsMutation) return;
    if (revision === settingsRevision) settingsDirty = false;
    acceptSettings(data, { fillDraft: !settingsDirty });
    settingsFeedback("settings-feedback", settingsDirty ? "已保存提交的设置；新的修改尚未保存。" : "设置已保存。新建桌面将使用这些默认值。");
  } catch (error) {
    if (operation !== settingsMutation) return;
    if (error.status === 503) {
      if (revision === settingsRevision) settingsDirty = false;
      settingsFeedback("settings-feedback", "设置已保存，但模型初始化失败；新的开始已禁用。请检查模型连接后重新保存。", true);
    } else settingsFeedback("settings-feedback", "设置保存失败，请检查输入后重试。未保存的修改已保留。", true);
  } finally {
    settingsPending = false;
    renderSettings();
    await loadSettings();
    await checkHealth();
  }
}

async function changeApiKey(clear = false) {
  if (!settingsSnapshot || settingsSnapshot.key_read_only || settingsPending || keyPending) return;
  const value = ui("settings-api-key").value.trim();
  if (!clear && !value) {
    settingsFeedback("settings-key-feedback", "请输入要保存的密钥。", true);
    return;
  }
  const operation = ++settingsMutation;
  settingsLoadGeneration += 1;
  keyPending = true;
  ui("settings-api-key").value = "";
  settingsFeedback("settings-key-feedback", clear ? "正在清除密钥…" : "正在保存密钥…");
  renderSettings();
  try {
    const data = clear ? await api("/api/settings/api-key", "DELETE") :
      await api("/api/settings/api-key", "PUT", { api_key: value });
    if (operation !== settingsMutation) return;
    acceptSettings(data);
    settingsFeedback("settings-key-feedback", clear ? "密钥已清除。正在运行的本局可继续；新的开始需要重新配置密钥。" : "密钥已保存，不会回显。");
  } catch (error) {
    if (operation !== settingsMutation) return;
    // Never display server details: even a validation error could echo the key.
    settingsFeedback("settings-key-feedback", error.status === 503
      ? "密钥操作已保存，但模型初始化失败；新的开始已禁用。"
      : "密钥操作失败，请重新输入后重试。", true);
  } finally {
    keyPending = false;
    renderSettings();
    await loadSettings();
    await checkHealth();
  }
}

function preserveEditorFocus() {
  const editor = focusedEditor;
  const sessionId = selectedId;
  const generation = selectionGeneration;
  // noVNC focuses its canvas when the connection finishes. Read-only viewing
  // should not interrupt typing while that cross-origin frame is loading.
  setTimeout(() => {
    if (editor && editor === focusedEditor && editor.isConnected &&
        editor.getClientRects().length && sessionId === selectedId &&
        generation === selectionGeneration && current?.state !== "manual" &&
        document.activeElement === ui("desktop-viewer")) {
      editor.focus({ preventScroll: true });
    }
  }, 0);
}

function rememberScroll() {
  const stream = ui("conversation-messages");
  if (!selectedId || !stream.clientHeight) return;
  conversationScroll.set(selectedId, {
    top: stream.scrollTop,
    bottom: stream.scrollHeight - stream.scrollTop - stream.clientHeight < 48,
  });
}

function selectSession(sessionId) {
  if (sessionId === selectedId && current?.id === sessionId) return;
  if (selectedId) {
    conversationDrafts.set(selectedId, ui("conversation-input").value);
    memoryDrafts.set(selectedId, ui("memory-content").value);
    rulesDraft(selectedId).value = ui("rules-content").value;
    const draft = budgetDrafts.get(selectedId);
    if (draft && ui("budget-form").contains(document.activeElement) && document.activeElement.matches("input")) {
      draft.focus = document.activeElement.id;
    }
    rememberScroll();
  }
  selectedId = sessionId;
  selectionGeneration += 1;
  detailGeneration += 1;
  traceSummaryGeneration += 1;
  traceDetailGeneration += 1;
  traceSummaryRequest = null;
  traceSummariesSession = "";
  traceSummaries = [];
  selectedTraceId = "";
  traceListSignature = "";
  traceDetails.clear();
  current = null;
  visibleMemories = [];
  localStorage.setItem("game-desk-session", selectedId);
  ui("session-workspace").inert = true;
  ui("conversation-input").value = conversationDrafts.get(sessionId) || "";
  ui("memory-content").value = memoryDrafts.get(sessionId) || "";
  renderRulesForm();
  ui("memory-scope-notice").hidden = true;
  ui("memory-scope-notice").textContent = "";
  ui("goal-text").textContent = "";
  ui("rules-list").replaceChildren();
  ui("memory-list").replaceChildren();
  ui("event-list").replaceChildren();
  ui("trace-list").replaceChildren();
  ui("trace-load-state").textContent = "";
  renderTraceDetail(null);
  resetLearning(sessionId);
  ui("memory-count").textContent = "0";
  renderedMessageSignature = "";
  renderMessages(conversationCache.get(sessionId) || []);
  renderComposer();
}

function renderComposer() {
  const pending = pendingMessages.has(selectedId);
  ui("conversation-send").disabled = !selectedId || pending;
  ui("conversation-send").textContent = pending ? "发送中…" : "发送 ↗";
  const error = conversationErrors.get(selectedId) || "";
  ui("conversation-error").textContent = error;
  ui("conversation-error").hidden = !error;
  const loadError = conversationLoadErrors.get(selectedId);
  ui("conversation-status").textContent = pending
    ? "正在保存消息…"
    : loadError ? `对话加载失败：${loadError}` : "消息将在下一次决策时读取";
}

function renderMessages(messages) {
  const stream = ui("conversation-messages");
  const signature = JSON.stringify([selectedId, messages]);
  if (renderedMessageSignature === signature) {
    if (followConversation.delete(selectedId)) {
      conversationScroll.set(selectedId, { top: 0, bottom: true });
      stream.scrollTop = stream.scrollHeight;
    }
    return;
  }
  const sameSession = stream.dataset.conversationSession === selectedId;
  if (sameSession) rememberScroll();
  const position = followConversation.has(selectedId)
    ? { top: 0, bottom: true }
    : conversationScroll.get(selectedId) || { top: 0, bottom: true };
  followConversation.delete(selectedId);
  const fragment = document.createDocumentFragment();
  if (!messages.length) {
    const empty = document.createElement("div");
    empty.className = "conversation-empty";
    const title = document.createElement("strong");
    title.textContent = "一起看这一局";
    const copy = document.createElement("p");
    copy.textContent = "补充目标、调整策略，或告诉 Agent 你发现了什么。游戏中的进展和结果也会出现在这里。";
    empty.append(title, copy);
    fragment.append(empty);
  }
  for (const message of messages) {
    const role = message.role === "user" ? "user" : "assistant";
    const article = document.createElement("article");
    article.className = `conversation-message ${role}`;
    article.dataset.messageId = String(message.id);
    article.dataset.messageRole = role;
    article.dataset.messageStatus = String(message.status || "processed");
    const meta = document.createElement("div");
    meta.className = "message-meta";
    const author = document.createElement("span");
    author.className = "message-author";
    author.textContent = role === "user" ? "你" : "Agent";
    const time = document.createElement("time");
    time.textContent = formatTime(message.created_at);
    meta.append(author, time);
    const body = document.createElement("p");
    body.className = "message-body";
    body.textContent = String(message.content ?? "");
    article.append(meta, body);
    const status = document.createElement("p");
    const statusName = ["queued", "processing", "processed"].includes(message.status)
      ? message.status : "processed";
    status.className = `message-status ${statusName}`;
    status.textContent = {
      queued: "已排队 · 等待下一次决策",
      processing: "正在处理",
      processed: role === "user" ? "已处理" : "已回复",
    }[statusName];
    article.append(status);
    if (message.error || message.metadata?.kind === "error") {
      const error = document.createElement("p");
      error.className = "message-error";
      error.textContent = message.error || "本次运行遇到问题，请查看活动记录。";
      article.append(error);
    }
    fragment.append(article);
  }
  stream.replaceChildren(fragment);
  stream.dataset.conversationSession = selectedId;
  renderedMessageSignature = signature;
  conversationScroll.set(selectedId, position);
  stream.scrollTop = position.bottom ? stream.scrollHeight : position.top;
}

async function loadMessages(sessionId) {
  const generation = selectionGeneration;
  const request = (conversationRequests.get(sessionId) || 0) + 1;
  conversationRequests.set(sessionId, request);
  try {
    const data = await api(`/api/sessions/${encodeURIComponent(sessionId)}/messages`);
    if (sessionId !== selectedId || generation !== selectionGeneration ||
        request !== conversationRequests.get(sessionId)) return;
    const messages = asList(data, "messages");
    conversationCache.set(sessionId, messages);
    renderMessages(messages);
    conversationLoadErrors.delete(sessionId);
    renderComposer();
  } catch (error) {
    if (sessionId !== selectedId || generation !== selectionGeneration ||
        request !== conversationRequests.get(sessionId)) return;
    conversationLoadErrors.set(sessionId, error.message);
    renderComposer();
  }
}

async function sendMessage(sessionId, content) {
  if (!sessionId || sessionId !== selectedId || pendingMessages.has(sessionId) || !content.trim()) return;
  const generation = selectionGeneration;
  pendingMessages.add(sessionId);
  conversationErrors.delete(sessionId);
  conversationDrafts.set(sessionId, "");
  ui("conversation-input").value = "";
  renderComposer();
  try {
    await api(`/api/sessions/${encodeURIComponent(sessionId)}/messages`, "POST", {
      content: content.trim(),
    });
    if (sessionId !== selectedId || generation !== selectionGeneration) return;
    followConversation.add(sessionId);
    await loadMessages(sessionId);
  } catch (error) {
    conversationErrors.set(sessionId, `消息未发送：${error.message}`);
    if (!conversationDrafts.get(sessionId)) conversationDrafts.set(sessionId, content);
    if (sessionId === selectedId && !ui("conversation-input").value) {
      ui("conversation-input").value = conversationDrafts.get(sessionId);
    }
  } finally {
    pendingMessages.delete(sessionId);
    if (sessionId === selectedId) renderComposer();
  }
}

function escapeHtml(value) {
  const element = document.createElement("span");
  element.textContent = String(value ?? "");
  return element.innerHTML.replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function asList(data, key) {
  return Array.isArray(data) ? data : data?.[key] || data?.items || [];
}

function notify(message, error = false) {
  clearTimeout(noticeTimer);
  ui("notice").textContent = message;
  ui("notice").classList.toggle("error", error);
  ui("notice").hidden = false;
  noticeTimer = setTimeout(
    () => {
      ui("notice").hidden = true;
    },
    error ? 8500 : 4000,
  );
}

async function api(path, method = "GET", body) {
  const headers = {};
  if (method !== "GET") headers["X-Control-Token"] = controlToken;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = data.detail || data.error || `请求失败 (${response.status})`;
    const error = new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    error.status = response.status;
    throw error;
  }
  return data;
}

function safeWebUrl(value) {
  try {
    const url = new URL(value, location.href);
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch {
    return "";
  }
}

function sourceMarkup(value) {
  const text = String(value || "");
  const url = safeWebUrl(text);
  return /^https?:\/\//i.test(text) && url
    ? `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(text)}</a>`
    : escapeHtml(text);
}

function sessionLabel(session) {
  if (session.name) return session.name;
  try {
    return new URL(session.url).hostname;
  } catch {
    return "游戏桌面";
  }
}

function renderSessions() {
  ui("session-count").textContent = sessions.length;
  const html = sessions.length
    ? sessions
        .map(
          (session) =>
            `<div class="session-row"><button type="button" class="session-item ${session.id === selectedId ? "active" : ""}" data-session="${escapeHtml(session.id)}" aria-current="${session.id === selectedId ? "true" : "false"}"><span class="session-item-title"><i class="status-dot ${escapeHtml(session.state)}"></i><span>${escapeHtml(sessionLabel(session))}</span></span><small>${escapeHtml(stateNames[session.state] || session.state)} · ${escapeHtml(session.url)}</small></button><button type="button" class="session-delete" data-session-delete="${escapeHtml(session.id)}" aria-label="删除「${escapeHtml(sessionLabel(session))}」" title="删除游戏对话" ${session.state === "creating" || pendingDeletes.has(session.id) ? "disabled" : ""}>${pendingDeletes.has(session.id) ? "删除中…" : "删除"}</button></div>`,
        )
        .join("")
    : '<p class="sidebar-empty">还没有游戏桌面</p>';
  if (ui("session-list").innerHTML !== html) ui("session-list").innerHTML = html;
}

function viewerUrl(session) {
  if (!session.viewer_url) return "";
  const safe = safeWebUrl(session.viewer_url);
  if (!safe) return "";
  const url = new URL(safe);
  if (!["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)) return "";
  url.searchParams.set("autoconnect", "1");
  url.searchParams.set("resize", "scale");
  url.searchParams.set("view_only", session.state === "manual" ? "0" : "1");
  return url.href;
}

function refreshScreenshot() {
  if (!current || ui("desktop-screenshot").hidden) return;
  ui("desktop-screenshot").src =
    `/api/sessions/${encodeURIComponent(current.id)}/screenshot?t=${Date.now()}`;
}

function renderDesktop(session) {
  const viewer = viewerUrl(session);
  const desktopReady = !["creating"].includes(session.state) && Boolean(viewer);
  ui("desktop-viewer").hidden = !desktopReady;
  ui("desktop-screenshot").hidden =
    Boolean(viewer) || session.state === "creating";
  ui("desktop-placeholder").hidden =
    desktopReady || !ui("desktop-screenshot").hidden;
  if (desktopReady && ui("desktop-viewer").dataset.viewer !== viewer) {
    ui("desktop-viewer").dataset.viewer = viewer;
    ui("desktop-viewer").src = viewer;
  }
  if (!viewer) {
    ui("desktop-viewer").removeAttribute("src");
    delete ui("desktop-viewer").dataset.viewer;
  }
  ui("open-viewer").hidden = !desktopReady;
  ui("open-viewer").href = viewer || "#";
  ui("desktop-mode").textContent =
    session.state === "manual" ? "人工接管 · 可操作" : "只读观察";
  ui("desktop-dot").style.background =
    session.state === "manual" ? "#e3bd6b" : "#8ca984";
  const width = session.width || session.desktop_width || 1280;
  const height = session.height || session.desktop_height || 800;
  ui("desktop-caption").textContent = `虚拟桌面 · ${width} × ${height}`;
  clearInterval(screenshotTimer);
  if (!ui("desktop-screenshot").hidden) {
    refreshScreenshot();
    screenshotTimer = setInterval(refreshScreenshot, 3000);
  }
}

function renderSession(session) {
  const changed =
    current?.id !== session.id ||
    current?.state !== session.state ||
    current?.viewer_url !== session.viewer_url;
  current = session;
  ui("session-workspace").inert = false;
  ui("welcome").hidden = true;
  ui("session-workspace").hidden = false;
  ui("inspector").hidden = false;
  ui("session-name").textContent = sessionLabel(session);
  ui("session-url").textContent = session.url;
  ui("session-url").title = session.url;
  ui("session-id").textContent = `会话 ${session.id}`;
  ui("session-state").textContent = stateNames[session.state] || session.state;
  ui("session-state").className = `state-label ${session.state}`;
  ui("session-error").hidden = !session.error;
  ui("session-error").textContent = session.error === "Model API request failed (ReadTimeout)"
    ? "等待模型响应超时（ReadTimeout）。请检查模型服务状态，或在「全局设置」中增加「请求超时」并保存，然后点击「开始 Agent」重新运行。"
    : session.error || "";
  ui("goal-text").textContent = session.goal || "尚未设置目标";
  const running = session.state === "running";
  const resumable = ["paused", "manual"].includes(session.state);
  ui("start-agent").hidden = running || resumable;
  const actions = pendingActions.get(session.id) || new Set();
  ui("start-agent").disabled = session.state === "creating" || modelConfigured === false || actions.has("start");
  ui("pause-agent").hidden = !running;
  ui("pause-agent").disabled = actions.has("pause");
  ui("resume-agent").hidden = !resumable;
  ui("resume-agent").disabled = actions.has("resume");
  ui("resume-agent").textContent =
    session.state === "manual" ? "▶ 交还 Agent" : "▶ 继续 Agent";
  ui("stop-agent").hidden = !running && !resumable && session.state !== "waiting";
  ui("stop-agent").disabled = actions.has("stop");
  ui("manual-control").hidden = session.state === "manual";
  ui("manual-control").disabled = session.state === "creating" || actions.has("manual");
  ui("delete-session").disabled = session.state === "creating" || pendingDeletes.has(session.id);
  renderBudget(session);
  const budget = session.active_budget || session.budget || session.run_budget || defaultBudget;
  ui("steps-metric").innerHTML =
    `${Number(session.steps || 0)} <small>/ ${Number(budget.max_steps || ui("max-steps").value)}</small>`;
  ui("calls-metric").innerHTML =
    `${Number(session.calls || 0)} <small>/ ${Number(budget.max_calls || ui("max-calls").value)}</small>`;
  const elapsed = Math.max(
    0,
    Math.round(session.elapsed_seconds || session.elapsed || 0),
  );
  ui("time-metric").innerHTML =
    `${elapsed}s <small>/ ${Number(budget.max_seconds || ui("max-seconds").value)}s</small>`;
  if (changed) renderDesktop(session);
  renderEvents(session.events || []);
  renderRules(session, session.memories || []);
  renderRulesForm();
  const scopeNotice = session.memory_scope_notice || "";
  ui("memory-scope-notice").textContent = scopeNotice;
  ui("memory-scope-notice").hidden = !scopeNotice;
}

function rulesDraft(sessionId) {
  if (!rulesDrafts.has(sessionId)) {
    rulesDrafts.set(sessionId, { value: "", revision: 0, pending: false, error: "", status: "" });
  }
  return rulesDrafts.get(sessionId);
}

function renderRulesForm() {
  const draft = rulesDraft(selectedId);
  if (ui("rules-content").value !== draft.value) ui("rules-content").value = draft.value;
  ui("rules-save").disabled = !selectedId || draft.pending;
  ui("rules-save").textContent = draft.pending ? "保存中…" : "保存规则";
  ui("rules-status").textContent = draft.status;
  ui("rules-error").textContent = draft.error;
  ui("rules-error").hidden = !draft.error;
  ui("rules-content").setAttribute("aria-invalid", String(Boolean(draft.error)));
}

function renderRules(session, memories) {
  const items = memories.filter((memory) =>
    ["rule", "rules"].includes(memory.kind),
  );
  const html = items.length
    ? items
        .map(
          (item) =>
            `<article class="rule-item"><p>${escapeHtml(item.content)}</p><div class="source">${sourceMarkup(item.source || "游戏页面")}</div></article>`,
        )
        .join("")
    : '<p class="empty-copy">当前对话还没有保存规则。Agent 会从游戏页面读取玩法，你也可以在下方补充。</p>';
  if (ui("rules-list").innerHTML !== html) ui("rules-list").innerHTML = html;
}

function renderMemory(memories) {
  visibleMemories = memories;
  ui("memory-count").textContent = memories.length;
  const list = ui("memory-list");
  const editor = list.contains(document.activeElement) &&
    document.activeElement.matches("textarea") ? document.activeElement : null;
  const selection = editor && [editor.selectionStart, editor.selectionEnd, editor.selectionDirection];
  const cards = new Map(Array.from(list.querySelectorAll("[data-memory-card]"),
    (card) => [card.dataset.memoryCard, card]));
  const ids = new Set(memories.map((memory) => String(Number(memory.id))));
  cards.forEach((card, id) => {
    if (!ids.has(id)) card.remove();
  });
  if (!memories.length) {
    list.innerHTML = '<p class="empty-copy">当前对话还没有记忆。Agent 阅读规则和完成游戏后，会逐步积累经验。</p>';
    return;
  }
  list.querySelector(".empty-copy")?.remove();
  memories.forEach((memory, index) => {
    const id = String(Number(memory.id));
    const fresh = document.createElement("article");
    fresh.className = "memory-card";
    fresh.dataset.memoryCard = id;
    fresh.innerHTML = `<div class="memory-card-top"><span class="memory-kind">${escapeHtml(memoryNames[memory.kind] || memory.kind || "经验")}</span><time>${escapeHtml(formatTime(memory.created_at || memory.timestamp))}</time></div><p class="memory-content">${escapeHtml(memory.content || memory.summary)}</p><div class="source">${sourceMarkup(memory.source)}</div><div class="memory-actions"><button class="quiet-button" type="button" data-memory-edit="${id}">编辑</button><button class="quiet-button danger-button" type="button" data-memory-delete="${id}">删除</button></div>`;
    const card = cards.get(id) || fresh;
    if (card !== fresh) {
      // Reconcile each card while keeping its own editor and request controls.
      [".memory-card-top", ".source"].forEach((selector) => {
        const node = card.querySelector(selector);
        const html = fresh.querySelector(selector).innerHTML;
        if (node.innerHTML !== html) node.innerHTML = html;
      });
      if (!card.querySelector("[data-memory-edit-form]")) {
        const content = card.querySelector(".memory-content");
        const updated = fresh.querySelector(".memory-content");
        if (!content) card.querySelector(".source").before(updated);
        else if (content.textContent !== updated.textContent) content.textContent = updated.textContent;
      }
    }
    if (list.children[index] !== card) list.insertBefore(card, list.children[index] || null);
  });
  // Moving an existing card to match server order can blur its textarea.
  if (editor?.isConnected && document.activeElement !== editor) {
    editor.focus({ preventScroll: true });
    editor.setSelectionRange(...selection);
  }
}

function formatTime(value) {
  if (!value) return "";
  const date = new Date(typeof value === "number" ? value * 1000 : value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function eventDescription(event) {
  const payload = event.payload || event.data || {};
  if (typeof payload === "string") return payload;
  if (event.kind === "decision")
    return payload.thought || payload.decision?.thought || "";
  if (payload.actions)
    return payload.actions
      .map(
        (action) =>
          `${action.type}${action.key ? ` ${action.key}` : ""}${action.x !== undefined ? ` (${action.x}, ${action.y})` : ""}`,
      )
      .join(" · ");
  return (
    payload.message ||
    payload.reason ||
    payload.summary ||
    payload.error ||
    payload.content ||
    event.message ||
    ""
  );
}

function renderEvents(events) {
  const recent = events.slice(-60).reverse();
  const html = recent.length
    ? recent
        .map(
          (event) =>
            `<li class="event-item ${event.kind === "error" ? "error" : ""}"><time class="event-time">${escapeHtml(formatTime(event.created_at || event.timestamp))}</time><p class="event-title">${escapeHtml(eventNames[event.kind] || event.kind)}</p><p class="event-description">${escapeHtml(eventDescription(event))}</p></li>`,
        )
        .join("")
    : '<li class="empty-copy">开始 Agent 后，活动会显示在这里。</li>';
  if (ui("event-list").innerHTML !== html) ui("event-list").innerHTML = html;
}

function tracePanelSelected() {
  return ui("tab-events").classList.contains("active");
}

function renderTraceList(traces) {
  const list = ui("trace-list");
  const signature = JSON.stringify([selectedTraceId, traces]);
  if (signature === traceListSignature) return;
  traceListSignature = signature;
  const focusedId = list.contains(document.activeElement) ? document.activeElement.dataset.traceId : "";
  const fragment = document.createDocumentFragment();
  if (!traces.length) {
    const empty = document.createElement("li");
    empty.className = "empty-copy";
    empty.textContent = "当前对话还没有模型调用记录。";
    fragment.append(empty);
    list.replaceChildren(fragment);
    return;
  }
  for (const [index, trace] of traces.entries()) {
    const item = document.createElement("li");
    item.className = "trace-item";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "trace-summary";
    button.dataset.traceId = String(trace.id);
    button.setAttribute("aria-controls", "trace-detail");
    button.setAttribute("aria-expanded", String(String(trace.id) === selectedTraceId));

    const heading = document.createElement("span");
    heading.className = "trace-summary-heading";
    const model = document.createElement("strong");
    model.className = "trace-model";
    model.textContent = `第 ${index + 1} 次 · #${trace.id} · ${trace.model || "模型调用"}`;
    const status = document.createElement("span");
    const statusClass = trace.status === "success" ? "success"
      : ["pending", "response_received"].includes(trace.status) ? "pending" : "failure";
    status.className = `trace-status-badge ${statusClass}`;
    status.textContent = String(trace.status || "pending");
    heading.append(model, status);

    const metadata = document.createElement("span");
    metadata.className = "trace-summary-meta";
    const timestamp = document.createElement("time");
    timestamp.dateTime = String(trace.created_at || trace.timestamp || "");
    timestamp.textContent = timestamp.dateTime;
    metadata.append(timestamp);
    if (trace.http_status !== null && trace.http_status !== undefined) {
      const httpStatus = document.createElement("span");
      httpStatus.textContent = `HTTP ${trace.http_status}`;
      metadata.append(httpStatus);
    }
    button.append(heading, metadata);
    if (trace.error) {
      const error = document.createElement("span");
      error.className = "trace-summary-error";
      error.textContent = String(trace.error);
      button.append(error);
    }
    item.append(button);
    fragment.append(item);
  }
  list.replaceChildren(fragment);
  if (focusedId) {
    const focused = [...list.querySelectorAll("[data-trace-id]")].find((button) => button.dataset.traceId === focusedId);
    focused?.focus({ preventScroll: true });
  }
}

function renderTraceDetail(trace, loading = false) {
  const panel = ui("trace-detail");
  panel.hidden = !trace && !loading;
  const image = ui("trace-screenshot");
  if (!trace) {
    traceImageGeneration += 1;
    delete panel.dataset.selectedTrace;
    ui("trace-include-image").checked = false;
    ui("trace-include-image").disabled = true;
    ui("trace-image-state").textContent = "";
    image.hidden = true;
    image.removeAttribute("src");
    ui("trace-status").textContent = loading ? "正在加载调用详情…" : "";
    ui("trace-error").hidden = true;
    ui("trace-error").textContent = "";
    ui("trace-request").textContent = "";
    ui("trace-response").textContent = "";
    ui("trace-response-state").hidden = true;
    ui("trace-response-state").textContent = "";
    ui("trace-metadata").textContent = "";
    return;
  }

  if (panel.dataset.selectedTrace !== String(trace.id)) ui("trace-include-image").checked = false;
  panel.dataset.selectedTrace = String(trace.id);
  const status = String(trace.status || "pending");
  const httpStatus = trace.http_status === null || trace.http_status === undefined
    ? "" : ` · HTTP ${trace.http_status}`;
  const timestamp = String(trace.created_at || trace.timestamp || "");
  ui("trace-status").textContent = `${status}${httpStatus}${timestamp ? ` · ${timestamp}` : ""}`;
  ui("trace-metadata").textContent = [
    `调用 #${trace.id}`,
    trace.endpoint || "",
    trace.completed_at ? `完成：${trace.completed_at}` : "",
  ].filter(Boolean).join(" · ");
  const error = trace.error ? String(trace.error) : "";
  ui("trace-error").textContent = error;
  ui("trace-error").hidden = !error;
  void renderTraceRequest(trace);
  const response = String(trace.response_body ?? trace.raw_response ?? "");
  ui("trace-response").textContent = response;
  ui("trace-response-state").hidden = response.length > 0;
  ui("trace-response-state").textContent = response.length > 0 ? ""
    : status === "pending" ? "等待模型返回；收到后会自动更新。"
      : status === "network_error" ? "本次请求未收到模型响应正文，请查看上方错误。"
        : "模型返回的响应正文为空。";
  image.alt = `模型调用 ${trace.id} 的游戏截图`;
  const screenshot = traceScreenshotUrl(trace);
  if (image.getAttribute("src") !== screenshot) image.src = screenshot;
  image.hidden = false;
}

function traceResourceUrl(trace) {
  return `/api/sessions/${encodeURIComponent(trace.session_id || selectedId)}/traces/${encodeURIComponent(trace.id)}`;
}

function traceScreenshotUrl(trace) {
  return `${traceResourceUrl(trace)}/screenshot`;
}

const traceLegacyImageMarker = "[image data stored separately]";
const traceImageMarker = /^\[image data stored separately(?::\d+)?\]$/;

function replaceTraceImageReferences(value, replace) {
  const visit = (item) => {
    if (Array.isArray(item)) return item.map(visit);
    if (!item || typeof item !== "object") return item;
    const copy = Object.fromEntries(Object.entries(item).map(([key, child]) => [key, visit(child)]));
    if (item.type === "input_image" && typeof item.image_url === "string" && traceImageMarker.test(item.image_url)) {
      copy.image_url = replace(item.image_url);
    } else if (item.type === "image_url" && typeof item.image_url?.url === "string" && traceImageMarker.test(item.image_url.url)) {
      copy.image_url.url = replace(item.image_url.url);
    }
    return copy;
  };
  return visit(value);
}

async function fetchTraceImageDataUrl(url) {
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const blob = await response.blob();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("图片读取失败"));
    reader.onabort = () => reject(new Error("图片读取已取消"));
    reader.readAsDataURL(blob);
  });
}

async function renderTraceRequest(trace) {
  const generation = ++traceImageGeneration;
  const detail = traceDetailGeneration;
  const selection = selectionGeneration;
  const sessionId = selectedId;
  const request = trace.request_json ?? trace.request ?? {};
  ui("trace-request").textContent = typeof request === "string" ? request : JSON.stringify(request, null, 2);
  ui("trace-image-state").textContent = "";
  let parsed;
  try { parsed = typeof request === "string" ? JSON.parse(request) : request; }
  catch { parsed = null; }
  const markers = new Set();
  replaceTraceImageReferences(parsed, (marker) => {
    markers.add(marker);
    return marker;
  });
  ui("trace-include-image").disabled = markers.size === 0;
  if (!ui("trace-include-image").checked || ui("trace-include-image").disabled) return;
  const isCurrent = () => generation === traceImageGeneration && detail === traceDetailGeneration &&
    selection === selectionGeneration && sessionId === selectedId &&
    selectedTraceId === String(trace.id) && tracePanelSelected() && ui("trace-include-image").checked;
  ui("trace-image-state").textContent = "正在加载图片 Base64…";
  try {
    const imageUrls = new Map([[traceLegacyImageMarker, traceScreenshotUrl(trace)]]);
    for (const image of trace.request_images || []) {
      if (Number.isInteger(image.index) && image.index >= 0 &&
          image.marker === `[image data stored separately:${image.index}]` &&
          image.url === `${traceResourceUrl(trace)}/images/${image.index}`) {
        imageUrls.set(image.marker, image.url);
      }
    }
    const entries = [...markers].map((marker) => {
      const url = imageUrls.get(marker);
      if (!url) throw new Error(`找不到图片记录 ${marker}`);
      return [marker, url];
    });
    const images = new Map(await Promise.all(entries.map(async ([marker, url]) =>
      [marker, await fetchTraceImageDataUrl(url)],
    )));
    if (!isCurrent()) return;
    const restored = replaceTraceImageReferences(parsed, (marker) => images.get(marker));
    ui("trace-request").textContent = JSON.stringify(restored, null, 2);
    ui("trace-image-state").textContent = "已显示完整图片 Base64。";
  } catch (error) {
    if (!isCurrent()) return;
    ui("trace-image-state").textContent = `图片 Base64 加载失败：${error.message}。取消勾选后可重试。`;
  }
}

async function loadModelTraces(sessionId, { force = false } = {}) {
  if (!sessionId || sessionId !== selectedId || !tracePanelSelected()) return;
  if (traceSummaryRequest?.sessionId === sessionId) return traceSummaryRequest.promise;
  if (!force && traceSummariesSession === sessionId) return;

  const selection = selectionGeneration;
  const generation = ++traceSummaryGeneration;
  ui("trace-load-state").textContent = "正在加载模型调用记录…";
  const request = { sessionId, promise: null };
  request.promise = (async () => {
    try {
      const data = await api(`/api/sessions/${encodeURIComponent(sessionId)}/traces`);
      if (generation !== traceSummaryGeneration || selection !== selectionGeneration ||
          sessionId !== selectedId || !tracePanelSelected()) return;
      const previous = new Map(traceSummaries.map((trace) => [String(trace.id), JSON.stringify(trace)]));
      traceSummaries = asList(data, "traces").slice().sort((left, right) => {
        const leftTime = new Date(left.created_at || left.timestamp || 0).getTime() || 0;
        const rightTime = new Date(right.created_at || right.timestamp || 0).getTime() || 0;
        return leftTime - rightTime || Number(left.id || 0) - Number(right.id || 0);
      });
      traceSummariesSession = sessionId;
      let selectedChanged = false;
      for (const trace of traceSummaries) {
        const id = String(trace.id);
        if (previous.has(id) && previous.get(id) !== JSON.stringify(trace)) {
          traceDetails.delete(id);
          if (id === selectedTraceId) selectedChanged = true;
        }
      }
      if (!traceSummaries.some((trace) => String(trace.id) === selectedTraceId)) {
        selectedTraceId = "";
        traceDetailGeneration += 1;
        renderTraceDetail(null);
      }
      renderTraceList(traceSummaries);
      ui("trace-load-state").textContent = "";
      const detailLoading = traceDetailRequest?.id === selectedTraceId &&
        traceDetailRequest.sessionId === sessionId && traceDetailRequest.generation === traceDetailGeneration;
      if (selectedTraceId && (selectedChanged || (!traceDetails.has(selectedTraceId) && !detailLoading))) {
        void loadTraceDetail(selectedTraceId, { force: selectedChanged });
      }
    } catch (error) {
      if (generation !== traceSummaryGeneration || selection !== selectionGeneration ||
          sessionId !== selectedId || !tracePanelSelected()) return;
      traceSummariesSession = "";
      ui("trace-load-state").textContent = `模型调用记录加载失败：${error.message}`;
      renderTraceList([]);
    } finally {
      if (traceSummaryRequest === request) traceSummaryRequest = null;
    }
  })();
  traceSummaryRequest = request;
  return request.promise;
}

async function selectTrace(traceId) {
  if (!current || current.id !== selectedId) return;
  const id = String(traceId);
  if (selectedTraceId === id && !ui("trace-detail").hidden) {
    selectedTraceId = "";
    traceDetailGeneration += 1;
    renderTraceList(traceSummaries);
    renderTraceDetail(null);
    return;
  }

  selectedTraceId = id;
  renderTraceList(traceSummaries);
  renderTraceDetail(null, true);
  await loadTraceDetail(id);
}

async function loadTraceDetail(id, { force = false } = {}) {
  const sessionId = selectedId;
  const selection = selectionGeneration;
  const generation = ++traceDetailGeneration;
  const request = { id, sessionId, generation };
  traceDetailRequest = request;
  const isCurrent = () => sessionId === selectedId && selection === selectionGeneration &&
    current?.id === sessionId && generation === traceDetailGeneration && selectedTraceId === id && tracePanelSelected();
  try {
    let detail = force ? null : traceDetails.get(id);
    if (!detail) {
      const data = await api(
        `/api/sessions/${encodeURIComponent(sessionId)}/traces/${encodeURIComponent(id)}`,
      );
      if (!isCurrent()) return;
      detail = data.trace || data;
      traceDetails.set(id, detail);
    }
    if (isCurrent()) renderTraceDetail(detail);
  } catch (error) {
    if (!isCurrent()) return;
    renderTraceDetail(null, true);
    ui("trace-status").textContent = "调用详情加载失败";
    ui("trace-error").textContent = error.message;
    ui("trace-error").hidden = false;
  } finally {
    if (traceDetailRequest === request) traceDetailRequest = null;
  }
}

function learningPanelSelected() {
  return !ui("panel-learning").hidden;
}

function learningElement(tag, value, className) {
  const element = document.createElement(tag);
  element.textContent = value;
  if (className) element.className = className;
  return element;
}

function learningButton(label) {
  const button = learningElement("button", label, "quiet-button");
  button.type = "button";
  return button;
}

function learningStatus(id, message, error = false) {
  const output = ui(id);
  if (output.textContent !== message) output.textContent = message;
  output.classList.toggle("error", error);
}

function learningPath(sessionId) {
  return `/api/sessions/${encodeURIComponent(sessionId)}/learning`;
}

function resetLearning(sessionId) {
  learningState = { sessionId, data: null, request: null, detail: null };
  ui("learning-scope").textContent = "";
  ui("learning-empty").hidden = true;
  ui("learning-transitions-empty").hidden = true;
  ui("learning-experiences").replaceChildren();
  ui("learning-transitions").replaceChildren();
  ui("learning-action-state").hidden = true;
  learningStatus("learning-load-state", sessionId ? "正在加载学习记录…" : "");
  setLearningDetail(null);
}

function learningTag(status, label) {
  const tag = learningElement("span", label, "learning-tag");
  tag.dataset.status = status;
  return tag;
}

function renderLearningExperiences(experiences, sessionId) {
  const cards = experiences.map((experience) => {
    const card = learningElement("li", "", "learning-card");
    const row = learningElement("div", "", "learning-row");
    const tags = learningElement("div", "", "learning-tags");
    tags.append(learningTag(experience.status, learningExperienceNames[experience.status] || "状态未知"));
    if (!experience.owned) tags.append(learningElement("span", "分组共享", "learning-meta"));
    row.append(tags);
    if (experience.owned && experience.status !== "revoked") {
      const revoke = learningButton("停用");
      revoke.dataset.learningRevoke = String(experience.id);
      revoke.disabled = learningRevocations.has(`${learningPath(sessionId)}/experiences/${encodeURIComponent(experience.id)}`);
      row.append(revoke);
    }
    card.append(row, learningElement("p", experience.content || "", "learning-content"));
    if (experience.applicable_when) {
      card.append(learningElement("p", `适用条件：${experience.applicable_when}`, "learning-meta"));
    }
    card.append(learningElement("p", `支持 ${experience.supports ?? 0} · 反例 ${experience.contradictions ?? 0}`, "learning-meta"));
    return card;
  });
  ui("learning-experiences").replaceChildren(...cards);
  ui("learning-empty").hidden = cards.length > 0;
}

function learningFailureLabel(review) {
  return !review?.closed && review?.result === "failure" ? `失败归类：${learningFailureNames[review.failure_kind] || "未知"}` : "";
}

function learningAssessment(transition) {
  if (transition.review?.closed) return "未评估（已关闭）";
  if (transition.review) return learningResultNames[transition.review.result] || "结果未知";
  return transition.execution_status === "executed" && transition.reviewable !== 0 && transition.reviewable !== false
    ? "待评估"
    : "无法评估";
}

function renderLearningTransitions(transitions) {
  const focused = document.activeElement?.dataset.learningTransition;
  const cards = transitions.map((transition) => {
    const card = learningElement("li", "", "learning-card");
    const row = learningElement("div", "", "learning-row");
    const tags = learningElement("div", "", "learning-tags");
    const status = transition.review?.closed ? "closed" : (transition.review?.result || "pending");
    tags.append(
      learningTag(transition.execution_status, learningExecutionNames[transition.execution_status] || "执行状态未知"),
      learningTag(status, learningAssessment(transition)),
    );
    const open = learningButton("查看证据");
    open.dataset.learningTransition = String(transition.id);
    open.setAttribute("aria-controls", "learning-detail");
    open.setAttribute("aria-expanded", String(open.dataset.learningTransition === learningState.detail?.id));
    row.append(tags, open);
    card.append(row, learningElement("p", `预期：${transition.expected_result || "未记录"}`, "learning-content"));
    const meta = [learningFailureLabel(transition.review), formatTime(transition.created_at)].filter(Boolean);
    if (meta.length) card.append(learningElement("p", meta.join(" · "), "learning-meta"));
    return card;
  });
  const list = ui("learning-transitions");
  list.replaceChildren(...cards);
  if (focused) {
    const button = [...list.querySelectorAll("[data-learning-transition]")].find((item) => item.dataset.learningTransition === focused);
    button?.focus({ preventScroll: true });
  }
  ui("learning-transitions-empty").hidden = cards.length > 0;
}

function setLearningDetail(id) {
  const detail = id === null ? null : { id, loadedRevision: null, evidence: "" };
  learningState.detail = detail;
  ui("learning-detail").hidden = !detail;
  learningStatus("learning-detail-state", detail ? "正在加载行动证据" : "");
  ui("learning-detail-review").replaceChildren();
  ui("learning-observations").replaceChildren();
  const actions = ui("learning-actions");
  actions.hidden = true;
  actions.open = false;
  ui("learning-action-list").textContent = "";
  for (const button of ui("learning-transitions").querySelectorAll("[data-learning-transition]")) {
    button.setAttribute("aria-expanded", String(button.dataset.learningTransition === id));
  }
  if (detail) {
    ui("learning-detail").scrollIntoView({ block: "nearest" });
    void loadLearningDetail(learningState);
  }
}

function renderLearningDetail(data, detail, path) {
  const review = data.review;
  const assessed = review && !review.closed;
  const fields = [[assessed ? "模型评估" : "评估状态", learningAssessment(data)]];
  if (review?.closed && review.evidence) fields.push(["系统关闭原因", review.evidence]);
  if (assessed) {
    if (review.result === "failure") fields.push(["失败归类", learningFailureNames[review.failure_kind] || "未知"]);
    if (review.evidence) fields.push(["评估证据", review.evidence]);
    if (review.lesson) fields.push(["经验", review.lesson]);
    if (review.applicable_when) fields.push(["适用条件", review.applicable_when]);
  }
  ui("learning-detail-review").replaceChildren(...fields.flatMap(([label, value]) => [
    learningElement("dt", label), learningElement("dd", value),
  ]));

  const evidence = JSON.stringify([data.before, data.after, data.has_before_image, data.has_after_image, data.actions]);
  if (detail.evidence === evidence) return;
  detail.evidence = evidence;
  const observations = ["before", "after"].map((timing) => {
    const observation = data[timing];
    const label = timing === "before" ? "行动前" : "行动后";
    const figure = learningElement("figure", "");
    figure.append(learningElement("figcaption", label));
    const missing = learningElement("p", "暂无截图", "learning-meta");
    if (data[`has_${timing}_image`]) {
      const image = document.createElement("img");
      image.alt = `${label}截图`;
      if (observation?.width && observation?.height) {
        image.width = observation.width;
        image.height = observation.height;
      }
      image.addEventListener("error", () => {
        missing.textContent = "截图加载失败";
        image.replaceWith(missing);
      }, { once: true });
      image.src = `${path}/screenshots/${timing}`;
      figure.append(image);
    } else {
      figure.append(missing);
    }
    if (observation?.title) figure.append(learningElement("p", observation.title, "learning-content"));
    if (observation?.text) figure.append(learningElement("p", observation.text, "learning-meta"));
    return figure;
  });
  ui("learning-observations").replaceChildren(...observations);
  const actions = Array.isArray(data.actions) ? data.actions : [];
  ui("learning-actions").hidden = !actions.length;
  ui("learning-action-list").textContent = JSON.stringify(actions, null, 2);
}

async function loadLearningDetail(state) {
  const detail = state.detail;
  if (!detail || detail.loading || !learningPanelSelected()) return;
  const { id } = detail;
  const summary = state.data?.transitions.find((transition) => String(transition.id) === id);
  const revision = JSON.stringify([summary?.execution_status, summary?.reviewable, summary?.review]);
  if (detail.loadedRevision === revision) return;
  detail.loading = true;
  const path = `${learningPath(state.sessionId)}/transitions/${encodeURIComponent(id)}`;
  try {
    const data = await api(path);
    if (learningState !== state || state.detail !== detail) return;
    renderLearningDetail(data, detail, path);
    detail.loadedRevision = revision;
    learningStatus("learning-detail-state", "");
  } catch {
    if (learningState === state && state.detail === detail) {
      learningStatus("learning-detail-state", "行动证据加载失败，正在等待重试。", true);
    }
  } finally {
    detail.loading = false;
  }
}

async function loadLearning(sessionId) {
  const state = learningState;
  if (!sessionId || sessionId !== state.sessionId || !learningPanelSelected() || state.request) return;
  const request = {};
  state.request = request;
  if (!state.data && !ui("learning-load-state").textContent) {
    learningStatus("learning-load-state", "正在加载学习记录…");
  }
  try {
    const data = await api(learningPath(sessionId));
    if (learningState !== state || state.request !== request) return;
    const previous = state.data;
    state.data = data;
    ui("learning-scope").textContent = data.learning_scope ? `经验分组：${data.learning_scope}` : "经验范围：仅当前对话";
    if (JSON.stringify(previous?.experiences) !== JSON.stringify(data.experiences)) {
      renderLearningExperiences(data.experiences, sessionId);
    }
    if (JSON.stringify(previous?.transitions) !== JSON.stringify(data.transitions)) {
      renderLearningTransitions(data.transitions);
    }
    learningStatus("learning-load-state", "");
    void loadLearningDetail(state);
  } catch {
    if (learningState === state && state.request === request) {
      learningStatus("learning-load-state", "学习记录加载失败，正在等待重试。", true);
    }
  } finally {
    if (state.request === request) state.request = null;
  }
}

async function revokeLearningExperience(button) {
  const state = learningState;
  const id = button.dataset.learningRevoke;
  const path = `${learningPath(state.sessionId)}/experiences/${encodeURIComponent(id)}`;
  const experience = state.data?.experiences.find((item) => String(item.id) === id);
  if (!experience?.owned || experience.status === "revoked" || learningRevocations.has(path)) return;
  learningRevocations.add(path);
  button.disabled = true;
  ui("learning-action-state").hidden = true;
  try {
    await api(path, "DELETE");
    const active = learningState;
    if (active.sessionId === state.sessionId) {
      // Ignore reads that began before this revocation was acknowledged.
      active.request = null;
      if (active.data) {
        const updated = active.data.experiences.find((item) => String(item.id) === id);
        if (updated) updated.status = "revoked";
        renderLearningExperiences(active.data.experiences, state.sessionId);
      }
      void loadLearning(state.sessionId);
    }
  } catch {
    if (learningState === state) {
      const output = ui("learning-action-state");
      output.textContent = "停用经验失败，请重试。";
      output.hidden = false;
    }
  } finally {
    learningRevocations.delete(path);
    if (learningState.sessionId === state.sessionId) {
      const buttons = ui("learning-experiences").querySelectorAll("[data-learning-revoke]");
      const remaining = Array.from(buttons).find((item) => item.dataset.learningRevoke === id);
      if (remaining) remaining.disabled = false;
    }
  }
}

async function loadCurrent() {
  if (!selectedId) return;
  const generation = ++detailGeneration;
  const id = selectedId;
  const data = await api(`/api/sessions/${encodeURIComponent(id)}`);
  if (generation !== detailGeneration || id !== selectedId) return;
  const session = data.session || data;
  renderSession(session);
  if (tracePanelSelected()) void loadModelTraces(id, { force: true });
  if (learningPanelSelected()) void loadLearning(id);
  const loadMemory = async () => {
    const memoryData = await api(
      `/api/sessions/${encodeURIComponent(id)}/memory`,
    );
    if (generation !== detailGeneration || id !== selectedId) return;
    const memories = asList(memoryData, "memories");
    renderMemory(memories);
    renderRules(session, memories);
  };
  await Promise.all([loadMessages(id), loadMemory()]);
}

function showWelcome() {
  current = null;
  clearInterval(screenshotTimer);
  ui("welcome").hidden = false;
  ui("session-workspace").hidden = true;
  ui("inspector").hidden = true;
  ui("desktop-viewer").removeAttribute("src");
  delete ui("desktop-viewer").dataset.viewer;
}

async function refresh() {
  if (polling) return;
  polling = true;
  const revision = sessionListRevision;
  try {
    const data = await api("/api/sessions");
    if (revision !== sessionListRevision) return;
    sessions = asList(data, "sessions");
    if (!sessions.some((session) => session.id === selectedId))
      selectSession(sessions[0]?.id || "");
    renderSessions();
    if (selectedId) await loadCurrent();
    else showWelcome();
  } catch (error) {
    if (revision !== sessionListRevision) return;
    ui("runtime-status").className = "runtime-status error";
    ui("runtime-status").lastChild.textContent = "服务连接中断";
  } finally {
    polling = false;
  }
}

async function checkHealth() {
  const generation = ++healthGeneration;
  const mutation = settingsMutation;
  try {
    const health = await api("/api/health");
    if (generation !== healthGeneration || mutation !== settingsMutation) return;
    const runtime = health.runtime || health.docker || {};
    const ready =
      runtime.available ??
      runtime.ready ??
      runtime.ok ??
      health.ok ??
      health.status === "ok";
    const model = health.model_configured ?? health.model?.configured;
    modelConfigured = model !== false;
    if (current?.id === selectedId) ui("start-agent").disabled = current.state === "creating" || !modelConfigured || Boolean(pendingActions.get(selectedId)?.has("start"));
    ui("runtime-status").className =
      `runtime-status ${ready ? "ready" : "error"}`;
    ui("runtime-status").innerHTML =
      `<span class="status-dot"></span>${ready ? (model === false ? "桌面就绪 · 模型待配置" : "本地运行环境已连接") : "运行环境需要检查"}`;
    ui("runtime-status").title = runtime.error || runtime.message || "";
  } catch (error) {
    if (generation !== healthGeneration || mutation !== settingsMutation) return;
    ui("runtime-status").className = "runtime-status error";
    ui("runtime-status").innerHTML =
      '<span class="status-dot"></span>服务连接中断';
  }
}

function chooseDemo(kind) {
  ui("game-url").value = `${location.origin}/demos/${kind}/`;
  ui("game-name").value = kind === "2048" ? "2048" : "目标点击";
  ui("game-goal").value =
    kind === "2048"
      ? "阅读游戏规则，用方向键玩 2048，尝试合成 128 或更大的方块。"
      : "阅读游戏规则，点击开始，然后按数字顺序点击 1 到 5，完成游戏。";
  ui("rules-urls").value = "";
  ui("rules-text").value = "";
  ui("create-learning-scope").value = "";
  showCreate();
}

function showCreate() {
  if (!createDraftActive) {
    createDraftActive = true;
    createBudgetDirty = false;
    createDefaultsPending = !settingsSnapshot;
    writeBudget("create-", settingsSnapshot?.default_budget || defaultBudget);
  }
  ui("create-error").hidden = true;
  if (!ui("create-dialog").open) ui("create-dialog").showModal();
  renderCreateSubmit();
  if (!settingsSnapshot) void loadSettings();
}

async function sessionAction(action, button) {
  if (!current || current.id !== selectedId) return;
  const sessionId = current.id;
  const generation = selectionGeneration;
  const actions = pendingActions.get(sessionId) || new Set();
  if (actions.has(action)) return;
  actions.add(action);
  pendingActions.set(sessionId, actions);
  button.disabled = true;
  try {
    await api(
      `/api/sessions/${encodeURIComponent(sessionId)}/${action}`,
      "POST",
    );
    if (sessionId === selectedId && generation === selectionGeneration) await refresh();
  } catch (error) {
    if (sessionId === selectedId && generation === selectionGeneration) notify(error.message, true);
  } finally {
    actions.delete(action);
    if (!actions.size) pendingActions.delete(sessionId);
    if (sessionId === selectedId && current?.id === sessionId) renderSession(current);
  }
}

ui("session-list").addEventListener("click", async (event) => {
  const deleteButton = event.target.closest("[data-session-delete]");
  if (deleteButton) {
    await deleteSession(deleteButton.dataset.sessionDelete);
    return;
  }
  const button = event.target.closest("[data-session]");
  if (!button) return;
  selectSession(button.dataset.session);
  const sessionId = selectedId;
  const generation = selectionGeneration;
  renderSessions();
  try {
    await loadCurrent();
  } catch (error) {
    if (sessionId === selectedId && generation === selectionGeneration) notify(error.message, true);
  }
});
ui("new-session").addEventListener("click", showCreate);
ui("welcome-create").addEventListener("click", showCreate);
ui("close-create").addEventListener("click", () => ui("create-dialog").close());
ui("open-settings").addEventListener("click", () => {
  if (!ui("settings-dialog").open) ui("settings-dialog").showModal();
  void loadSettings();
});
ui("close-settings").addEventListener("click", () => ui("settings-dialog").close());
ui("settings-dialog").addEventListener("click", (event) => {
  if (event.target === ui("settings-dialog")) ui("settings-dialog").close();
});
ui("settings-dialog").addEventListener("close", () => { ui("settings-api-key").value = ""; });
ui("settings-form").addEventListener("input", () => {
  settingsDirty = true;
  settingsRevision += 1;
  settingsFeedback("settings-feedback", "有尚未保存的修改。");
});
ui("settings-form").addEventListener("submit", (event) => {
  event.preventDefault();
  void saveSettings();
});
ui("settings-reset").addEventListener("click", () => {
  settingsRevision += 1;
  settingsDirty = false;
  fillSettingsDraft();
  settingsFeedback("settings-feedback", "已恢复已保存的设置。");
});
ui("api-key-form").addEventListener("submit", (event) => {
  event.preventDefault();
  void changeApiKey();
});
ui("settings-key-clear").addEventListener("click", () => void changeApiKey(true));
for (const field of budgetFields) {
  ui(budgetInputId("create-", field)).addEventListener("input", () => { createBudgetDirty = true; });
  ui(budgetInputId("", field)).addEventListener("input", () => {
    if (!current || current.id !== selectedId) return;
    const draft = sessionBudgetDraft(current);
    draft.values = Object.fromEntries(budgetFields.map((name) => [name, ui(budgetInputId("", name)).value]));
    draft.revision += 1;
    draft.dirty = true;
    draft.feedback = "有尚未保存的修改；开始 Agent 使用已保存的本局设置。";
    ui("budget-feedback").textContent = draft.feedback;
  });
}
ui("create-reset-budget").addEventListener("click", () => {
  if (!settingsSnapshot || createSubmitting) return;
  writeBudget("create-", settingsSnapshot?.default_budget || defaultBudget);
  createBudgetDirty = true;
  createDefaultsPending = false;
});
ui("budget-form").addEventListener("focusin", (event) => {
  if (current?.id === selectedId && event.target.matches("input")) {
    sessionBudgetDraft(current).focus = event.target.id;
  }
});
ui("budget-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!current || current.id !== selectedId) return;
  const sessionId = current.id;
  const draft = sessionBudgetDraft(current);
  if (draft.pending) return;
  let values;
  try { values = readBudget(""); }
  catch (error) { draft.feedback = error.message; renderBudget(current); return; }
  const revision = draft.revision;
  draft.pending = true;
  draft.feedback = "正在保存本局设置…";
  detailGeneration += 1;
  renderBudget(current);
  try {
    const data = await api(`/api/sessions/${encodeURIComponent(sessionId)}/budget`, "PATCH", values);
    const saved = (data.session || data).budget || values;
    if (draft.revision === revision) {
      draft.values = { ...saved };
      draft.dirty = false;
    }
    draft.feedback = draft.dirty ? "本局设置已保存；新的修改尚未保存。" : "本局设置已保存，下次开始生效；当前轮次和继续运行保持原限额。";
    // Invalidate any poll that began before this save was acknowledged.
    if (sessionId === selectedId) {
      detailGeneration += 1;
      if (current?.id === sessionId) current.budget = { ...saved };
    }
  } catch {
    draft.feedback = "本局设置保存失败，未保存的修改已保留，请重试。";
  } finally {
    draft.pending = false;
    if (current?.id === sessionId && selectedId === sessionId) renderBudget(current);
  }
});
ui("conversation-input").addEventListener("input", () => {
  if (selectedId) conversationDrafts.set(selectedId, ui("conversation-input").value);
});
ui("conversation-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.isComposing) {
    event.preventDefault();
    ui("conversation-form").requestSubmit();
  }
});
ui("conversation-messages").addEventListener("scroll", rememberScroll);
document.addEventListener("focusin", (event) => {
  if (event.target === ui("desktop-viewer")) return;
  focusedEditor = event.target.matches("textarea, input") ? event.target : null;
});
document.addEventListener("pointerdown", (event) => {
  if (event.target !== focusedEditor) focusedEditor = null;
});
window.addEventListener("blur", preserveEditorFocus);
ui("desktop-viewer").addEventListener("focus", preserveEditorFocus);
ui("conversation-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const sessionId = selectedId;
  const content = ui("conversation-input").value;
  if (!content.trim()) {
    ui("conversation-input").focus();
    return;
  }
  ui("conversation-input").focus({ preventScroll: true });
  await sendMessage(sessionId, content);
});
document
  .querySelectorAll("[data-demo]")
  .forEach((button) =>
    button.addEventListener("click", () => chooseDemo(button.dataset.demo)),
  );
ui("create-dialog").addEventListener("click", (event) => {
  if (event.target === ui("create-dialog")) ui("create-dialog").close();
});
ui("create-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (createSubmitting || createDefaultsPending) return;
  createSubmitting = true;
  renderCreateSubmit();
  ui("create-error").hidden = true;
  try {
    const learningScope = ui("create-learning-scope").value.trim();
    const data = await api("/api/sessions", "POST", {
      url: ui("game-url").value.trim(),
      name: ui("game-name").value.trim(),
      goal: ui("game-goal").value.trim(),
      rules_urls: ui("rules-urls")
        .value.split(/\r?\n/)
        .map((url) => url.trim())
        .filter(Boolean),
      rules_text: ui("rules-text").value.trim(),
      budget: readBudget("create-"),
      ...(learningScope ? { learning_scope: learningScope } : {}),
    });
    selectSession((data.session || data).id);
    ui("create-dialog").close();
    ui("create-form").reset();
    createDraftActive = false;
    createBudgetDirty = false;
    createDefaultsPending = false;
    await refresh();
  } catch (error) {
    ui("create-error").textContent = error.message;
    ui("create-error").hidden = false;
  } finally {
    createSubmitting = false;
    renderCreateSubmit();
  }
});
[
  ["start-agent", "start"],
  ["pause-agent", "pause"],
  ["resume-agent", "resume"],
  ["stop-agent", "stop"],
  ["manual-control", "manual"],
].forEach(([id, action]) =>
  ui(id).addEventListener("click", (event) =>
    sessionAction(action, event.currentTarget),
  ),
);
async function deleteSession(sessionId) {
  const session = sessions.find((item) => item.id === sessionId);
  if (!session || session.state === "creating" || pendingDeletes.has(sessionId)) return;
  if (!confirm(`删除「${sessionLabel(session)}」？\n将结束该会话并删除桌面、消息、活动和记忆，无法撤销。`)) return;
  pendingDeletes.add(sessionId);
  renderSessions();
  if (current?.id === sessionId) renderSession(current);
  try {
    await api(`/api/sessions/${encodeURIComponent(sessionId)}`, "DELETE");
    sessionListRevision += 1;
    sessions = sessions.filter((item) => item.id !== sessionId);
    const deletingSelected = selectedId === sessionId;
    if (deletingSelected) selectSession(sessions[0]?.id || "");
    for (const cache of [conversationDrafts, conversationCache, conversationErrors,
      conversationLoadErrors, conversationScroll, memoryDrafts, rulesDrafts, budgetDrafts]) {
      cache.delete(sessionId);
    }
    renderSessions();
    notify(`已删除「${sessionLabel(session)}」`);
    if (deletingSelected) {
      if (selectedId) await loadCurrent();
      else showWelcome();
    }
  } catch (error) {
    notify(error.message, true);
  } finally {
    pendingDeletes.delete(sessionId);
    renderSessions();
    if (current?.id === selectedId) renderSession(current);
  }
}

ui("delete-session").addEventListener("click", () => {
  if (current?.id === selectedId) void deleteSession(current.id);
});
ui("rules-content").addEventListener("input", () => {
  if (!selectedId) return;
  const draft = rulesDraft(selectedId);
  draft.value = ui("rules-content").value;
  draft.revision += 1;
  draft.error = "";
  draft.status = draft.pending ? "正在保存提交的规则；新的修改尚未保存。" : "有尚未保存的规则。";
  renderRulesForm();
});
ui("rules-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!current || current.id !== selectedId) return;
  const sessionId = current.id;
  const draft = rulesDraft(sessionId);
  if (draft.pending) return;
  const content = draft.value.trim();
  if (!content || content.length > 20000) {
    draft.error = !content ? "请填写本游戏规则。" : "规则不能超过 20000 字。";
    renderRulesForm();
    ui("rules-content").focus();
    return;
  }
  const revision = draft.revision;
  draft.pending = true;
  draft.error = "";
  draft.status = "正在保存规则…";
  detailGeneration += 1;
  renderRulesForm();
  try {
    await api(`/api/sessions/${encodeURIComponent(sessionId)}/memory`, "POST", { kind: "rules", content });
    if (draft.revision === revision) draft.value = "";
    draft.status = draft.revision === revision
      ? "规则已保存，下次决策时读取。可在「记忆」中编辑或删除。"
      : "提交的规则已保存；新的修改尚未保存。";
    if (sessionId === selectedId) {
      // Keep the input in sync before a session switch can capture its old value.
      renderRulesForm();
      // Discard reads begun before the save; refresh only the owning conversation.
      detailGeneration += 1;
      try { await loadCurrent(); }
      catch { /* Saved rules will appear on the next successful poll. */ }
    }
  } catch (error) {
    draft.error = `规则保存失败：${error.message}。未保存的修改已保留，请重试。`;
    draft.status = "";
  } finally {
    draft.pending = false;
    if (sessionId === selectedId) renderRulesForm();
  }
});
ui("memory-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!current || current.id !== selectedId) return;
  const sessionId = current.id;
  const generation = selectionGeneration;
  const content = ui("memory-content").value.trim();
  const button = event.currentTarget.querySelector("button");
  button.disabled = true;
  try {
    await api(
      `/api/sessions/${encodeURIComponent(sessionId)}/memory`,
      "POST",
      {
        kind: "note",
        content,
        source: "user",
      },
    );
    if (sessionId !== selectedId || generation !== selectionGeneration) return;
    if (ui("memory-content").value.trim() === content) ui("memory-content").value = "";
    memoryDrafts.set(sessionId, ui("memory-content").value);
    await loadCurrent();
    notify("记忆已保存");
  } catch (error) {
    if (sessionId === selectedId && generation === selectionGeneration) notify(error.message, true);
  } finally {
    button.disabled = false;
  }
});
ui("memory-list").addEventListener("click", async (event) => {
  const editButton = event.target.closest("[data-memory-edit]");
  if (editButton) {
    const memoryId = Number(editButton.dataset.memoryEdit);
    const memory = visibleMemories.find((item) => item.id === memoryId);
    const card = editButton.closest("[data-memory-card]");
    if (!memory || !card || card.querySelector("[data-memory-edit-form]")) return;
    card.querySelector(".memory-content").outerHTML =
      `<form class="memory-edit-form" data-memory-edit-form="${memoryId}"><textarea rows="4" maxlength="20000" required>${escapeHtml(memory.content || memory.summary)}</textarea><div class="memory-actions"><button class="button" type="submit">保存修改</button><button class="quiet-button" type="button" data-memory-cancel>取消</button></div></form>`;
    card.querySelector("textarea").focus();
    return;
  }
  const cancelButton = event.target.closest("[data-memory-cancel]");
  if (cancelButton) {
    cancelButton.closest("[data-memory-edit-form]").remove();
    await loadCurrent();
    return;
  }
  const deleteButton = event.target.closest("[data-memory-delete]");
  if (!deleteButton || !current || current.id !== selectedId) return;
  const sessionId = current.id;
  const generation = selectionGeneration;
  const memoryId = Number(deleteButton.dataset.memoryDelete);
  if (!confirm("删除当前对话的这条游戏记忆？")) return;
  deleteButton.disabled = true;
  try {
    await api(
      `/api/sessions/${encodeURIComponent(sessionId)}/memory/${memoryId}`,
      "DELETE",
    );
    if (sessionId !== selectedId || generation !== selectionGeneration) return;
    await loadCurrent();
    notify("记忆已删除");
  } catch (error) {
    if (sessionId === selectedId && generation === selectionGeneration) notify(error.message, true);
    deleteButton.disabled = false;
  }
});
ui("memory-list").addEventListener("submit", async (event) => {
  const form = event.target.closest("[data-memory-edit-form]");
  if (!form || !current || current.id !== selectedId) return;
  const sessionId = current.id;
  const generation = selectionGeneration;
  event.preventDefault();
  const content = form.querySelector("textarea").value.trim();
  if (!content) {
    form.querySelector("textarea").focus();
    return;
  }
  const memoryId = Number(form.dataset.memoryEditForm);
  const button = form.querySelector('[type="submit"]');
  button.disabled = true;
  try {
    await api(
      `/api/sessions/${encodeURIComponent(sessionId)}/memory/${memoryId}`,
      "PATCH",
      { content },
    );
    if (sessionId !== selectedId || generation !== selectionGeneration) return;
    form.remove();
    await loadCurrent();
    notify("记忆已修改");
  } catch (error) {
    if (sessionId === selectedId && generation === selectionGeneration) notify(error.message, true);
    button.disabled = false;
  }
});
document.querySelectorAll("[data-panel]").forEach((button) =>
  button.addEventListener("click", () => {
    rememberScroll();
    if (tracePanelSelected() !== (button.dataset.panel === "events")) {
      traceSummaryGeneration += 1;
      traceDetailGeneration += 1;
      traceImageGeneration += 1;
      traceSummaryRequest = null;
    }
    document.querySelectorAll("[data-panel]").forEach((tab) => {
      const active = tab === button;
      tab.classList.toggle("active", active);
      tab.setAttribute("aria-selected", String(active));
      ui(`panel-${tab.dataset.panel}`).hidden = !active;
    });
    if (button.dataset.panel === "conversation") {
      const stream = ui("conversation-messages");
      const position = conversationScroll.get(selectedId) || { top: 0, bottom: true };
      stream.scrollTop = position.bottom ? stream.scrollHeight : position.top;
    }
    if (button.dataset.panel === "events" && current?.id === selectedId) {
      if (selectedTraceId && traceDetails.has(selectedTraceId)) renderTraceDetail(traceDetails.get(selectedTraceId));
      void loadModelTraces(selectedId, { force: true });
    }
    if (button.dataset.panel === "learning" && current?.id === selectedId) {
      void loadLearning(selectedId);
    }
  }),
);
ui("learning-experiences").addEventListener("click", (event) => {
  const button = event.target.closest("[data-learning-revoke]");
  if (button) void revokeLearningExperience(button);
});
ui("learning-transitions").addEventListener("click", (event) => {
  const button = event.target.closest("[data-learning-transition]");
  if (!button) return;
  const id = button.dataset.learningTransition;
  setLearningDetail(learningState.detail?.id === id ? null : id);
});
ui("learning-detail-close").addEventListener("click", () => {
  const active = ui("learning-transitions").querySelector('[aria-expanded="true"]');
  setLearningDetail(null);
  active?.focus();
});
ui("trace-list").addEventListener("click", (event) => {
  const button = event.target.closest("[data-trace-id]");
  if (button) void selectTrace(button.dataset.traceId);
});
ui("trace-include-image").addEventListener("change", () => {
  const trace = traceDetails.get(selectedTraceId);
  if (trace && tracePanelSelected()) void renderTraceRequest(trace);
});
ui("refresh-screen").addEventListener("click", () => {
  if (!current) return;
  if (!ui("desktop-viewer").hidden)
    ui("desktop-viewer").src = viewerUrl(current);
  else refreshScreenshot();
});
ui("refresh-all").addEventListener("click", async () => {
  await checkHealth();
  await refresh();
});

async function initialize() {
  try {
    const control = await api("/api/control");
    controlToken = control.token || control.control_token || "";
    await checkHealth();
    await refresh();
    setInterval(refresh, 2000);
    setInterval(checkHealth, 30000);
  } catch (error) {
    notify(`控制台连接失败。${error.message}`, true);
  }
}
initialize();
