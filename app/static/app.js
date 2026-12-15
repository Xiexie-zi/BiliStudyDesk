"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  courses: [], batches: [], skills: [], currentCard: null, pollTimer: null,
  pendingCourses: new Map(), pageHints: new Map(), reviewRequest: 0, dirty: false,
  settings: null, modelDirty: false, analyzing: false, tab: "home", queueFilter:"all", queueOpen:new Set(), queueClosed:new Set(),
};
const STATUS_LABEL = {
  ready: "待运行", awaiting_analysis: "文本就绪 · 待分析", queued: "排队中", running: "运行中", fetching: "检查字幕中",
  downloading_audio: "下载音频中", loading_model: "加载 Whisper 模型中",
  transcribing: "本地转写中", analyzing: "分析中", done: "已完成",
  no_subtitle: "无字幕待决定", needs_login: "需登录态", paused_rate_limit: "风控已暂停",
  cancelling: "正在取消", cancelled: "已取消", partial: "部分完成", completed: "全部完成",
  failed: "失败", approved: "已认可", hold: "暂存", rejected: "不收录", pending: "待审",
};

function labelStatus(st) {
  return STATUS_LABEL[st] || st || "未知";
}

function esc(value) {
  return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function sourceLink(url, text) {
  if (url?.includes("/video/" + DEMO_BVID)) return esc(text);
  return /^https?:\/\//i.test(url || "")
    ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(text)}</a>`
    : esc(text);
}

let toastTimeout;
function showToast(msg) {
  $("toast").textContent = msg;
  $("toast").classList.remove("hidden");
  clearTimeout(toastTimeout);
  toastTimeout = setTimeout(() => $("toast").classList.add("hidden"), 4800);
}

async function api(url, options = {}) {
  let resp;
  try {
    resp = await fetch(url, options);
  } catch {
    throw new Error("无法连接本机工作台。请检查服务是否运行，或重新双击启动工作台。");
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map((item) => item.msg).join("，") : data.detail;
    const error = new Error(detail || `请求失败 (${resp.status})`);
    error.data = data;
    throw error;
  }
  return data;
}

function post(url, body) {
  if (body == null || body instanceof FormData) return api(url, { method: "POST", body });
  return api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}

// 同一动作未完成时禁止重复触发，错误显示在页面上。
function action(id, run) {
  $(id).addEventListener("click", async (event) => {
    const button = event.currentTarget;
    if (button.hasAttribute("aria-busy")) return;
    button.setAttribute("aria-busy", "true");
    try {
      await run();
    } catch (err) {
      showToast(err.message);
    } finally {
      // 各页面单独管理运行中、无内容等禁用条件。
      button.removeAttribute("aria-busy");
    }
  });
}

const pageLabels = {
  home: ["开始处理", "按分集整理字幕、生成学习笔记，点击时间戳回看原片。"],
  inbox: ["视频库", "查找已经保存的视频，选择分集或打开已有字幕。"],
  batches: ["选集与导入", "按需选择不同视频的分集，每批最多 30 集。"],
  queue: ["任务队列", "任务在本机依次执行，关闭浏览器后仍会继续。"],
  results: ["字幕与笔记", "点击时间戳回看原片，点击笔记要点定位到字幕。"],
  settings: ["模型与设置", "选择笔记模型，管理 B 站会话与本机转写。"],
  review: ["审阅推荐卡", "检查课程证据、编辑推荐理由并保存审核版本。"],
  export: ["导出与检索", "导出已认可的课程卡，在隔离资料库测试检索。"],
};
function showTab(name, updateHash = true) {
  if (!Object.hasOwn(pageLabels, name)) name = "home";
  const previous = state.tab;
  if (name === "settings" && previous !== "settings") {
    state.returnTab = previous;
    $("btnReturn").textContent = "返回" + pageLabels[previous][0];
    $("btnReturn").classList.remove("hidden");
    $("modelContinue").classList.add("hidden");
  }
  state.tab = name;
  if (updateHash && location.hash !== "#" + name) history.pushState(null, "", "#" + name);
  const [title, subtitle] = pageLabels[name];
  $("pageTitle").textContent = title;
  $("pageIntro").textContent = subtitle;
  document.title = title + " · BiliStudyDesk";
  if (name === "review" || name === "export") $("moreTools").open = true;
  document.querySelectorAll("#navTabs .tab").forEach(b => {
    const selected = b.dataset.tab === name;
    b.classList.toggle("active", selected);
    if (selected) b.setAttribute("aria-current","page");
    else b.removeAttribute("aria-current");
  });
  document.querySelectorAll(".panel").forEach(p => p.classList.toggle("active", p.id === "tab-" + name));
  if (name === "results") {
    if (!updateHash && history.state?.results) state.resultTarget = history.state.results;
    refreshResults();
  }
  if (name === "settings") showPrefs(state.prefTab || "ai");
  if (name === "review" && !state.dirty && !state.analyzing) loadCurrentCard();
  if (previous !== name) window.scrollTo(0,0);
}
document.querySelectorAll("#navTabs .tab").forEach(btn => btn.addEventListener("click", () => showTab(btn.dataset.tab)));
window.addEventListener("hashchange", () => showTab(location.hash.slice(1), false));
window.addEventListener("beforeunload", e => {
  if (state.dirty || state.modelDirty) { e.preventDefault(); e.returnValue = true; }
});

async function loadHealth() {
  try {
    const h = await api("/api/health");
    state.legacy = !h.multi_protocol;
    state.qwen = h.local_qwen_available;
    renderSiteAccess(h.site_enabled === true);
    $("restartNotice").classList.toggle("hidden", !state.legacy);
    $("healthBadge").textContent = h.ffmpeg ? "本机服务正常" : "未找到 FFmpeg";
    $("healthBadge").parentElement.classList.toggle("unhealthy", !h.ffmpeg);
  } catch (err) {
    $("healthBadge").textContent = "服务连接失败";
    $("healthBadge").parentElement.classList.add("unhealthy");
    throw err;
  }
}

function updateOptions(select, html, preferred = select.value) {
  if (select.innerHTML !== html) select.innerHTML = html;
  if (Array.from(select.options).some((o) => o.value === String(preferred))) select.value = preferred;
}

const displayName = (course) => {
  if (course.title && course.title !== course.bvid) return course.title;
  const ep = course.episodes.find(e => e.title && e.title !== "P" + e.page);
  return ep?.title || course.bvid || course.source_url;
};
const episodeLabel = (page, title) => "P" + page + (title && title !== "P" + page ? " · " + esc(title) : "");
const batchCourse = () => state.courses.find((c) => c.id === Number($("batchCourseSelect").value));
const checkedPages = () => Array.from(document.querySelectorAll(".ep-check:checked"), (el) => Number(el.value));

let courseRequest = 0;
async function loadCourses(preferred) {
  const seq = ++courseRequest;
  const data = await api("/api/courses");
  if (seq !== courseRequest) return;
  const previousCourse = batchCourse()?.id;
  const pages = checkedPages();
  state.courses = data.courses;
  for (const cid of state.pendingCourses.keys()) {
    if (!state.courses.some((c) => c.id === cid)) state.pendingCourses.delete(cid);
  }
  renderCourses();
  const opts = state.courses.map((c) =>
    `<option value="${c.id}">${esc(displayName(c))}${c.title === c.bvid ? "" : " · " + esc(c.bvid || "待解析")}</option>`
  ).join("");
  updateOptions($("batchCourseSelect"), opts, preferred);
  updateOptions($("reviewCourseSelect"), opts);
  if (state.currentCard && state.currentCard.course_id !== Number($("reviewCourseSelect").value)) resetReview();
  renderEpisodePicker(previousCourse === batchCourse()?.id ? pages : undefined);
  renderExportList();
}

function renderCourses() {
  const query = $("courseSearch").value.trim().toLowerCase();
  const filter = $("courseFilter").value;
  const courses = state.courses.filter(c => {
    if (filter === "ready" && !c.analyzed_count || filter === "empty" && c.analyzed_count) return false;
    return [c.title, c.bvid, c.author, ...c.episodes.map(ep => ep.title)].join(" ").toLowerCase().includes(query);
  });
  $("courseCount").textContent = `显示 ${courses.length} / ${state.courses.length} 个视频`;
  $("coursesList").innerHTML = courses.map(c => {
    const batch = state.batches.find(b => b.items.some(it => it.course_id === c.id && it.transcript_path));
    const episode = batch?.items.find(it => it.course_id === c.id && it.transcript_path);
    return `<div class="library-row">
      <span class="type-icon">${icon("play")}</span>
      <div class="row-body"><strong>${esc(displayName(c))}</strong>
        <div class="meta">${sourceLink(c.source_url, c.bvid || "短链待解析")} ${esc(c.author)}
        · 已有字幕 ${c.analyzed_count}/${c.total_episodes || "?"} 集</div>
      </div>
      <div class="actions">
        ${episode ? `<button class="link-btn" data-cmd="results" data-id="${batch.id}" data-item="${episode.episode_id}">查看结果</button>` : ""}
        <button data-cmd="course" data-id="${c.id}">选集</button>
        <button class="icon-btn danger" aria-label="删除视频 ${esc(displayName(c))}" title="删除视频" data-cmd="delete-course" data-id="${c.id}">${icon("trash")}</button>
      </div>
    </div>`;
  }).join("") || (state.courses.length ? emptyState("没有匹配的视频","请调整关键词或筛选条件。") :
    emptyState("视频库还是空的","可以先收藏链接，稍后再选择分集。","添加视频"));
}

function openCourse(cid, tab) {
  if (tab === "review") {
    if (state.analyzing && cid !== Number($("reviewCourseSelect").value)) return showToast("请等待当前课程分析结束");
    if (state.currentCard?.course_id !== cid) {
      if (!canLeaveReview()) return;
      resetReview();
      $("reviewCourseSelect").value = cid;
    }
  } else {
    $("batchCourseSelect").value = cid;
    renderEpisodePicker();
  }
  showTab(tab);
}

async function deleteCourse(cid) {
  const clear = $("chkDeleteCourseFiles").checked;
  if (!confirm(`确认删除这门课程和全部笔记、审核历史${clear ? "，同时删除本地缓存" : ""}？`)) return;
  try {
    await api(`/api/courses/${cid}?delete_files=${clear}`, { method: "DELETE" });
    await refreshLists();
    showToast("课程已删除");
  } catch (err) { showToast(err.message); }
}

function renderEpisodePicker(pages) {
  const course = batchCourse();
  $("pickerRangeRow").classList.toggle("hidden", !course?.bvid);
  if (state.rangeCourse !== course?.id || pages?.length === 0) {
    $("pickerRange").value = $("pickerRangeError").textContent = "";
    state.rangeCourse = course?.id;
  }
  if (!course) {
    $("episodePickerList").innerHTML = '<div class="hint">请先收集课程。</div>';
    $("importEpisodeSelect").innerHTML = "";
    syncImportDraft();
    updatePickerStats();
    return;
  }
  const preP = Number(course.source_url.match(/[?&]p=(\d+)/i)?.[1] || 1);
  const hints = state.pageHints.get(course.id) ?? [preP];
  const selection = pages ?? state.pendingCourses.get(course.id) ?? hints;
  const episodes = course.episodes.filter(ep => !course.total_episodes || ep.page <= course.total_episodes);
  if (!course.total_episodes) {
    for (const page of new Set([...hints, ...selection])) {
      if (!episodes.some((ep) => ep.page === page)) episodes.push({page, title: "待展开目录"});
    }
    episodes.sort((a, b) => a.page - b.page);
  }
  $("episodePickerList").innerHTML = episodes.map((ep) => `
    <label class="ep-row">
      <input type="checkbox" class="ep-check" value="${ep.page}" data-cached="${Boolean(ep.transcript_path)}" ${selection.includes(ep.page) ? "checked" : ""} />
      <span>${episodeLabel(ep.page, ep.title)} · ${ep.duration_sec ? Math.ceil(ep.duration_sec / 60) + " 分钟" : "时长未知"} ${ep.transcript_path ? "· 已有文本" : ""}</span>
    </label>`).join("");
  const opts = episodes.filter(ep => ep.id).map((ep) =>
    `<option value="${ep.id}">${episodeLabel(ep.page, ep.title)}${ep.audio_path ? "（有音频）" : ""}</option>`
  ).join("");
  const importSelect = $("importEpisodeSelect");
  const target = episodes.find(ep => selection.includes(ep.page));
  const placeholder = target && !target.id ? '<option value="">请先展开目录或创建批次</option>' : "";
  const current = episodes.find(ep => ep.id === Number(importSelect.value));
  const preferred = current && (!selection.length || selection.includes(current.page)) ? current.id : target?.id;
  updateOptions(importSelect, placeholder + opts || '<option value="">请先展开目录或创建批次</option>', preferred ?? "");
  syncImportDraft();
  updatePickerStats();
}

function allSelections() {
  const course = batchCourse();
  const selections = new Map(state.pendingCourses);
  if (course) {
    const pages = checkedPages();
    if (pages.length) selections.set(course.id, pages);
    else selections.delete(course.id);
  }
  return Array.from(selections, ([course_id, pages]) => ({course_id, pages})).filter((s) => s.pages.length);
}

function updatePickerStats() {
  const entries = allSelections();
  let seconds = 0, count = 0, unknown = 0;
  for (const {course_id, pages} of entries) {
    const course = state.courses.find((c) => c.id === course_id);
    count += pages.length;
    for (const page of pages) {
      const dur = course.episodes.find((ep) => ep.page === page)?.duration_sec;
      if (dur) seconds += dur;
      else unknown++;
    }
  }
  $("episodePickerStats").textContent = `本批 ${entries.length} 门课 · ${count}/30 集 · 已知时长 ${(seconds/60).toFixed(1)} 分钟${unknown ? "，另有 " + unknown + " 集时长未知" : ""}`;
  $("episodePickerStats").classList.toggle("error", count > 30);
  $("batchSelections").innerHTML = entries.filter((e) => e.course_id !== batchCourse()?.id).map(({course_id, pages}) => `
    <div class="item-head meta">${esc(displayName(state.courses.find((c) => c.id === course_id)))} · ${pages.length} 集
      <button data-cmd="unselect" data-id="${course_id}">移出本批</button>
    </div>`).join("");
}

$("batchCourseSelect").addEventListener("change", () => renderEpisodePicker());
async function applyPageRange() {
  const course = batchCourse();
  const page_range = $("pickerRange").value.trim();
  if (!course?.bvid || !page_range) return true;
  try {
    const data = await post("/api/courses/preview", {raw_text:course.bvid, page_range});
    if (course.id !== batchCourse()?.id || page_range !== $("pickerRange").value.trim()) return false;
    if (data.errors.length) throw new Error(data.errors[0]);
    const pages = data.items.map(item => item.page);
    if (course.total_episodes && pages.some(p => p > course.total_episodes)) {
      throw new Error("目录中共有 " + course.total_episodes + " 集，请核对范围。");
    }
    const others = allSelections().filter(s => s.course_id !== course.id).reduce((n,s) => n + s.pages.length, 0);
    if (pages.length + others > 30) throw new Error("其他视频已选 " + others + " 集，本批最多 30 集。");
    state.pageHints.set(course.id, pages);
    if (state.pendingCourses.has(course.id)) state.pendingCourses.set(course.id, pages);
    $("pickerRange").value = $("pickerRangeError").textContent = "";
    renderEpisodePicker(pages);
    return true;
  } catch (err) {
    $("pickerRangeError").textContent = err.message;
    $("pickerRange").focus();
    return false;
  }
}
action("applyRange", applyPageRange);
$("pickerRange").oninput = () => { $("pickerRangeError").textContent = ""; };
$("pickerRange").onkeydown = e => {
  if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); $("applyRange").click(); }
};
$("episodePickerList").addEventListener("change", () => {
  $("pickerRange").value = $("pickerRangeError").textContent = "";
  const course = batchCourse();
  const pages = checkedPages();
  if (state.pendingCourses.has(course.id)) state.pendingCourses.set(course.id, pages);
  const ep = course.episodes.find((e) => e.page === pages[0]);
  if (pages.length === 1) {
    $("importEpisodeSelect").value = ep?.id || "";
    syncImportDraft();
  }
  updatePickerStats();
});
action("clearPages", () => {
  state.pendingCourses.delete(batchCourse()?.id);
  renderEpisodePicker([]);
});
action("selectNext", () => {
  const remaining = 30 - allSelections().filter((e) => e.course_id !== batchCourse()?.id).reduce((n, e) => n + e.pages.length, 0);
  renderEpisodePicker(Array.from(document.querySelectorAll('.ep-check[data-cached="false"]'), (el) => Number(el.value)).slice(0, Math.max(0, remaining)));
  $("episodePickerList").dispatchEvent(new Event("change"));
});
action("includeCourse", async () => {
  if (!await applyPageRange()) return;
  const course = batchCourse();
  if (!course || !checkedPages().length) return showToast("请勾选分集");
  state.pendingCourses.set(course.id, checkedPages());
  const next = state.courses.find((c) => !state.pendingCourses.has(c.id));
  if (next) {
    $("batchCourseSelect").value = next.id;
    renderEpisodePicker([]);
  }
  showToast("已保留所选分集，可继续选课");
});

async function addLinks(pick) {
  const res = await post("/api/courses/inbox", {raw_text: $("inboxInput").value, page_range:requestedRange()});
  const added = res.added_or_matched;
  const errors = res.errors || [];
  $("inboxInput").value = errors.map(e => e.input).join("\n");
  previewInput();
  const ids = [...new Set(added.map(row => row.course.id))];
  for (const id of ids) state.pageHints.delete(id);
  for (const {course, preselected_p, preselected_pages} of added) {
    const pages = state.pageHints.get(course.id) || [];
    for (const page of preselected_pages || [preselected_p || 1]) {
      if (!pages.includes(page)) pages.push(page);
    }
    state.pageHints.set(course.id, pages);
  }
  await loadCourses(ids[0]);
  if (errors.length) showToast(`已收录有效视频，${errors.length} 行未识别，保留在开始页。`);
  else showToast(`已存入视频库，共 ${ids.length} 个视频。`);
  if (!pick) return;
  $("withNotes").checked = homeForm.notes;
  $("chkAutoTranscribeNoSub").checked = $("quickTranscribe").checked;
  $("pickerRange").value = $("pickerRangeError").textContent = "";
  state.pendingCourses.clear();
  for (const id of ids) state.pendingCourses.set(id, state.pageHints.get(id));
  openCourse(ids[0], "batches");
  if (added.some(row => !row.course.bvid)) showToast("短链需先展开目录。");
}
action("btnRefreshCourses", loadCourses);
action("btnResolveCourse", async () => {
  const course = batchCourse();
  if (!course) return showToast("请先选择课程");
  if (course.bvid === DEMO_BVID) return showToast("示例没有对应原片");
  if (!state.siteEnabled) return openAccessSettings();
  const res = await post(`/api/courses/${course.id}/resolve`);
  if (!course.bvid && state.pendingCourses.has(course.id)) {
    state.pendingCourses.delete(course.id);
    const page = Number(res.course.source_url.match(/[?&]p=(\d+)/i)?.[1] || 1);
    const pages = new Set(state.pendingCourses.get(res.course.id) || []);
    pages.add(page);
    state.pendingCourses.set(res.course.id, [...pages]);
  }
  await loadCourses(res.course.id);
  if (!course.bvid) renderEpisodePicker();
  showToast(`已展开课程目录，共 ${res.course.total_episodes} 集`);
});

const activeBatch = (b) => ["queued", "running", "cancelling"].includes(b?.status);

async function refreshLists() {
  await Promise.all([loadCourses(), loadBatches()]);
}

function scheduleBatchPolling() {
  clearTimeout(state.pollTimer);
  if (!state.batches.some(activeBatch)) return;
  state.pollTimer = setTimeout(async () => {
    try {
      await loadBatches();
    } catch (err) {
      showToast("刷新批次失败，稍后重试。" + err.message);
      scheduleBatchPolling();
    }
  }, 2000);
}

let batchRequest = 0;
async function loadBatches() {
  const seq = ++batchRequest;
  const data = await api("/api/batches");
  if (seq !== batchRequest) return;
  const finished = state.batches.some((prev) => activeBatch(prev) &&
    !data.batches.some((b) => b.id === prev.id && activeBatch(b)));
  state.batches = data.batches;
  if (state.tab === "results") syncResults(finished);
  updateOptions($("exportBatchSelect"), '<option value="">全部批次</option>' +
    state.batches.map((b) => `<option value="${b.id}">#${b.id} ${esc(b.name)} (${esc(labelStatus(b.status))})</option>`).join(""));
  renderExportList();
  renderRecent();
  renderQueue();
  renderCourses();
  scheduleBatchPolling();
  if (finished) {
    await loadCourses();
    if (state.tab === "review" && !state.dirty && !state.analyzing) await loadCurrentCard();
  }
}

