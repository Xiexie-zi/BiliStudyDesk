"use strict";

function notice(id, text, kind = "") {
  const el = $(id);
  el.className = "notice " + (text ? kind : "hidden");
  el.textContent = text;
}

function localTime(timestamp) {
  return new Date(timestamp).toLocaleString("zh-CN", {hour12: false});
}

const keyOptional = p => ["local_openai", "ollama"].includes(p);
const isApi = p => !["local_extractive","local_qwen"].includes(p);
function modelTitle(s) {
  if (s.provider_mode === "local_extractive") return "仅字幕";
  if (s.provider_mode === "local_qwen") return "本机 Qwen";
  return s.llm_model || "缺少模型名称";
}
function modelPrivacy(s) {
  if (s.provider_mode === "local_extractive") return "需要先启用本机模型或 API 模型。";
  if (s.provider_mode === "local_qwen") return "本机 Qwen 使用 CPU 生成笔记，字幕不离开本机。";
  const target = keyOptional(s.provider_mode) ? "本机模型服务" : hostLabel(s.llm_base_url);
  return `使用 ${s.llm_model}，标题和字幕会发送到 ${target}。${keyOptional(s.provider_mode) ? "请确认服务的转发设置。" : "可能产生费用。"}`;
}

function hostLabel(url) {
  try { return new URL(url).host; } catch { return "所选模型服务"; }
}

const qwenUrl = /^https:\/\/([a-z0-9-]+)\.(cn-beijing|us-east-1|ap-southeast-1|ap-northeast-1)\.maas\.aliyuncs\.com\/compatible-mode\/v1\/?$/i;
function currentPreset(protocol, url) {
  return state.presets.find(p => p.protocol === protocol &&
    (p.url === url.replace(/\/+$/,"") || (p.id === "qwen" && qwenUrl.test(url))));
}

function readQwenUrl(url) {
  const match = url.match(qwenUrl);
  $("qwenRegion").value = match?.[2].toLowerCase() || "";
  $("qwenWorkspace").value = match?.[1] || "";
}

function setQwenUrl() {
  const region = $("qwenRegion").value;
  const workspace = $("qwenWorkspace").value.trim().toLowerCase();
  const preset = state.presets.find(p => p.id === "qwen");
  const valid = /^(?!sk-|tp-)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(workspace);
  $("setLlmBaseUrl").value = !region ? preset.url :
    valid ? "https://" + workspace + "." + region + ".maas.aliyuncs.com/compatible-mode/v1" : "";
  $("setLlmApiKey").value = "";
  setSuggestions(preset.models);
}

function showSavedMode(s) {
  const previous = state.settings;
  const qwen = s.provider_mode === "local_qwen";
  const remote = isApi(s.provider_mode);
  const noAI = s.provider_mode === "local_extractive";
  const needsKey = remote && !keyOptional(s.provider_mode) && !s.has_llm_api_key;
  const label = needsKey ? "缺少 API Key" : modelTitle(s);
  if (previous?.model_revision !== s.model_revision) {
    $("withNotes").checked = qwen || (previous?.provider_mode === "local_extractive" && $("withNotes").checked && remote);
    // 保留用户为本次任务主动选择的 AI 模式。切换接口时重新选择，避免意外上传。
    homeForm.notes = qwen || (previous?.provider_mode === "local_extractive" && homeForm.notes && remote);
  }
  state.settings = s;
  state.modelMode = remote ? "api" : s.provider_mode;
  state.modelDirty = false;
  $("modeBadge").innerHTML = icon(noAI ? "text" : "spark") + `<span>${esc(label)}</span>` + icon("right");
  $("modeBadge").title = "模型设置 · " + label;
  $("modeBadge").classList.toggle("enabled", !noAI && !needsKey);
  notice("savedProvider", label + (remote ? " · " + hostLabel(s.llm_base_url) : noAI ? " · 不调用 AI" : " · 本机 CPU"));
  notice("batchProvider", label);
  $("notesPrivacy").textContent = modelPrivacy(s);
  notice("reviewProvider", qwen ? "推荐卡需要 API 模型或本地规则。请先切换生成方式。" :
    (remote ? modelPrivacy(s) : "仅字幕模式下，课程卡使用本地规则。") + " 将使用该课程全部已有字幕。", qwen ? "warning" : "");
  $("btnAnalyze").textContent = remote ? "用 AI 生成所选项目" : "本地生成所选项目";
  $("setProviderMode").value = s.llm_protocol || "openai_compatible";
  $("setLlmBaseUrl").value = s.llm_base_url;
  $("setLlmModel").value = s.llm_model;
  $("setStructured").checked = s.llm_structured;
  $("setLlmApiKey").value = "";
  $("clearApiKey").checked = false;
  $("clearApiKeyRow").classList.toggle("hidden", !s.has_llm_api_key);
  const match = currentPreset(s.llm_protocol, s.llm_base_url);
  readQwenUrl(s.llm_base_url);
  $("providerPreset").value = match?.id || "custom";
  $("apiAdvanced").open = !match;
  setSuggestions(match?.models || []);
  $("pinModel").classList.toggle("hidden", !remote);
  updateModelForm();
  renderOutputMode();
}

