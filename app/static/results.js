"use strict";

let resultSequence = 0;
let currentResult = null;
const selectedBatch = () => state.batches.find(b => b.id === Number($("resultBatch").value));

function timestamp(seconds) {
  const s = Math.floor(seconds), pad = n => String(n).padStart(2, "0");
  return (s >= 3600 ? pad(Math.floor(s/3600)) + ":" : "") + pad(Math.floor(s/60)%60) + ":" + pad(s%60);
}

function openResults(batchId, episodeId) {
  state.resultTarget = {batchId, episodeId};
  showTab("results");
}

const selectedItem = () => selectedBatch()?.items.find(it => it.episode_id === Number($("resultEpisode").value));
let lastResultState = "", matches = [], cursor = -1;
function resultKey(item) {
  return [selectedBatch()?.id, item?.id, item?.status, item?.transcript_path, item?.error_msg].join("|");
}

function syncResults(finished) {
  const item = selectedItem();
  if (!selectedBatch() || !item || lastResultState !== resultKey(item) || finished) refreshResults();
  else if (activeBatch(selectedBatch()) && item.status !== "done") showStage(item);
}

function showStage(item) {
  notice("resultStatus", `P${item.page} · ${item.error_msg || item.stage_detail || labelStatus(item.status)}` +
    (currentResult?.notes ? " · 以下为上次结果" : ""), item.error_msg ? "warning" : "");
}

function refreshResults() {
  const target = state.resultTarget || {};
  state.resultTarget = null;
  $("emptyResults").classList.toggle("hidden", Boolean(state.batches.length));
  $("resultsBody").classList.toggle("hidden", !state.batches.length);
  $("emptyResults").innerHTML = state.batches.length ? "" : emptyState("还没有字幕", "先处理视频或导入本地字幕。","开始处理");
  updateOptions($("resultBatch"), state.batches.map(b =>
    `<option value="${b.id}">#${b.id} · ${esc(batchTitle(b))}</option>`).join(""), target.batchId);
  const batch = selectedBatch();
  const items = batch?.items || [];
  const first = items.find(it => it.transcript_path) || items[0];
  const preferred = target.episodeId || (target.batchId ? first?.episode_id : $("resultEpisode").value || first?.episode_id);
  updateOptions($("resultEpisode"), items.map(it =>
    `<option value="${it.episode_id}">${esc(it.course_title)} · ${episodeLabel(it.page,it.episode_title)} · ${it.transcript_path ? "有字幕" : esc(labelStatus(it.status))}</option>`
  ).join(""), preferred);
  const any = items.some(it => it.transcript_path);
  $("btnSummarize").disabled = !any || activeBatch(batch);
  $("btnSummarize").classList.toggle("hidden", items.length <= 1);
  $("btnZip").disabled = !any;
  loadEpisode();
}