function focusBatch(id) {
  state.queueFilter = "all";
  state.queueOpen.add(id);
  state.queueClosed.delete(id);
  renderQueue();
  showTab("queue");
  const row = $("batch-" + id);
  if (row && row.getBoundingClientRect().top > window.innerHeight * .6) row.scrollIntoView({block:"start"});
}

function toggleBatch(id) {
  const opened = $("batch-" + id).classList.toggle("expanded");
  $("batch-" + id).querySelector(".expand").setAttribute("aria-expanded", opened);
  (opened ? state.queueOpen : state.queueClosed).add(id);
  (opened ? state.queueClosed : state.queueOpen).delete(id);
}

function renderQueue() {
  const filter = state.queueFilter;
  $("queueFilter").querySelectorAll("button").forEach(btn => btn.setAttribute("aria-pressed", btn.dataset.filter === filter));
  const batches = state.batches.filter(b => filter === "all" || (filter === "active" ? activeBatch(b) :
    filter === "done" ? b.status === "completed" : !activeBatch(b) && b.status !== "completed"));
  $("batchCount").textContent = `显示 ${batches.length} / ${state.batches.length} 个任务`;
  $("batchesList").innerHTML = batches.map(b => {
    const active = activeBatch(b);
    const items = b.items.map((it) => {
      const pct = Math.max(0, Math.min(100, it.progress_pct));
      const detail = it.error_msg || (it.stage_detail === "课程分析完成"
        ? "历史批次未记录请求次数，可在审阅页查看各项草稿来源" : it.stage_detail || "");
      const retry = !active && !["done", "ready", "awaiting_analysis"].includes(it.status);
      const analysisError = it.error_code === "skill_failed";
      return `<div class="batch-item-row">
        <div class="item-head">
          <span>${esc(it.course_title || it.bvid)} · ${episodeLabel(it.page, it.episode_title)} · ${esc(labelStatus(it.status))}</span>
          <div class="actions">
            ${it.transcript_path ? `<button data-cmd="results" data-id="${b.id}" data-item="${it.episode_id}">字幕与笔记</button>` : ""}
            ${analysisError ? `<button data-cmd="model">检查模型</button>` : ""}
            ${retry && (!b.remote_paused || analysisError) ? `<button data-cmd="retry" data-id="${b.id}" data-item="${it.id}">${analysisError ? "重试分析" : "重试"}</button>` : ""}
            ${retry && !analysisError && !b.selected_skills.includes("saved_text_notes") && (!b.remote_paused || it.audio_path) ? `<button data-cmd="transcribe" data-id="${b.id}" data-item="${it.id}">直接转写</button>` : ""}
            <button class="danger" data-cmd="delete-batch" data-id="${b.id}" data-item="${it.id}">移除</button>
          </div>
        </div>
        ${pct > 0 && it.status !== "done" ? `<progress max="100" value="${pct}"></progress>` : ""}
        <div class="meta ${it.error_msg ? "error" : ""}">${pct ? pct + "% · " : ""}${esc(detail)}</div>
      </div>`;
    }).join("");
    const resume = !active && b.status !== "ready" && b.items.some((it) => !["done", "ready", "awaiting_analysis"].includes(it.status));
    const onlyAnalysis = b.items.every((it) => ["done", "awaiting_analysis"].includes(it.status));
    const open = state.queueOpen.has(b.id) || (!state.queueClosed.has(b.id) && (active || b.status === "partial" || b.status === "paused_rate_limit"));
    const count = b.items.filter(it => it.status === "done").length;
    const hasText = b.items.some(it => it.transcript_path);
    const pct = b.items.length ? Math.round(b.items.reduce((sum,it) => sum + it.progress_pct, 0)/b.items.length) : 0;
    return `<div id="batch-${b.id}" class="card batch${open ? " expanded" : ""}">
      <div class="item-head">
        <button class="expand" data-cmd="toggle" data-id="${b.id}" aria-expanded="${open}">
          ${icon("right")}<span>${esc(batchTitle(b))}</span>
        </button>
        <div class="actions">
          ${statusBadge(b.status)}
          ${active ? `<button data-cmd="cancel" data-id="${b.id}">取消任务</button>` : ""}
          ${b.status === "ready" ? `<button class="primary" data-cmd="run" data-id="${b.id}">${onlyAnalysis ? "开始分析" : "开始运行"}</button>` : ""}
          ${resume ? `<button data-cmd="resume" data-id="${b.id}">恢复未完成分集</button>` : ""}
          ${hasText ? `<button class="light" data-cmd="results" data-id="${b.id}">查看与下载</button>` : ""}
          ${!active ? `<button class="icon-btn danger" title="删除任务" aria-label="删除任务 #${b.id}" data-cmd="delete-batch" data-id="${b.id}">${icon("trash")}</button>` : ""}
        </div>
      </div>
      <div class="meta">#${b.id} · ${count}/${b.items.length} 集 · ${b.selected_skills.map(key => esc(skillName(key))).join(" · ") || "仅字幕"} · ${esc(localTime(b.created_at))}</div>
      ${active ? `<progress max="100" value="${pct}" aria-label="任务进度"></progress>` : ""}
      ${b.pause_reason ? `<div class="meta error">${esc(b.pause_reason)}</div>` : ""}
      <div class="batch-items">${items}</div>
    </div>`;
  }).join("") || (state.batches.length ? emptyState("没有符合条件的任务", "请尝试其他筛选条件。") :
    emptyState("任务队列为空","先添加链接，或直接导入本地字幕。","开始处理"));
}