function setSuggestions(models, shortcuts = true) {
  $("modelChoices").classList.add("hidden");
  $("modelSuggestions").replaceChildren(...models.map(name => new Option(name, name)));
  const quick = shortcuts && models.length > 1 ? models : [];
  $("modelShortcuts").classList.toggle("hidden", !quick.length);
  $("modelShortcuts").innerHTML = quick.map(name => '<button>' + esc(name) + '</button>').join("");
}

function updateModelForm() {
  const remote = state.modelMode === "api", qwen = state.modelMode === "local_qwen";
  const protocol = $("setProviderMode").value;
  const preset = state.presets.find(p => p.id === $("providerPreset").value);
  const local = keyOptional(protocol);
  const saved = state.settings;
  const same = sameSavedService();
  for (const b of $("modelModes").querySelectorAll("button")) b.setAttribute("aria-pressed", b.dataset.mode === state.modelMode);
  for (const b of $("domesticProviders").querySelectorAll("button")) b.setAttribute("aria-pressed", b.dataset.preset === preset?.id);
  for (const b of $("modelShortcuts").children) b.setAttribute("aria-pressed", b.textContent === $("setLlmModel").value);
  $("qwenLocation").classList.toggle("hidden", preset?.id !== "qwen");
  $("workspaceRow").classList.toggle("hidden", !$("qwenRegion").value);
  $("qwenState").textContent = state.qwen ? "已安装 · 免密钥" : "未检测到模型";
  $("qwenHelp").textContent = state.qwen ?
    "使用本机 CPU 运行 Qwen2.5 1.5B，无需密钥。建议回看原字幕核实术语和结论。" :
    "未找到可选的本机 Qwen。请按 README 安装本机推理环境，或切换到模型 API。";
  $("qwenHelp").classList.toggle("hidden", !qwen);
  $("localHelp").classList.toggle("hidden", remote || qwen);
  $("remoteFields").classList.toggle("hidden", !remote);
  $("btnTestModel").classList.toggle("hidden", !remote && !qwen);
  $("btnTestModel").textContent = qwen ? "测试本机模型" : "测试连接";
  $("btnDiscardModel").classList.toggle("hidden", !state.modelDirty);
  $("btnSaveModel").textContent = remote || qwen ? "保存并启用 AI" : "保存仅字幕模式";
  $("btnSaveModel").disabled = $("btnTestModel").disabled = Boolean(qwen && !state.qwen);
  $("pinModel").disabled = state.modelDirty;
  $("presetHint").textContent = preset?.hint || "自定义服务请使用与协议匹配的地址。";
  $("providerDocs").classList.toggle("hidden", !preset);
  $("providerDocs").href = preset?.docs || "";
  if (preset && $("setLlmBaseUrl").value) {
    $("endpointLabel").textContent = $("setProviderMode").selectedOptions[0].text + " · " + hostLabel($("setLlmBaseUrl").value);
  } else $("endpointLabel").textContent = "接口协议与地址";
  $("keyLabel").textContent = local ? "API Key（本机服务可留空）" : "API Key";
  $("apiKeyStatusHint").textContent = saved?.has_llm_api_key && same ?
    `已保存密钥 ${saved.llm_api_key_masked}，留空沿用。` :
    saved?.has_llm_api_key ? "更换地址或协议后不会沿用旧密钥。保存会替换当前配置。" :
    local ? "无需认证的本机接口请留空。" : "使用该服务商的 API 密钥，保存在本机数据库。";
  $("apiNotice").textContent = "测试只发送一条固定消息，不保存设置。正式生成时会发送标题和字幕片段。" +
    (local ? "本机服务也可能转发请求。" : "测试和生成都可能计费。");
}

function sameSavedService() {
  const saved = state.settings;
  return saved?.llm_protocol === $("setProviderMode").value &&
    saved.llm_base_url.replace(/\/+$/, "") === $("setLlmBaseUrl").value.trim().replace(/\/+$/, "");
}

