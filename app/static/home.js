"use strict";

const DEMO_BVID = "BV1DemoQueue";
const homeForm = {offline: false, notes: false, previewSeq: 0, drafts: ["", ""]};

function emptyState(title, hint, action = "", tab = "home") {
  return `<div class="empty"><span class="empty-icon">${icon("play")}</span><strong>${esc(title)}</strong>
    <p class="hint">${esc(hint)}</p>${action ? `<button data-goto="${tab}">${esc(action)}</button>` : ""}</div>`;
}

function batchTitle(b) {
  const first = b.items[0];
  if (first && b.items.length === 1 && b.name === `${first.bvid} · P${first.page}` &&
      first.episode_title && first.episode_title !== "P" + first.page) return first.episode_title;
  return b.name;
}

function statusBadge(status) {
  const kind = ["done","completed","approved"].includes(status) ? "success" :
    ["partial","failed","needs_login","paused_rate_limit","no_subtitle"].includes(status) ? "warn" :
    ["queued","running","analyzing","fetching","transcribing","downloading_audio"].includes(status) ? "live" : "";
  return `<span class="status ${kind}">${esc(labelStatus(status))}</span>`;
}

function renderRecent() {
  const active = state.batches.filter(activeBatch);
  $("queueCount").classList.toggle("hidden", !active.length);
  $("queueCount").textContent = active.length;
  const recent = [...active, ...state.batches.filter(b => !activeBatch(b))].slice(0, 5);
  $("recentTasks").innerHTML = recent.map(b => {
    const done = b.items.filter(it => it.status === "done").length;
    const watch = b.status !== "completed" || !b.items.length;
    const stage = b.items.find(it => !["ready","queued","done","cancelled"].includes(it.status));
    const detail = activeBatch(b) && stage ? stage.stage_detail : localTime(b.created_at);
    return `<div class="recent-row">
      <span class="type-icon ${b.selected_skills.length ? "ai" : ""}">${icon(b.selected_skills.length ? "spark" : "text")}</span>
      <div class="row-body"><strong>${esc(batchTitle(b))}</strong>
        <div class="meta">#${b.id}　${done}/${b.items.length} 集 · ${esc(detail)}</div></div>
      ${statusBadge(b.status)}
      <button class="link-btn" data-cmd="${watch ? "focus" : "results"}" data-id="${b.id}">${watch ? "查看任务" : "查看结果"}${icon("right")}</button>
    </div>`;
  }).join("") || emptyState("还没有任务", "粘贴一条链接或导入字幕，完成后就能在这里打开结果。");
}

function openAccessSettings() {
  state.prefTab = "local";
  showTab("settings");
}

function renderSiteAccess(enabled) {
  state.siteEnabled = enabled;
  $("siteChecks").classList.toggle("hidden", enabled);
  $("platformPermission").checked = $("contentPermission").checked = false;
  $("toggleSite").disabled = !enabled;
  $("toggleSite").textContent = enabled ? "关闭站点采集" : "本次启动期间启用采集";
  $("siteFeedback").textContent = enabled
    ? "采集已开启。关闭后停止发起新的站点操作，已发出的请求可能完成。重启服务后自动关闭。"
    : "采集已关闭。只有同时具备两项许可才能启用。";
  $("siteStatus").textContent = enabled
    ? "本次已启用采集，仅处理授权范围内的视频。"
    : "采集已关闭。可先保存链接、选集并离线导入。";
  renderOutputMode();
}

function setSource(offline, focus = true) {
  homeForm.drafts[Number(homeForm.offline)] = $("inboxInput").value;
  homeForm.offline = offline;
  $("inboxInput").value = homeForm.drafts[Number(offline)];
  $("sourceOnline").setAttribute("aria-pressed", !offline);
  $("sourceOffline").setAttribute("aria-pressed", offline);
  $("fillExample").classList.toggle("hidden", !offline);
  $("accessNotice").classList.toggle("hidden", offline);
  $("quickOffline").classList.toggle("hidden", !offline);
  $("quickExtras").classList.toggle("hidden", offline);
  $("quickTranscribeRow").classList.toggle("hidden", offline);
  $("quickSubtitleHint").classList.toggle("hidden", offline);
  if (!offline) $("entryHelp").textContent = "默认 P1，带 ?p=3 时处理 P3。支持 b23.tv 短链。";
  $("inboxInput").rows = offline ? 1 : 4;
  $("inboxInput").placeholder = offline ? "填写字幕对应的 BV 号或完整视频链接" : "粘贴 B 站链接、BV 号或分享文本，每行一条";
  renderOutputMode();
  previewInput();
  if (focus) $("inboxInput").focus();
}

