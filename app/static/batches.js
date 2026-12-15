"use strict";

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
  const opts = state.courses
    .map((c) => `<option value="${c.id}">${esc(displayName(c))}${c.title === c.bvid ? "" : " · " + esc(c.bvid || "待解析")}</option>`)
    .join("");
  updateOptions($("batchCourseSelect"), opts, preferred);
  updateOptions($("skillCourseSelect"), opts, preferred);
  renderEpisodePicker(previousCourse === batchCourse()?.id ? pages : undefined);
  if (typeof renderSkillCourseState === "function") renderSkillCourseState();
}

function renderCourses() {
  const query = $("courseSearch").value.trim().toLowerCase();
  const filter = $("courseFilter").value;
  const courses = state.courses.filter((c) => {
    if ((filter === "ready" && !c.analyzed_count) || (filter === "empty" && c.analyzed_count)) return false;
    return [c.title, c.bvid, c.author, ...c.episodes.map((ep) => ep.title)].join(" ").toLowerCase().includes(query);
  });
  $("courseCount").textContent = `显示 ${courses.length} / ${state.courses.length} 个视频`;
  $("coursesList").innerHTML =
    courses
      .map((c) => {
        const batch = state.batches.find((b) => b.items.some((it) => it.course_id === c.id && it.transcript_path));
        const episode = batch?.items.find((it) => it.course_id === c.id && it.transcript_path);
        return `<div class="library-row">
      <span class="type-icon">${icon("play")}</span>
      <div class="row-body"><strong>${esc(displayName(c))}</strong>
        <div class="meta">${sourceLink(c.source_url, c.bvid || "短链待解析")} ${esc(c.author)}
        · 已有字幕 ${c.analyzed_count}/${c.total_episodes || "?"} 集</div>
      </div>
      <div class="actions">
        ${episode ? `<button class="link-btn" data-cmd="results" data-id="${batch.id}" data-item="${episode.episode_id}">查看结果</button>` : ""}
        ${c.analyzed_count ? `<button class="light" data-cmd="skill" data-id="${c.id}">Skill 分析</button>` : ""}
        <button data-cmd="course" data-id="${c.id}">选集</button>
        <button class="icon-btn danger" aria-label="删除视频 ${esc(displayName(c))}" title="删除视频" data-cmd="delete-course" data-id="${c.id}">${icon("trash")}</button>
      </div>
    </div>`;
      })
      .join("") ||
    (state.courses.length
      ? emptyState("没有匹配的视频", "请调整关键词或筛选条件。")
      : emptyState("视频库还是空的", "可以先收藏链接，稍后再选择分集。", "添加视频"));
}

function openCourse(cid, tab) {
  if (tab === "skills") {
    openSkillForCourse(cid);
    return;
  }
  $("batchCourseSelect").value = cid;
  renderEpisodePicker();
  showTab(tab);
}

async function deleteCourse(cid) {
  const clear = $("chkDeleteCourseFiles").checked;
  if (!confirm(`确认删除这门课程和全部笔记、分析报告${clear ? "，同时删除本地缓存" : ""}？`)) return;
  try {
    await api(`/api/courses/${cid}?delete_files=${clear}`, { method: "DELETE" });
    await refreshLists();
    showToast("课程已删除");
  } catch (err) {
    showToast(err.message);
  }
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
  const episodes = course.episodes.filter((ep) => !course.total_episodes || ep.page <= course.total_episodes);
  if (!course.total_episodes) {
    for (const page of new Set([...hints, ...selection])) {
      if (!episodes.some((ep) => ep.page === page)) episodes.push({ page, title: "待展开目录" });
    }
    episodes.sort((a, b) => a.page - b.page);
  }
  $("episodePickerList").innerHTML = episodes
    .map(
      (ep) => `
    <label class="ep-row">
      <input type="checkbox" class="ep-check" value="${ep.page}" data-cached="${Boolean(ep.transcript_path)}" ${
        selection.includes(ep.page) ? "checked" : ""
      } />
      <span>${episodeLabel(ep.page, ep.title)} · ${ep.duration_sec ? Math.ceil(ep.duration_sec / 60) + " 分钟" : "时长未知"} ${
        ep.transcript_path ? "· 已有文本" : ""
      }</span>
    </label>`
    )
    .join("");
  const opts = episodes
    .filter((ep) => ep.id)
    .map((ep) => `<option value="${ep.id}">${episodeLabel(ep.page, ep.title)}${ep.audio_path ? "（有音频）" : ""}</option>`)
    .join("");
  const importSelect = $("importEpisodeSelect");
  const target = episodes.find((ep) => selection.includes(ep.page));
  const placeholder = target && !target.id ? '<option value="">请先展开目录或创建批次</option>' : "";
  const current = episodes.find((ep) => ep.id === Number(importSelect.value));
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
  return Array.from(selections, ([course_id, pages]) => ({ course_id, pages })).filter((s) => s.pages.length);
}