function markModelDirty() {
  state.modelDirty = true;
  $("modelContinue").classList.add("hidden");
  updateModelForm();
  notice("modelFeedback", "配置尚未保存。", "warning");
}

function choosePreset(id) {
  const p = state.presets.find(item => item.id === id);
  $("providerPreset").value = id;
  $("apiAdvanced").open = !p;
  $("setLlmApiKey").value = "";
  $("clearApiKey").checked = false;
  $("setProviderMode").value = p?.protocol || "openai_compatible";
  const saved = state.settings;
  const restore = currentPreset(saved.llm_protocol, saved.llm_base_url)?.id === id;
  $("setLlmBaseUrl").value = restore ? saved.llm_base_url : p?.url || "";
  readQwenUrl($("setLlmBaseUrl").value);
  $("setLlmModel").value = sameSavedService() ? state.settings.llm_model : p?.models[0] || "";
  $("setStructured").checked = sameSavedService() && state.settings.llm_structured;
  setSuggestions(p?.models || []);
  markModelDirty();
}

function modelPayload() {
  if (state.modelMode !== "api") {
    const payload = {provider_mode:state.modelMode};
    if ($("clearApiKey").checked) payload.llm_api_key = "";
    return payload;
  }
  const payload = {
    provider_mode: $("setProviderMode").value,
    llm_base_url: $("setLlmBaseUrl").value.trim(),
    llm_structured: $("setStructured").checked,
    llm_model: $("setLlmModel").value.trim(),
  };
  const key = $("setLlmApiKey").value.trim();
  if (key || (keyOptional(payload.provider_mode) && !sameSavedService())) payload.llm_api_key = key;
  return payload;
}

async function readyToAnalyze() {
  if (state.legacy) return showToast("请重启工作台以使用新版分析");
  if (state.modelDirty) {
    openModel();
    notice("modelFeedback", "请先保存或放弃更改，再使用当前配置。", "warning");
    return false;
  }
  const {settings: latest} = await api("/api/settings");
  if (!state.settings || state.settings.model_revision !== latest.model_revision) {
    showSavedMode(latest);
    openModel();
    notice("modelFeedback", "另一页面已更改模型，请核对后重新提交。", "warning");
    return false;
  }
  if (isApi(latest.provider_mode) && !keyOptional(latest.provider_mode) && !latest.has_llm_api_key) {
    openModel();
    notice("modelFeedback", "请填写 API Key 并保存，或切换到本机模型。", "warning");
    return false;
  }
  return true;
}

async function loadModelCalls() {
  clearTimeout(state.callsTimer);
  try {
    const {calls} = await api("/api/model-calls");
    const status = {running:"请求中", success:"成功", failed:"失败", interrupted:"中断"};
    $("modelCalls").innerHTML = calls.map((call) => `
      <div class="call-log">
        <div class="source-row">
          <strong>${esc(call.purpose)}</strong>
          <span class="status ${call.status === "failed" ? "error" : ""}">${esc(status[call.status])}</span>
        </div>
        <div>${esc(call.model)} ${esc(call.bvid || "")}</div>
        <small>${esc(localTime(call.started_at))}${call.duration_ms == null ? "" : " · " + call.duration_ms + " ms"}</small>
      </div>`).join("") || '<p class="hint">暂无调用记录。可先测试连接，或启用 AI 后生成课程分析。</p>';
    if (state.tab === "settings" && state.prefTab === "calls" && (state.analyzing || state.batches.some(activeBatch) || calls.some((c) => c.status === "running"))) {
      state.callsTimer = setTimeout(loadModelCalls, 2500);
    }
  } catch (err) {
    $("modelCalls").textContent = "读取调用记录失败。" + err.message;
  }
}

async function changeSettings(payload) {
  const result = await api("/api/settings", {
    method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
  });
  return result.settings;
}