function renderOutputMode() {
  const {notes, offline} = homeForm;
  const selected = state.settings;
  const disabled = !selected || selected.provider_mode === "local_extractive";
  $("onlyText").setAttribute("aria-pressed", !notes);
  $("alsoNotes").setAttribute("aria-pressed", notes);
  $("quickInfo").classList.toggle("hidden", !notes);
  $("quickPrivacy").textContent = disabled ? "生成笔记需要先启用模型。" : modelPrivacy(selected);
  $("quickLocal").classList.toggle("hidden", !disabled || !state.qwen);
  $("quickLabel").textContent = !offline && !state.siteEnabled ? "查看采集权限" : notes && disabled ? "选择模型" : offline ? (notes ? "导入并总结" : "导入字幕") : "开始处理";
}

let previewTimer;
const requestedRange = () => homeForm.offline ? "" : $("quickRange").value.trim();
function previewInput() {
  const seq = ++homeForm.previewSeq;
  const raw_text = $("inboxInput").value.trimEnd();
  const {offline} = homeForm;
  const page_range = requestedRange();
  if (offline) $("entryHelp").textContent = raw_text.includes(DEMO_BVID)
    ? "原创示例使用虚拟 BV 号，仅供本地体验，没有对应原片。"
    : "用于定位原片，不访问 B 站。分集可写成 BV 号后加 ?p=2。";
  if (!raw_text || offline) $("quickRangeRow").classList.add("hidden");
  if (!raw_text && !offline) $("quickRange").value = "";
  clearTimeout(previewTimer);
  $("clearInput").classList.toggle("hidden", !raw_text);
  $("inboxErrors").textContent = "";
  $("quickCount").textContent = offline ? "每次导入 1 集" : "每批最多 30 集";
  $("linkPreview").replaceChildren();
  if (!raw_text) return;
  previewTimer = setTimeout(async () => {
    try {
      const {items, errors, duplicates, can_set_pages} = await post("/api/courses/preview", {raw_text, offline, page_range});
      if (seq !== homeForm.previewSeq) return;
      $("quickRangeRow").classList.toggle("hidden", !can_set_pages && !page_range);
      const unavailable = items.find(it => {
        const total = state.courses.find(c => it.bvid && c.bvid === it.bvid)?.total_episodes;
        return total && it.page > total;
      });
      if (unavailable) errors.push(unavailable.bvid + " 的已存目录中没有 P" + unavailable.page + "，请检查分集或刷新目录。");
      const short = items.filter(it => it.short).length;
      $("quickCount").textContent = offline ? "每次导入 1 集" :
        `${items.length} / 30 集${duplicates ? " · 已合并 " + duplicates + " 条重复" : ""}`;
      $("linkPreview").innerHTML = items.slice(0, 6).map(it => {
        const course = state.courses.find(c => it.bvid && c.bvid === it.bvid);
        const cached = course?.episodes.some(ep => ep.page === it.page && ep.transcript_path);
        const source = it.short ? "短链" : it.bvid;
        return `<span class="video-chip">${esc(it.title || source)}${it.page ? " · P"+it.page : ""}${cached ? " · 已有字幕" : ""}</span>`;
      }).join("") + (items.length > 6 ? `<span class="hint">另有 ${items.length-6} 集</span>` : "") +
        (short ? '<span class="hint">短链将在开始后解析并去重</span>' : "");
      $("inboxErrors").textContent = errors.slice(0, 3).join("\n") + (errors.length > 3 ? `\n另有 ${errors.length-3} 处，请分行检查。` : "");
    } catch (err) {
      if (seq === homeForm.previewSeq) $("inboxErrors").textContent = err.message;
    }
  }, 240);
}

async function quickAction(run) {
  if (state.legacy) return showToast("请重启工作台后再使用");
  if (!$("inboxInput").value.trim()) {
    $("inboxErrors").textContent = "请先输入 B 站视频链接或 BV 号。";
    $("inboxInput").focus();
    return;
  }
  clearTimeout(previewTimer);
  homeForm.previewSeq++;
  $("inboxErrors").textContent = "";
  $("quickForm").disabled = true;
  try {
    await run();
  } catch (err) {
    $("inboxErrors").textContent = err.message;
  } finally {
    $("quickForm").disabled = false;
    renderOutputMode();
  }
}