function updateReadButtons() {
  const doc = currentResult;
  $("btnText").disabled = $("copyText").disabled = $("transcriptSearch").disabled = !doc;
  $("btnMarkdown").disabled = $("copyNotes").disabled = !doc?.notes;
  $("btnSummarizeOne").disabled = !doc || activeBatch(selectedBatch());
}
async function loadEpisode() {
  const seq = ++resultSequence;
  const item = selectedItem();
  if (item && state.tab === "results" && location.hash === "#results") {
    const results = {batchId: selectedBatch().id, episodeId: item.episode_id};
    history.replaceState({results}, "");
  }
  lastResultState = resultKey(item);
  const keep = currentResult && currentResult.id === item?.episode_id;
  const keptQuery = keep ? $("transcriptSearch").value : "";
  const scroll = keep ? $("transcriptView").scrollTop : 0;
  const noteScroll = keep ? $("noteView").scrollTop : 0;
  const index = keep ? cursor : -1;
  currentResult = null;
  updateReadButtons();
  $("transcriptView").replaceChildren();
  $("noteView").replaceChildren();
  $("transcriptSearch").value = keptQuery;
  searchText();
  const actions = $("resultActions");
  actions.classList.add("hidden");
  actions.replaceChildren();
  if (!item) return notice("resultStatus", "没有可显示的分集。");
  const batch = selectedBatch();
  if (item.error_msg || !item.transcript_path || activeBatch(batch)) {
    actions.classList.remove("hidden");
    actions.innerHTML = `<button data-cmd="focus" data-id="${batch.id}">查看任务</button>` +
      (item.status === "needs_login" ? '<button data-cmd="access">配置会话</button>' : "") +
      (item.error_code === "skill_failed" ? '<button data-cmd="model">检查模型</button>' : "");
  }
  if (!item.transcript_path) {
    showStage(item);
    $("transcriptView").innerHTML = emptyState("暂无字幕", "可在任务队列查看进度或处理异常。", "查看任务", "queue");
    return;
  }
  notice("resultStatus", "正在读取字幕…");
  try {
    const doc = await api("/api/episodes/" + item.episode_id + "/result");
    if (seq !== resultSequence) return;
    currentResult = doc;
    updateReadButtons();
    const link = s => doc.demo ? `<time>${timestamp(s.start)}</time>` : sourceLink(videoUrl(doc, s.start), timestamp(s.start));
    $("transcriptView").innerHTML = doc.segments.map(s =>
      `<div class="cue" id="segment-${s.id}">${link(s)}<span>${esc(s.text)}</span></div>`).join("");
    if (keptQuery) searchText(index);
    $("transcriptView").scrollTop = scroll;
    const note = doc.notes;
    const working = activeBatch(batch) && item.status !== "done";
    const source = {bilibili_human: "B 站人工字幕", bilibili_ai: "B 站 AI 字幕",
      faster_whisper: "本机 Whisper 转写", manual_import: "本地导入"}[item.subtitle_source] || "字幕";
    const info = note ? (working || item.error_msg ? "上次结果 · " : "AI · ") + doc.model + " · " + localTime(doc.generated_at) :
      working ? (item.stage_detail || "正在处理") : "暂无 AI 笔记";
    notice("resultStatus", `P${doc.page} · ${source} · ${doc.segments.length} 段 · ${info}` +
      (item.error_msg ? " · " + item.error_msg : ""), item.error_msg ? "warning" : "");
    $("noteView").innerHTML = note ?
      `<h3>总结</h3><p>${esc(note.summary)}</p><h3>${doc.demo ? "要点与原文" : "要点与原片"}</h3>` +
      note.points.map(p => `<div class="cue">${link(p)}<button class="locate" data-segment="${Number(p.segment_id)}"
        title="定位原始字幕">${esc(p.text)}</button></div>`).join("") +
      `<h3>精炼正文</h3><p>${esc(note.refined)}</p>` :
      working ? '<p class="hint">笔记生成后会自动显示在这里。</p>' :
        '<p class="hint">本集已有字幕，点击上方「总结本集」生成笔记。</p>';
    $("noteView").scrollTop = noteScroll;
  } catch (err) {
    if (seq === resultSequence) notice("resultStatus", err.message, "error");
  }
}

function revealCue(id) {
  const row = $("segment-" + id);
  if (!row) return;
  if (matches.length) {
    cursor = matches.indexOf(Number(id));
    $("matchCount").textContent = (cursor < 0 ? "" : (cursor+1) + "/") + matches.length + " 段";
  }
  $("transcriptView").querySelector(".located")?.classList.remove("located");
  row.classList.add("located");
  const list = $("transcriptView");
  list.scrollTop += row.getBoundingClientRect().top - list.getBoundingClientRect().top - list.clientHeight / 3;
  if (row.getBoundingClientRect().top < 0 || row.getBoundingClientRect().bottom > window.innerHeight)
    row.scrollIntoView({block:"center"});
}

function visitMatch(delta) {
  if (!matches.length) return;
  cursor = cursor < 0 ? (delta > 0 ? 0 : matches.length - 1) : (cursor + delta + matches.length) % matches.length;
  revealCue(matches[cursor]);
}

function searchText(keepIndex = -1) {
  const query = $("transcriptSearch").value.trim().toLocaleLowerCase();
  matches = [];
  cursor = -1;
  $("transcriptView").querySelector(".located")?.classList.remove("located");
  if (currentResult) for (const seg of currentResult.segments) {
    const span = $("segment-" + seg.id).querySelector("span");
    const index = query ? seg.text.toLocaleLowerCase().indexOf(query) : -1;
    if (index === -1) {
      if (span.firstElementChild) span.textContent = seg.text;
      continue;
    }
    const mark = document.createElement("mark");
    mark.textContent = seg.text.slice(index,index + query.length);
    span.replaceChildren(seg.text.slice(0,index), mark, seg.text.slice(index + query.length));
    matches.push(seg.id);
  }
  $("matchCount").textContent = query && currentResult ? "0 段" : "";
  $("prevHit").disabled = $("nextHit").disabled = !matches.length;
  if (keepIndex >= 0 && matches[keepIndex]) {
    cursor = keepIndex;
    $("matchCount").textContent = `${cursor+1}/${matches.length} 段`;
    $("segment-" + matches[cursor]).classList.add("located");
  } else if (keepIndex === -1) visitMatch(1);
}