async function modelAction(kind) {
  if (state.legacy) return;
  const payload = modelPayload();
  if (state.modelMode === "api" && $("providerPreset").value === "qwen" && !payload.llm_base_url) {
    notice("modelFeedback", "请填写百炼控制台的业务空间 ID，或切回北京公共地址。", "error");
    $("qwenWorkspace").focus();
    return;
  }
  $("modelForm").disabled = true;
  try {
    if (kind === "save") {
      const saved = await changeSettings(payload);
      showSavedMode(saved);
      showContinue();
      notice("modelFeedback", saved.provider_mode !== "local_extractive"
        ? "已启用 " + (saved.provider_mode === "local_qwen" ? "本机 Qwen" : saved.llm_model) + "。可在开始页或字幕与笔记页发起总结。"
        : "已保存仅生成字幕，生成时不调用 AI。");
    } else if (kind === "test") {
      notice("modelFeedback", "正在测试模型并验证 JSON 响应…");
      const result = await post("/api/settings/test-model", payload);
      notice("modelFeedback", `连接成功 · ${result.model} · ${result.latency_ms} ms · JSON 校验通过。` +
        (state.modelDirty ? "当前为试用配置，请保存后再分析。" : ""));
    } else {
      notice("modelFeedback", "正在查询可用模型…");
      const {models} = await post("/api/settings/models", payload);
      setSuggestions(models, false);
      $("modelChoices").innerHTML = '<option value="">从列表选择模型</option>' +
        models.map((name) => `<option value="${esc(name)}">${esc(name)}</option>`).join("");
      $("modelChoices").classList.remove("hidden");
      notice("modelFeedback", `获取到 ${models.length} 个模型。请选择或手填后测试连接。`);
    }
  } catch (err) {
    notice("modelFeedback", err.message, "error");
  } finally {
    $("modelForm").disabled = false;
    updateModelForm();
    if (kind === "test" && state.prefTab === "calls") loadModelCalls();
  }
}

function showLocalSettings(s) {
  $("setCookiePath").value = s.bilibili_cookie_path || "";
  $("setCookieText").value = "";
  $("clearCookie").checked = false;
  $("setWhisperSize").value = s.whisper_model_size;
  $("setWhisperDevice").value = s.whisper_device;
  $("setHfEndpoint").value = s.hf_endpoint || "";
  $("setWhisperModelPath").value = s.whisper_model_path || "";
  $("setDelaySec").value = s.request_delay_sec;
  $("cookieStatusHint").textContent = s.has_bilibili_cookie ? "本机已配置 B 站会话凭据" : "当前为匿名模式";
}

function renderProfiles(profiles) {
  state.profiles = profiles;
  $("profiles").innerHTML = profiles.map(p => {
    const preset = currentPreset(p.provider_mode,p.llm_base_url);
    const same = p.provider_mode === state.settings.provider_mode && sameModel(p, state.settings);
    return `<div class="profile">
      <div><strong>${esc(p.llm_model)}</strong><div class="meta">${esc(preset?.label || hostLabel(p.llm_base_url))}</div></div>
      <div class="actions">
        <button data-activate="${p.id}">${same ? "重新载入" : "使用"}</button>
        <button data-unpin="${p.id}" class="icon-btn danger" aria-label="移除收藏 ${esc(p.llm_model)}" title="移除收藏">${icon("trash")}</button>
      </div></div>`;
  }).join("") || '<p class="hint">还没有收藏。先保存并启用一个 API 模型，再收藏当前配置。</p>';
}
function sameModel(a, b) {
  return a.llm_base_url === b.llm_base_url && a.llm_model === b.llm_model &&
    Boolean(a.llm_structured) === b.llm_structured;
}

function showPrefs(name) {
  state.prefTab = name;
  for (const btn of $("settingsNav").querySelectorAll("button")) {
    const selected = btn.dataset.section === name;
    btn.setAttribute("aria-pressed", selected);
    $("prefs-" + btn.dataset.section).classList.toggle("hidden", !selected);
  }
  if (name === "calls") loadModelCalls();
  else clearTimeout(state.callsTimer);
}
function openModel() {
  state.prefTab = "ai";
  showTab("settings");
}

function showContinue() {
  if (!state.returnTab) return;
  $("modelContinue").textContent = "返回「" + pageLabels[state.returnTab][0] + "」继续";
  $("modelContinue").classList.remove("hidden");
}

async function loadSettings() {
  const [{settings}, providers, {profiles}] = await Promise.all([
    api("/api/settings"), api("/static/providers.json", {cache:"no-cache"}), api("/api/settings/profiles"),
  ]);
  state.presets = providers;
  $("domesticProviders").innerHTML = providers.filter(p => p.group === "国产服务").map(p =>
    `<button data-preset="${p.id}" title="${esc(p.label)}">${esc(p.label.split(" · ")[0])}</button>`).join("");
  const selector = $("providerPreset");
  for (const label of new Set(providers.map(p => p.group))) {
    const group = document.createElement("optgroup");
    group.label = label;
    for (const p of providers.filter(p => p.group === label)) group.append(new Option(p.label, p.id));
    selector.append(group);
  }
  selector.append(new Option("自定义接口…", "custom"));
  showSavedMode(settings);
  showLocalSettings(settings);
  renderProfiles(profiles);
}