async function quickStart() {
  const {offline, notes} = homeForm;
  if (notes && !await requireAI()) return;
  const data = new FormData();
  data.set("raw_text", $("inboxInput").value);
  data.set("page_range", requestedRange());
  data.set("with_notes", notes);
  data.set("offline", offline);
  data.set("auto_transcribe_if_no_sub", !offline && $("quickTranscribe").checked);
  if (notes) data.set("model_revision", state.settings.model_revision);
  if (offline) {
    const file = $("quickFile").files[0];
    if (file) data.set("file", file);
    data.set("subtitle_text", $("quickSubtitle").value.trim());
  }
  $("quickLabel").textContent = offline ? "正在导入…" : "正在准备…";
  let result;
  try {
    result = await post("/api/quick-start", data);
  } catch (err) {
    if (!err.data?.replace_episode_id) throw err;
    if (!confirm(err.message + " 确认替换吗？")) return;
    data.set("replace_episode_id", err.data.replace_episode_id);
    result = await post("/api/quick-start", data);
  }
  $("inboxInput").value = "";
  if (offline) $("quickFile").value = $("quickSubtitle").value = "";
  previewInput();
  await refreshLists();
  const batch = state.batches.find(b => b.id === result.batch.id) || result.batch;
  if (state.tab !== "home") return showToast(`任务 #${batch.id} 已创建`);
  if (offline || batch.status === "completed") openResults(batch.id);
  else focusBatch(batch.id);
}

function bindHome() {
  $("accessSettings").onclick = openAccessSettings;
  $("platformPermission").onchange = $("contentPermission").onchange = () => {
    $("toggleSite").disabled = !($("platformPermission").checked && $("contentPermission").checked);
  };
  action("toggleSite", async () => {
    const enabling = !state.siteEnabled;
    const {site_enabled} = await api("/api/site-access", {
      method: "PUT", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        platform_permission: enabling && $("platformPermission").checked,
        content_permission: enabling && $("contentPermission").checked
      })
    });
    renderSiteAccess(site_enabled);
    showToast(site_enabled ? "本次已启用站点采集" : "采集已关闭");
  });
  $("fillExample").onclick = () => {
    if (($("inboxInput").value.trim() || $("quickSubtitle").value.trim() || $("quickFile").files.length) &&
        !confirm("用示例替换表单中尚未提交的内容？")) return;
    $("inboxInput").value = "【示例 · 队列与栈】" + DEMO_BVID;
    $("quickFile").value = "";
    $("quickSubtitle").value = [
      "[00:00] 想象三张打印任务按 A、B、C 的顺序进入队列。",
      "[00:08] 打印机先取出 A。新任务从队尾加入，最早的任务从队头离开。",
      "[00:17] 栈的规则正好相反，最后放进去的 C 会最先被取出。",
      "[00:25] 试一试：如果按顺序撤销三次输入，先撤销的是哪一次？"
    ].join("\n");
    homeForm.notes = false;
    renderOutputMode();
    previewInput();
  };
  $("sourceOnline").onclick = () => setSource(false);
  $("sourceOffline").onclick = () => setSource(true);
  $("onlyText").onclick = () => { homeForm.notes = false; renderOutputMode(); };
  $("alsoNotes").onclick = () => { homeForm.notes = true; renderOutputMode(); };
  $("inboxInput").oninput = () => {
    if (!homeForm.offline) $("quickRange").value = "";
    previewInput();
  };
  $("quickRange").oninput = previewInput;
  $("quickRange").onkeydown = e => {
    if (e.ctrlKey && e.key === "Enter" && !e.isComposing) { e.preventDefault(); $("quickStart").click(); }
  };
  $("clearInput").onclick = () => { $("inboxInput").value = ""; previewInput(); $("inboxInput").focus(); };
  $("inboxInput").onkeydown = e => {
    if (e.ctrlKey && e.key === "Enter" && !e.isComposing) { e.preventDefault(); $("quickStart").click(); }
  };
  $("quickStart").onclick = () => {
    if (!homeForm.offline && !state.siteEnabled) return openAccessSettings();
    if (homeForm.notes && state.settings?.provider_mode === "local_extractive") return openModel();
    return quickAction(quickStart);
  };
  $("btnPickAdded").onclick = () => quickAction(() => addLinks(true));
  $("btnAddInbox").onclick = () => quickAction(() => addLinks(false));
  action("quickLocal", async () => {
    if (!await readyToAnalyze()) return;
    showSavedMode(await changeSettings({provider_mode:"local_qwen"}));
    showToast("已启用本机 Qwen，开始处理后会生成笔记。");
  });
  $("courseSearch").oninput = $("courseFilter").onchange = renderCourses;
  $("queueFilter").addEventListener("click", e => {
    const button = e.target.closest("[data-filter]");
    if (!button) return;
    state.queueFilter = button.dataset.filter;
    renderQueue();
  });
  document.addEventListener("click", e => {
    const btn = e.target.closest("[data-goto]");
    if (btn) showTab(btn.dataset.goto);
  });
}