async function batchAction(id, verb, body) {
  try {
    const batch = state.batches.find(b => b.id === id);
    const needsModel = verb !== "cancel" && batch?.selected_skills.length;
    if (needsModel) {
      const notes = batch.selected_skills.some(key => ["episode_notes", "saved_text_notes"].includes(key));
      if (!await (notes ? requireAI() : readyToAnalyze())) return;
      if (isApi(state.settings.provider_mode) && !confirm("按当前模型继续处理任务 #" + id + "。" + modelPrivacy(state.settings) + "继续吗？")) return;
    }
    const suffix = needsModel ? "?model_revision=" + state.settings.model_revision : "";
    await post(`/api/batches/${id}/${verb}` + suffix, body);
    await refreshLists();
  } catch (err) { showToast(err.message); }
}

async function removeBatch(id, item) {
  const clear = $("chkDeleteBatchFiles").checked;
  if (!confirm(`确认${item ? "移除这个分集任务" : "删除该批次"}${clear ? "，并清理未共享的缓存文件" : ""}？`)) return;
  try {
    const suffix = item ? "/items/" + item : "";
    await api(`/api/batches/${id}${suffix}?delete_files=${clear}`, {method: "DELETE"});
    await refreshLists();
  } catch (err) { showToast(err.message); }
}