function videoUrl(doc, start) {
  if (doc.demo) return "本地示例，无对应原片";
  return "https://www.bilibili.com/video/" + doc.bvid + "?p=" + doc.page +
    (start == null ? "" : "&t=" + Math.floor(start));
}

function saveBlob(blob, name) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}

function episodeText(markdown) {
  const d = currentResult;
  if (!d || (markdown && !d.notes)) return;
  const n = d.notes;
  const title = d.title && d.title !== "P" + d.page ? " · " + d.title : "";
  const text = markdown ?
    [`# ${d.course} · P${d.page}${title}`, videoUrl(d), "模型 · " + d.model,
      "## 总结", n.summary, "## 要点",
      n.points.map(p => d.demo ? "- " + timestamp(p.start) + " " + p.text : `- [${timestamp(p.start)}](${videoUrl(d,p.start)}) ${p.text}`).join("\n"),
      "## 精炼正文", n.refined].join("\n\n") :
    d.segments.map(s => `[${timestamp(s.start)}] ${s.text}`).join("\n");
  return text;
}

function downloadEpisode(markdown) {
  const d = currentResult, text = episodeText(markdown);
  if (!text) return;
  saveBlob(new Blob([text + "\n"], {type:"text/plain;charset=utf-8"}), d.bvid + "_P" + d.page + (markdown ? ".md" : ".txt"));
}

async function requireAI() {
  if (!await readyToAnalyze()) return false;
  if (state.settings.provider_mode !== "local_extractive") return true;
  openModel();
  notice("modelFeedback", "请先保存并启用模型，也可以在开始页选择「仅字幕」。", "warning");
  return false;
}

function bindResults() {
  $("resultBatch").onchange = () => {
    state.resultTarget = {batchId: selectedBatch()?.id};
    refreshResults();
  };
  $("resultEpisode").onchange = loadEpisode;
  action("btnRefreshResult", async () => {await refreshLists(); refreshResults();});
  action("btnText", () => downloadEpisode(false));
  action("btnMarkdown", () => downloadEpisode(true));
  action("btnZip", async () => {
    const id = selectedBatch()?.id;
    if (!id) return;
    const r = await fetch("/api/batches/" + id + "/download");
    if (!r.ok) throw new Error((await r.json()).detail);
    saveBlob(await r.blob(), "videos-" + id + ".zip");
  });
  $("transcriptSearch").oninput = () => searchText();
  $("transcriptSearch").onkeydown = e => {
    if (e.key === "Enter" && !e.isComposing) visitMatch(e.shiftKey ? -1 : 1);
  };
  $("prevHit").onclick = () => visitMatch(-1);
  $("nextHit").onclick = () => visitMatch(1);
  $("noteView").onclick = e => {
    const segment = e.target.closest("[data-segment]")?.dataset.segment;
    if (segment) revealCue(segment);
  };
  for (const [id, notes] of [["copyText",false], ["copyNotes",true]]) {
    action(id, async () => {
      const text = episodeText(notes);
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        showToast(notes ? "已复制 Markdown 笔记。" : "已复制带时间戳的字幕。");
      } catch { showToast("无法写入剪贴板，请下载文件或手动复制。"); }
    });
  }
  action("btnSummarizeOne", () => summarizeResults(true));
  action("btnSummarize", () => summarizeResults(false));
}

async function summarizeResults(single) {
  const batch = selectedBatch();
  const items = single ? [selectedItem()] : batch?.items || [];
  if (!batch || activeBatch(batch) || !await requireAI()) return;
  const selections = items.filter(it => it?.transcript_path).map(it => ({course_id:it.course_id,pages:[it.page]}));
  const message = `使用已有字幕生成 ${selections.length} 集笔记。${modelPrivacy(state.settings)}继续吗？`;
  if (!selections.length || !confirm(message)) return;
  const res = await post("/api/batches", {
    name:`笔记 · #${batch.id}` + (single ? " P" + items[0].page : ""),
    selections, selected_skills:["saved_text_notes"],
  });
  try {
    await post("/api/batches/" + res.batch.id + "/run?model_revision=" + state.settings.model_revision);
  } finally {
    await refreshLists();
    if (state.tab === "results") openResults(res.batch.id, single ? items[0].episode_id : undefined);
  }
}