function bindSettings() {
  for (const button of document.querySelectorAll("[data-open-model]")) button.addEventListener("click", openModel);
  for (const button of document.querySelectorAll("#settingsNav button")) button.onclick = () => showPrefs(button.dataset.section);
  action("btnReturn", () => showTab(state.returnTab || "home"));
  action("modelContinue", () => showTab(state.returnTab || "home"));
  action("btnRefreshCalls", loadModelCalls);
  $("modelModes").onclick = event => {
    const button = event.target.closest("[data-mode]");
    if (!button || button.dataset.mode === state.modelMode) return;
    state.modelMode = button.dataset.mode;
    $("clearApiKey").checked = false;
    markModelDirty();
  };
  $("domesticProviders").onclick = event => {
    const p = event.target.closest("[data-preset]");
    if (p && p.dataset.preset !== $("providerPreset").value) choosePreset(p.dataset.preset);
  };
  $("providerPreset").onchange = () => choosePreset($("providerPreset").value);
  $("modelShortcuts").onclick = event => {
    const button = event.target.closest("button");
    if (!button) return;
    $("setLlmModel").value = button.textContent;
    markModelDirty();
  };
  $("modelForm").addEventListener("input", event => {
    const field = event.target.id;
    if (field === "providerPreset") return;
    if (field === "qwenRegion" || field === "qwenWorkspace") setQwenUrl();
    if (field === "modelChoices") {
      if (!event.target.value) return;
      $("setLlmModel").value = event.target.value;
    }
    if (field === "clearApiKey" && event.target.checked) {
      state.modelMode = "local_extractive";
      $("setLlmApiKey").value = "";
    }
    if (field === "setLlmBaseUrl" || field === "setProviderMode") {
      const match = currentPreset($("setProviderMode").value, $("setLlmBaseUrl").value.trim());
      readQwenUrl($("setLlmBaseUrl").value.trim());
      $("providerPreset").value = match?.id || "custom";
      $("setLlmApiKey").value = "";
      setSuggestions(match?.models || []);
    }
    if (field === "setLlmApiKey") $("modelChoices").classList.add("hidden");
    markModelDirty();
  });
  action("btnDiscardModel", () => {
    showSavedMode(state.settings);
    notice("modelFeedback", "已恢复当前生效的设置。");
  });
  action("btnListModels", () => modelAction("list"));
  action("btnTestModel", () => modelAction("test"));
  action("btnSaveModel", async () => { await modelAction("save"); renderProfiles(state.profiles); });
  action("pinModel", async () => {
    if (state.modelDirty || !isApi(state.settings.provider_mode)) return;
    const {profiles} = await post("/api/settings/profiles", {model_revision: state.settings.model_revision});
    renderProfiles(profiles);
    showToast("已收藏当前模型配置。");
  });
  $("profiles").onclick = async e => {
    const btn = e.target.closest("button");
    if (!btn) return;
    btn.disabled = true;
    try {
      const route = "/api/settings/profiles/";
      if (btn.dataset.activate) {
        if (state.modelDirty && !confirm("切换到常用配置会放弃未保存的模型更改。继续吗？")) return;
        const {settings} = await post(route + btn.dataset.activate + "/activate");
        showSavedMode(settings);
        renderProfiles(state.profiles);
        showContinue();
        notice("modelFeedback", "已启用 " + modelTitle(settings));
        showToast("已切换到 " + modelTitle(settings));
      } else if (btn.dataset.unpin && confirm("移除本条收藏及收藏中的密钥副本？当前生效的设置会保留。")) {
        renderProfiles((await api(route + btn.dataset.unpin,{method:"DELETE"})).profiles);
      }
    } catch (err) { showToast(err.message); }
    finally { btn.disabled = false; }
  };
  action("btnSaveSettings", async () => {
    const payload = {
      bilibili_cookie_path: $("setCookiePath").value.trim(),
      whisper_model_size: $("setWhisperSize").value,
      whisper_device: $("setWhisperDevice").value,
      hf_endpoint: $("setHfEndpoint").value,
      whisper_model_path: $("setWhisperModelPath").value,
      request_delay_sec: Number($("setDelaySec").value || 1.5),
    };
    if ($("clearCookie").checked) {
      payload.bilibili_cookie_text = "";
      payload.bilibili_cookie_path = "";
    } else if ($("setCookieText").value.trim()) {
      payload.bilibili_cookie_text = $("setCookieText").value.trim();
      payload.bilibili_cookie_path = "";
    } else if (payload.bilibili_cookie_path) {
      payload.bilibili_cookie_text = "";
    }
    if (payload.request_delay_sec < 0) return showToast("请求间隔不能为负数");
    showLocalSettings(await changeSettings(payload));
    showToast("会话与转写设置已保存");
  });
}