async function createBatch(run) {
  if (!await applyPageRange()) return;
  const selections = allSelections();
  const selected_skills = $("withNotes").checked ? ["episode_notes"] : [];
  if (!selections.length) return showToast("请先选择分集");
  if (selected_skills.length && !await requireAI()) return;
  const {batch} = await post("/api/batches", {
    name: $("batchNameInput").value, selections, selected_skills,
    auto_transcribe_if_no_sub: $("chkAutoTranscribeNoSub").checked,
  });
  state.pendingCourses.clear();
  $("batchNameInput").value = "";
  try {
    if (run) await post(`/api/batches/${batch.id}/run?model_revision=${state.settings.model_revision}`);
    showToast(run ? "批次已提交后台队列" : "已创建待运行批次，可直接导入本地字幕或音频");
  } finally {
    await refreshLists();
    const first = batch.items.find((it) => it.course_id === batchCourse()?.id);
    if (first) $("importEpisodeSelect").value = first.episode_id;
    syncImportDraft();
    if (run) focusBatch(batch.id);
    else {
      $("importPanel").open = true;
      $("importPanel").scrollIntoView({block:"nearest"});
    }
  }
}

action("btnCreateAndRunBatch", () => createBatch(true));
action("btnCreateBatch", () => createBatch(false));
action("btnRefreshBatches", refreshLists);