function updatePickerStats() {
  const entries = allSelections();
  let seconds = 0;
  let count = 0;
  let unknown = 0;
  for (const { course_id, pages } of entries) {
    const course = state.courses.find((c) => c.id === course_id);
    count += pages.length;
    for (const page of pages) {
      const dur = course?.episodes.find((ep) => ep.page === page)?.duration_sec;
      if (dur) seconds += dur;
      else unknown++;
    }
  }
  $("episodePickerStats").textContent = `本批 ${entries.length} 门课 · ${count}/30 集 · 已知时长 ${(seconds / 60).toFixed(1)} 分钟${
    unknown ? "，另有 " + unknown + " 集时长未知" : ""
  }`;
  $("episodePickerStats").classList.toggle("error", count > 30);
  $("batchSelections").innerHTML = entries
    .filter((e) => e.course_id !== batchCourse()?.id)
    .map(
      ({ course_id, pages }) => `
    <div class="item-head meta">${esc(displayName(state.courses.find((c) => c.id === course_id)))} · ${pages.length} 集
      <button data-cmd="unselect" data-id="${course_id}">移出本批</button>
    </div>`
    )
    .join("");
}

async function applyPageRange() {
  const course = batchCourse();
  const page_range = $("pickerRange").value.trim();
  if (!course?.bvid || !page_range) return true;
  try {
    const data = await post("/api/courses/preview", { raw_text: course.bvid, page_range });
    if (course.id !== batchCourse()?.id || page_range !== $("pickerRange").value.trim()) return false;
    if (data.errors.length) throw new Error(data.errors[0]);
    const pages = data.items.map((item) => item.page);
    if (course.total_episodes && pages.some((p) => p > course.total_episodes)) {
      throw new Error("目录中共有 " + course.total_episodes + " 集，请核对范围。");
    }
    const others = allSelections()
      .filter((s) => s.course_id !== course.id)
      .reduce((n, s) => n + s.pages.length, 0);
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

async function addLinks(pick) {
  const res = await post("/api/courses/inbox", { raw_text: $("inboxInput").value, page_range: requestedRange() });
  const added = res.added_or_matched;
  const errors = res.errors || [];
  $("inboxInput").value = errors.map((e) => e.input).join("\n");
  previewInput();
  const ids = [...new Set(added.map((row) => row.course.id))];
  for (const id of ids) state.pageHints.delete(id);
  for (const { course, preselected_p, preselected_pages } of added) {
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
  if (added.some((row) => !row.course.bvid)) showToast("短链需先展开目录。");
}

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
  const finished = state.batches.some(
    (prev) => activeBatch(prev) && !data.batches.some((b) => b.id === prev.id && activeBatch(b))
  );
  state.batches = data.batches;
  if (state.tab === "results") syncResults(finished);
  renderRecent();
  renderQueue();
  renderCourses();
  scheduleBatchPolling();
  if (finished) await loadCourses();
}

function focusBatch(id) {
  state.queueFilter = "all";
  state.queueOpen.add(id);
  state.queueClosed.delete(id);
  renderQueue();
  showTab("queue");
  const row = $("batch-" + id);
  if (row && row.getBoundingClientRect().top > window.innerHeight * 0.6) row.scrollIntoView({ block: "start" });
}

function toggleBatch(id) {
  const opened = $("batch-" + id).classList.toggle("expanded");
  $("batch-" + id).querySelector(".expand").setAttribute("aria-expanded", opened);
  (opened ? state.queueOpen : state.queueClosed).add(id);
  (opened ? state.queueClosed : state.queueOpen).delete(id);
}

function skillName(key) {
  if (["episode_notes", "saved_text_notes"].includes(key)) return "带时间戳简要笔记";
  return state.skills.find((s) => s.key === key)?.name || key;
}

function renderQueue() {
  const filter = state.queueFilter;
  $("queueFilter")
    .querySelectorAll("button")
    .forEach((btn) => btn.setAttribute("aria-pressed", btn.dataset.filter === filter));
  const batches = state.batches.filter(
    (b) => filter === "all" || (filter === "active" ? activeBatch(b) : filter === "done" ? b.status === "completed" : !activeBatch(b) && b.status !== "completed")
  );
  $("batchCount").textContent = `显示 ${batches.length} / ${state.batches.length} 个任务`;
  $("batchesList").innerHTML =
    batches
      .map((b) => {
        const active = activeBatch(b);
        const items = b.items
          .map((it) => {
            const pct = Math.max(0, Math.min(100, it.progress_pct));
            const detail = it.error_msg || it.stage_detail || "";
            const retry = !active && !["done", "ready", "awaiting_analysis"].includes(it.status);
            const analysisError = it.error_code === "skill_failed";
            return `<div class="batch-item-row">
        <div class="item-head">
          <span>${esc(it.course_title || it.bvid)} · ${episodeLabel(it.page, it.episode_title)} · ${esc(labelStatus(it.status))}</span>
          <div class="actions">
            ${it.transcript_path ? `<button data-cmd="results" data-id="${b.id}" data-item="${it.episode_id}">字幕与笔记</button>` : ""}
            ${analysisError ? `<button data-cmd="model">检查模型</button>` : ""}
            ${retry && (!b.remote_paused || analysisError) ? `<button data-cmd="retry" data-id="${b.id}" data-item="${it.id}">${analysisError ? "重试笔记" : "重试"}</button>` : ""}
            ${retry && !analysisError && !b.selected_skills.includes("saved_text_notes") && (!b.remote_paused || it.audio_path) ? `<button data-cmd="transcribe" data-id="${b.id}" data-item="${it.id}">直接转写</button>` : ""}
            <button class="danger" data-cmd="delete-batch" data-id="${b.id}" data-item="${it.id}">移除</button>
          </div>
        </div>
        ${pct > 0 && it.status !== "done" ? `<progress max="100" value="${pct}"></progress>` : ""}
        <div class="meta ${it.error_msg ? "error" : ""}">${pct ? pct + "% · " : ""}${esc(detail)}</div>
      </div>`;
          })
          .join("");
        const resume = !active && b.status !== "ready" && b.items.some((it) => !["done", "ready", "awaiting_analysis"].includes(it.status));
        const onlyAnalysis = b.items.every((it) => ["done", "awaiting_analysis"].includes(it.status));
        const open = state.queueOpen.has(b.id) || (!state.queueClosed.has(b.id) && (active || b.status === "partial" || b.status === "paused_rate_limit"));
        const count = b.items.filter((it) => it.status === "done").length;
        const hasText = b.items.some((it) => it.transcript_path);
        const pct = b.items.length ? Math.round(b.items.reduce((sum, it) => sum + it.progress_pct, 0) / b.items.length) : 0;
        return `<div id="batch-${b.id}" class="card batch${open ? " expanded" : ""}">
      <div class="item-head">
        <button class="expand" data-cmd="toggle" data-id="${b.id}" aria-expanded="${open}">
          ${icon("right")}<span>${esc(batchTitle(b))}</span>
        </button>
        <div class="actions">
          ${statusBadge(b.status)}
          ${active ? `<button data-cmd="cancel" data-id="${b.id}">取消任务</button>` : ""}
          ${b.status === "ready" ? `<button class="primary" data-cmd="run" data-id="${b.id}">${onlyAnalysis ? "生成笔记" : "开始运行"}</button>` : ""}
          ${resume ? `<button data-cmd="resume" data-id="${b.id}">恢复未完成分集</button>` : ""}
          ${hasText ? `<button class="light" data-cmd="results" data-id="${b.id}">查看与下载</button>` : ""}
          ${!active ? `<button class="icon-btn danger" title="删除任务" aria-label="删除任务 #${b.id}" data-cmd="delete-batch" data-id="${b.id}">${icon("trash")}</button>` : ""}
        </div>
      </div>
      <div class="meta">#${b.id} · ${count}/${b.items.length} 集 · ${b.selected_skills.map((key) => esc(skillName(key))).join(" · ") || "仅字幕"} · ${esc(localTime(b.created_at))}</div>
      ${active ? `<progress max="100" value="${pct}" aria-label="任务进度"></progress>` : ""}
      ${b.pause_reason ? `<div class="meta error">${esc(b.pause_reason)}</div>` : ""}
      <div class="batch-items">${items}</div>
    </div>`;
      })
      .join("") ||
    (state.batches.length
      ? emptyState("没有符合条件的任务", "请尝试其他筛选条件。")
      : emptyState("任务队列为空", "先添加链接，或直接导入本地字幕。", "开始处理"));
}

async function batchAction(id, verb, body) {
  try {
    const batch = state.batches.find((b) => b.id === id);
    const needsModel = verb !== "cancel" && batch?.selected_skills.length;
    if (needsModel) {
      if (!(await requireAI())) return;
      if (isApi(state.settings.provider_mode) && !confirm("按当前模型继续处理任务 #" + id + "。" + modelPrivacy(state.settings) + "继续吗？")) return;
    }
    const suffix = needsModel ? "?model_revision=" + state.settings.model_revision : "";
    await post(`/api/batches/${id}/${verb}` + suffix, body);
    await refreshLists();
  } catch (err) {
    showToast(err.message);
  }
}

async function removeBatch(id, item) {
  const clear = $("chkDeleteBatchFiles").checked;
  if (!confirm(`确认${item ? "移除这个分集任务" : "删除该批次"}${clear ? "，并清理未共享的缓存文件" : ""}？`)) return;
  try {
    const suffix = item ? "/items/" + item : "";
    await api(`/api/batches/${id}${suffix}?delete_files=${clear}`, { method: "DELETE" });
    await refreshLists();
  } catch (err) {
    showToast(err.message);
  }
}

async function createBatch(run) {
  if (!(await applyPageRange())) return;
  const selections = allSelections();
  const selected_skills = $("withNotes").checked ? ["episode_notes"] : [];
  if (!selections.length) return showToast("请先选择分集");
  if (selected_skills.length && !(await requireAI())) return;
  const { batch } = await post("/api/batches", {
    name: $("batchNameInput").value,
    selections,
    selected_skills,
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
      $("importPanel").scrollIntoView({ block: "nearest" });
    }
  }
}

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

async function importFile(kind) {
  const id = $("importEpisodeSelect").value;
  if (!id) return showToast("请先展开目录或创建批次，再选择分集");
  const course = batchCourse();
  const episode = course.episodes.find((ep) => ep.id === Number(id));
  if (kind === "transcribe" && !episode.audio_path) return showToast("本集没有已保存的音频，请先上传或下载");
  if (episode.transcript_path && !confirm(`确认替换 P${episode.page} 的文本？字幕变更后需重新生成简要笔记。`)) return;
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
    showToast(`P${episode.page} 已生成 ${res.segments_count} 条文本，可在字幕与笔记或 Skill 分析中查看。`);
  } finally {
    await refreshLists();
  }
}

function bindBatches() {
  $("batchCourseSelect").addEventListener("change", () => renderEpisodePicker());
  action("applyRange", applyPageRange);
  $("pickerRange").oninput = () => {
    $("pickerRangeError").textContent = "";
  };
  $("pickerRange").onkeydown = (e) => {
    if (e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      $("applyRange").click();
    }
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
    const remaining =
      30 -
      allSelections()
        .filter((e) => e.course_id !== batchCourse()?.id)
        .reduce((n, e) => n + e.pages.length, 0);
    renderEpisodePicker(
      Array.from(document.querySelectorAll('.ep-check[data-cached="false"]'), (el) => Number(el.value)).slice(
        0,
        Math.max(0, remaining)
      )
    );
    $("episodePickerList").dispatchEvent(new Event("change"));
  });
  action("includeCourse", async () => {
    if (!(await applyPageRange())) return;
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

  action("btnCreateAndRunBatch", () => createBatch(true));
  action("btnCreateBatch", () => createBatch(false));
  action("btnRefreshBatches", refreshLists);
  $("importEpisodeSelect").addEventListener("change", syncImportDraft);
  action("btnImportSubtitle", () => importFile("import-subtitle"));
  action("btnImportAudio", () => importFile("import-audio"));
  action("btnTranscribeLocal", () => importFile("transcribe"));
  action("btnImportReview", () => {
    const id = Number($("importEpisodeSelect").value);
    const batch = state.batches.find((b) => b.items.some((it) => it.episode_id === id));
    if (!batch) return showToast("请先把该分集加入批次");
    openResults(batch.id, id);
  });
}