// 按分集隔离草稿，切换目标时清掉文件选择，避免把上一集的文件发给下一集。
const drafts = new Map();
let draftId = "";
function syncImportDraft() {
  const id = $("importEpisodeSelect").value;
  if (draftId === id) return;
  const text = $("importSubtitleText");
  if (draftId && text.value) drafts.set(draftId, text.value);
  else drafts.delete(draftId);
  draftId = id;
  text.value = drafts.get(id) || "";
  $("importSubtitleFile").value = $("importAudioFile").value = "";
}
$("importEpisodeSelect").addEventListener("change", syncImportDraft);

async function importFile(kind) {
  const id = $("importEpisodeSelect").value;
  if (!id) return showToast("请先展开目录或创建批次，再选择分集");
  const course = batchCourse();
  const episode = course.episodes.find((ep) => ep.id === Number(id));
  if (kind === "transcribe" && !episode.audio_path) return showToast("本集没有已保存的音频，请先上传或下载");
  if (episode.transcript_path && !confirm(`确认替换 P${episode.page} 的文本？字幕变更后需重新生成 AI 笔记。`)) return;
  const fd = new FormData();
  const pasted = $("importSubtitleText").value;
  const subtitle = $("importSubtitleFile").files[0];
  const audio = $("importAudioFile").files[0];
  if (kind === "import-subtitle" && subtitle && pasted.trim()) return showToast("请只选文件或粘贴文本其中一种");
  if (kind === "import-subtitle") {
    const file = $("importSubtitleFile").files[0];
    if (file) fd.append("file", file);
    else fd.append("subtitle_text", $("importSubtitleText").value.trim());
  } else if (kind === "import-audio") {
    const file = $("importAudioFile").files[0];
    if (!file) return showToast("请选择本地音频文件");
    fd.append("file", file);
  }
  if (kind !== "import-subtitle") showToast("正在转写本地音频，完成前请保持页面打开");
  try {
    const res = await post(`/api/episodes/${id}/${kind}`, fd);
    if (kind === "import-subtitle") {
      if (subtitle === $("importSubtitleFile").files[0]) $("importSubtitleFile").value = "";
      if (draftId === id && pasted === $("importSubtitleText").value) $("importSubtitleText").value = "";
      if (drafts.get(id) === pasted) drafts.delete(id);
    } else if (audio === $("importAudioFile").files[0]) $("importAudioFile").value = "";
    if (state.currentCard?.course_id === course.id && !state.dirty) resetReview();
    showToast(`P${episode.page} 已生成 ${res.segments_count} 条文本，可在字幕与笔记中查看。`);
  } finally {
    await refreshLists();
  }
}
action("btnImportSubtitle", () => importFile("import-subtitle"));
action("btnImportAudio", () => importFile("import-audio"));
action("btnTranscribeLocal", () => importFile("transcribe"));
action("btnImportReview", () => {
  const id = Number($("importEpisodeSelect").value);
  const batch = state.batches.find(b => b.items.some(it => it.episode_id === id));
  if (!batch) return showToast("请先把该分集加入批次");
  openResults(batch.id, id);
});

function skillName(key) {
  if (["episode_notes", "saved_text_notes"].includes(key)) return "逐集 AI 总结与精炼";
  return state.skills.find((s) => s.key === key)?.name || key;
}

async function loadSkills() {
  const {skills} = await api("/api/skills");
  state.skills = skills;
  for (const target of ["batch", "review"]) {
    $(target + "SkillChecks").innerHTML = skills.map((s) => `
      <label><input type="checkbox" class="${target}-skill-check" value="${esc(s.key)}" ${s.enabled_by_default ? "checked" : ""} />
      ${esc(s.name)}</label>`).join("");
  }
  $("skillsEditorList").innerHTML = skills.map((s) => `
    <div class="item-box">
      <div class="item-head">
        <span>${esc(s.name)} · <small id="skillVersion_${s.key}">v${s.version}</small></span>
        <button id="run_${s.key}">仅重算此项</button>
      </div>
      <div class="meta">${esc(s.description)}</div>
      <details>
        <summary>编辑 AI 提示词</summary>
        <textarea id="skillPrompt_${s.key}" rows="5">${esc(s.prompt_template)}</textarea>
        <div class="actions"><button id="save_${s.key}">保存提示词</button></div>
      </details>
    </div>`).join("");
  for (const skill of skills) {
    const key = skill.key;
    action("run_" + key, () => analyze([key]));
    action("save_" + key, async () => {
      const prompt_template = $("skillPrompt_" + key).value;
      if (!prompt_template.trim()) return showToast("提示词不能为空");
      const res = await api("/api/skills/" + key, {
        method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify({prompt_template}),
      });
      $("skillVersion_" + key).textContent = "v" + res.skill.version;
      Object.assign(skill, res.skill);
      showToast("已保存" + skill.name + "提示词");
    });
  }
}

const reviewFields = {
  summary: "humanSummary", concepts: "humanConcepts",
  target_audience: "humanAudience", recommendation_reason: "humanReason",
  prerequisites: "humanPrereqs", answerable_questions: "humanQuestions", limitations: "humanLimitations",
};

function canLeaveReview() {
  return !state.dirty || confirm("尚有未保存的审阅修改，确认放弃？");
}

function resetReview() {
  ++state.reviewRequest;
  state.currentCard = null;
  state.dirty = false;
  $("reviewFields").disabled = true;
  $("cardCoverage").textContent = "尚未加载课程";
  $("cardDraftView").textContent = "";
  $("cardSources").textContent = "";
  $("humanOverrides").textContent = "";
  notice("analysisFeedback", "");
  for (const id of [...Object.values(reviewFields), "humanInternalNotes"]) $(id).value = "";
}

function readReview() {
  const values = {};
  for (const [key, id] of Object.entries(reviewFields)) {
    const text = $(id).value;
    values[key] = ["summary", "target_audience", "recommendation_reason"].includes(key)
      ? text : text.split("\n").map((line) => line.trim()).filter(Boolean);
  }
  return values;
}

function evidenceLine(item) {
  if (typeof item === "string") return `<div>${esc(item)}</div>`;
  if (!item) return "";
  const title = item.item || item.claim || item.note || item.title || item.topic || "";
  const link = item.url ? sourceLink(item.url, `P${item.page} ${item.timestamp || "查看原片"}`) : "";
  return `<div>${link} ${esc(title)} ${esc(item.summary || item.detail || "")}</div>`;
}

function displayCard(c) {
  if (c.course_id !== Number($("reviewCourseSelect").value)) return;
  state.currentCard = c;
  state.dirty = false;
  const g = c.merged_preview || {};
  const quality = g.quality_assessment || {};
  $("reviewFields").disabled = !c.revision;
  $("cardCoverage").textContent = `${c.coverage_scope} · ${labelStatus(c.review_status)} · 已审版本 ${c.versions.length} 个`;
  if (c.needs_reanalysis) $("cardCoverage").textContent += " · 旧稿或来源已变更，请重新分析后再认可";
  $("reviewFields").querySelector(".primary").disabled = Boolean(c.needs_reanalysis);
  $("cardSources").innerHTML = Object.entries(c.skills).map(([key, run]) => {
    const model = run.provider_used.match(/^(?:openai_compatible|openai_responses|anthropic|gemini|ollama|local_openai):(.+)@[a-f0-9]{12}$/)?.[1];
    const source = run.provider_used === "local_extractive" ? "本地规则 · 未调用 AI"
      : model ? `AI · ${model}${run.request_count == null ? "" : " · " + run.request_count + " 次请求"}` : "历史记录 · 来源未确认";
    return `<div class="source-row"><span>${esc(skillName(key))} · ${esc(source)}</span>
      <small>v${run.skill_version} · ${esc(localTime(run.created_at))}</small></div>`;
  }).join("");
  if (Object.keys(c.human).length) $("humanOverrides").textContent = "下方保留了人工修改。审核与导出以编辑框中的内容为准。";
  const groups = [
    ["概述依据", g.evidence_refs], ["质量依据", quality.evidence], ["需人工确认", quality.manual_checks],
    ["推荐章节", g.recommended_chapters], ["步骤与示例", g.steps_and_examples],
  ];
  $("cardDraftView").innerHTML = c.revision ? [
    `<div><strong>概述</strong>　${esc(c.generated.summary || "尚未生成")}</div>`,
    g.learning_outcomes?.length ? `<div><strong>学完能做什么</strong>　${esc(g.learning_outcomes.join("；"))}</div>` : "",
    `<div><strong>质量初评</strong>　${esc(quality.structure_assessment || "尚未生成")}</div>`,
    quality.example_sufficiency ? `<div><strong>示例充分度</strong>　${esc(quality.example_sufficiency)}</div>` : "",
    quality.audience_fit ? `<div><strong>适用人群判断</strong>　${esc(quality.audience_fit)}</div>` : "",
    ...groups.map(([label, list]) => Array.isArray(list) && list.length ?
      `<section><strong>${label}</strong>${list.map(evidenceLine).join("")}</section>` : ""),
  ].join("") : (state.courses.find((course) => course.id === c.course_id)?.analyzed_count
    ? "文本已就绪。勾选上方分析项目后点击生成。" : "请先在选集与导入中采集、导入字幕或转写音频。");
  for (const [key, id] of Object.entries(reviewFields)) {
    $(id).value = Array.isArray(g[key]) ? g[key].join("\n") : g[key] ?? "";
  }
  $("humanInternalNotes").value = c.internal_notes || "";
  state.original = readReview();
}

async function loadCurrentCard() {
  if (state.analyzing) return;
  const cid = Number($("reviewCourseSelect").value);
  if (!cid || !canLeaveReview()) return;
  resetReview();
  const request = state.reviewRequest;
  try {
    const data = await api(`/api/courses/${cid}/card`);
    if (request === state.reviewRequest) displayCard(data.card);
  } catch (err) { showToast(err.message); }
}

async function analyze(skill_keys) {
  const cid = Number($("reviewCourseSelect").value);
  if (state.analyzing) return;
  if (!cid) return showToast("请先选择课程");
  if (!skill_keys.length) return showToast("请先勾选分析项目");
  if (state.dirty) return showToast("请先暂存审阅修改，再重新分析");
  state.analyzing = true;
  const buttons = [$("btnAnalyze"), $("btnLoadCard"), $("reviewCourseSelect"),
    ...document.querySelectorAll("#skillsEditorList button, .review-skill-check")];
  for (const el of buttons) el.disabled = true;
  let timer;
  try {
    if (!await readyToAnalyze()) return;
    const seq = ++state.reviewRequest;
    $("reviewFields").disabled = true;
    notice("analysisFeedback", "正在准备分析 · " + skill_keys.map(skillName).join("、"));
    const poll = async () => {
      try {
        const {detail} = await api(`/api/courses/${cid}/analysis-status`);
        if (timer && detail && seq === state.reviewRequest) notice("analysisFeedback", detail);
      } catch { /* 进度查询失败不影响正在执行的分析。 */ }
      if (timer && seq === state.reviewRequest) timer = setTimeout(poll, 1500);
    };
    timer = setTimeout(poll, 600);
    const res = await post(`/api/courses/${cid}/analyze`, {skill_keys, model_revision:state.settings.model_revision});
    clearTimeout(timer);
    timer = null;
    if (seq === state.reviewRequest) displayCard(res.card);
    notice("analysisFeedback", res.card.analysis.detail);
    showToast(res.card.analysis.detail);
    await refreshLists().catch((err) => showToast("分析已完成，刷新列表失败。" + err.message));
  } catch (err) {
    notice("analysisFeedback", "分析未完成。" + err.message, "error");
    showToast(err.message);
  } finally {
    clearTimeout(timer);
    timer = null;
    state.analyzing = false;
    for (const el of buttons) el.disabled = false;
    $("reviewFields").disabled = !state.currentCard?.revision;
  }
}

$("reviewFields").addEventListener("input", () => { state.dirty = true; });
$("reviewCourseSelect").addEventListener("change", () => {
  if (!canLeaveReview()) {
    $("reviewCourseSelect").value = state.currentCard.course_id;
    return;
  }
  resetReview();
  loadCurrentCard();
});
action("btnLoadCard", loadCurrentCard);
action("btnAnalyze", () => analyze(Array.from(document.querySelectorAll(".review-skill-check:checked"), (el) => el.value)));

async function submitReview(review_status) {
  const cid = Number($("reviewCourseSelect").value);
  const card = state.currentCard;
  if (card?.course_id !== cid || !card.revision) return showToast("请先加载对应课程的推荐卡");
  const human_fields = readReview();
  for (const key of Object.keys(human_fields)) {
    if (JSON.stringify(human_fields[key]) === JSON.stringify(state.original[key])) delete human_fields[key];
  }
  const seq = ++state.reviewRequest;
  $("reviewFields").disabled = true;
  try {
    const res = await api(`/api/courses/${cid}/review`, {
      method: "PUT", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({review_status, human_fields, expected_revision: card.revision,
        internal_notes: $("humanInternalNotes").value}),
    });
    if (seq === state.reviewRequest) displayCard(res.card);
    showToast("审核已保存 · " + labelStatus(review_status));
    await loadCourses();
  } catch (err) { showToast(err.message); }
  finally {
    if (seq === state.reviewRequest) $("reviewFields").disabled = false;
  }
}

function renderExportList() {
  const batch = state.batches.find((b) => b.id === Number($("exportBatchSelect").value));
  const approved = state.courses.filter((c) => c.review_status === "approved" && c.bvid !== DEMO_BVID &&
    (!batch || batch.items.some((it) => it.course_id === c.id)));
  const previous = new Map(Array.from($("exportCourseList").querySelectorAll("input"), (el) => [el.value, el.checked]));
  $("exportCourseList").innerHTML = approved.map((c) =>
    `<label class="ep-row"><input type="checkbox" value="${c.id}" ${previous.get(String(c.id)) === false ? "" : "checked"}/>
     ${esc(displayName(c))} · ${esc(c.coverage_scope)}</label>`
  ).join("") || '<div class="hint">当前范围没有已认可的课程。</div>';
}

$("exportBatchSelect").addEventListener("change", () => {
  $("batchIndexView").textContent = "";
  renderExportList();
});
action("btnViewBatchIndex", async () => {
  const bid = $("exportBatchSelect").value;
  if (!bid) return showToast("请先选择一个批次");
  const data = await api(`/api/batches/${bid}/index`);
  $("batchIndexView").textContent = JSON.stringify(data, null, 2);
});

action("btnExportApproved", async () => {
  const batch_id = Number($("exportBatchSelect").value) || null;
  const course_ids = Array.from($("exportCourseList").querySelectorAll("input:checked"), (el) => Number(el.value));
  if (!course_ids.length && !confirm("未选中任何已认可课程。本次将清空上次由工具生成的卡片，继续吗？")) return;
  const {export: result} = await post("/api/exports", {batch_id, course_ids});
  $("exportResult").textContent = `已导出 ${result.count} 门课\n${result.export_dir}\n${result.exported_bvids.join(" · ")}`;
  $("ragQueryResult").textContent = "";
  showToast(`已导出 ${result.count} 门已认可课程`);
});

action("btnRagQuery", async () => {
  const question = $("ragQueryInput").value.trim();
  if (!question) return showToast("请输入检索问题");
  const data = await post("/api/rag/test-query", {question});
  $("ragQueryResult").innerHTML = data.abstained ? esc(data.reason) : data.hits.map((hit) =>
    `<section><strong>${sourceLink(hit.url, hit.title)}</strong> · ${esc(hit.section)}
      <div>${esc(hit.excerpt)}</div>${hit.jump_links.map((url, i) => sourceLink(url, "原片证据 " + (i+1))).join("　")}</section>`
  ).join("");
});


// 动态列表采用事件委托，页面无需执行任何内联脚本。
document.addEventListener("click", event => {
  const button = event.target.closest("button[data-cmd]");
  if (!button) return;
  const {cmd, id, item} = button.dataset;
  const target = Number(id);
  const child = item ? Number(item) : undefined;
  switch (cmd) {
    case "access": return openAccessSettings();
    case "model": return openModel();
    case "focus": return focusBatch(target);
    case "results": return openResults(target, child);
    case "course": return openCourse(target, "batches");
    case "delete-course": return deleteCourse(target);
    case "unselect":
      state.pendingCourses.delete(target);
      return updatePickerStats();
    case "toggle": return toggleBatch(target);
    case "delete-batch": return removeBatch(target, child);
    case "retry": case "transcribe":
      return batchAction(target, "items/" + child + "/retry", {force_transcribe: cmd === "transcribe"});
    case "run": case "cancel": case "resume": return batchAction(target, cmd);
    case "approved": case "hold": case "rejected": return submitReview(cmd);
  }
});

bindSettings();
bindResults();
bindHome();
$("quickForm").disabled = true;
Promise.all([loadHealth(), loadSkills().then(refreshLists)])
  .then(loadSettings)
  .then(() => {
    $("modelForm").disabled = $("quickForm").disabled = Boolean(state.legacy);
    setSource(true, false);
    showTab(location.hash.slice(1) || "home", false);
  })
  .catch(err => {
    notice("restartNotice", "工作台加载失败，请刷新页面或重启工作台。" + err.message, "error");
  });
