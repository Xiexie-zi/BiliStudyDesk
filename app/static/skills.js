"use strict";

const SOURCE_LABELS = { repo: "仓库内置", builtin: "预设", custom: "自定义" };
const selectedSkillCourse = () => state.courses.find((c) => c.id === Number($("skillCourseSelect").value));
const checkedSkillPages = () =>
  Array.from(document.querySelectorAll(".skill-ep-check:checked"), (el) => Number(el.value)).sort((a, b) => a - b);

function openSkillForCourse(courseId, preferredPages = null) {
  if (state.analyzing && courseId !== Number($("skillCourseSelect").value)) {
    return showToast("请等待当前 Skill 分析完成");
  }
  if (courseId) {
    $("skillCourseSelect").value = String(courseId);
    renderSkillCourseState(preferredPages);
  }
  showTab("skills");
}

function syncSkillCourseSelection() {
  const course = selectedSkillCourse();
  if (!course && state.courses.length) {
    $("skillCourseSelect").value = String(state.courses[0].id);
  }
  renderSkillCourseState();
}

function _readyEpisodes(course) {
  return (course?.episodes || []).filter((ep) => ep.transcript_path);
}

function _samplePages(episodes) {
  if (episodes.length <= 5) return episodes.map((ep) => ep.page);
  const picks = new Set([episodes[0].page, episodes[episodes.length - 1].page]);
  const mid1 = episodes[Math.floor(episodes.length * 0.35)].page;
  const mid2 = episodes[Math.floor(episodes.length * 0.65)].page;
  picks.add(mid1);
  picks.add(mid2);
  if (episodes.length >= 10) picks.add(episodes[1].page);
  return Array.from(picks).sort((a, b) => a - b);
}

function renderSkillEpisodes(preferredPages = null) {
  const course = selectedSkillCourse();
  const ready = _readyEpisodes(course);
  if (!course) {
    $("skillEpisodeList").innerHTML = '<div class="hint">视频库暂无课程，请先导入字幕或处理视频。</div>';
    $("skillCoverageStats").textContent = "";
    return;
  }
  if (!ready.length) {
    $("skillEpisodeList").innerHTML = '<div class="hint">该课程还没有可用字幕。请先在「开始处理」或「选集与导入」准备字幕。</div>';
    $("skillCoverageStats").textContent = "已有字幕 0 集";
    return;
  }
  const current = checkedSkillPages().filter((p) => ready.some((ep) => ep.page === p));
  const selected = preferredPages
    ? preferredPages.filter((p) => ready.some((ep) => ep.page === p))
    : current.length
    ? current
    : ready.length <= 8
    ? ready.map((ep) => ep.page)
    : _samplePages(ready);

  $("skillEpisodeList").innerHTML = ready
    .map(
      (ep) => `
    <label class="ep-row">
      <input type="checkbox" class="skill-ep-check" value="${ep.page}" ${selected.includes(ep.page) ? "checked" : ""} />
      <span>${episodeLabel(ep.page, ep.title)}${ep.duration_sec ? " · " + Math.ceil(ep.duration_sec / 60) + " 分钟" : ""}</span>
    </label>`
    )
    .join("");
  updateSkillCoverageStats();
}

function updateSkillCoverageStats() {
  const course = selectedSkillCourse();
  const ready = _readyEpisodes(course);
  const pages = checkedSkillPages();
  if (!course) {
    $("skillCoverageStats").textContent = "";
    return;
  }
  const total = course.total_episodes || ready.length;
  $("skillCoverageStats").textContent = `已勾选 ${pages.length} 集（已有字幕 ${ready.length} 集 / 课程共 ${total || "?"} 集）` +
    (pages.length ? ` · ${pages.map((p) => "P" + p).join(", ")}` : "");
}

function renderSkillDescription() {
  const sk = state.skills.find((s) => s.key === $("skillSelect").value);
  $("skillSelectedDesc").textContent = sk ? `${sk.description}（${SOURCE_LABELS[sk.source] || "自定义"} · v${sk.version}）` : "";
}

function renderSkillsList(preferredKey = "") {
  const prev = preferredKey || $("skillSelect").value;
  updateOptions(
    $("skillSelect"),
    state.skills
      .map(
        (s) =>
          `<option value="${esc(s.key)}">${esc(s.name)}（${SOURCE_LABELS[s.source] || "自定义"} · v${s.version}）</option>`
      )
      .join(""),
    prev
  );
  renderSkillDescription();

  $("skillsEditorList").innerHTML =
    state.skills
      .map((s) => {
        const badge = SOURCE_LABELS[s.source] || "自定义";
        const canReset = s.source === "repo" || s.source === "builtin";
        const canDelete = s.source === "custom";
        return `<div class="item-box">
        <div class="item-head">
          <span><strong>${esc(s.name)}</strong> <span class="skill-badge">${esc(badge)}</span> <small id="skillVersion_${esc(s.key)}">v${s.version}</small></span>
          <div class="actions">
            <button data-skill-pick="${esc(s.key)}">选用</button>
            <button class="light" data-skill-run="${esc(s.key)}">直接运行</button>
          </div>
        </div>
        <div class="meta">${esc(s.description)}${s.source_path ? ` · <code>${esc(s.source_path)}</code>` : ""}</div>
        <details>
          <summary>查看 / 编辑提示词或导入文件覆盖<i data-icon="down"></i></summary>
          <label>名称<input type="text" id="skillName_${esc(s.key)}" value="${esc(s.name)}" /></label>
          <label>说明<input type="text" id="skillDesc_${esc(s.key)}" value="${esc(s.description)}" /></label>
          <label>从文件导入覆盖（支持多选 .md / .txt）
            <input type="file" accept=".md,.markdown,.txt" multiple data-skill-overwrite="${esc(s.key)}" />
          </label>
          <label>提示词内容
            <textarea id="skillPrompt_${esc(s.key)}" rows="8">${esc(s.prompt_template)}</textarea>
          </label>
          <div class="actions">
            <button class="primary" data-skill-save="${esc(s.key)}">保存修改</button>
            ${canReset ? `<button data-skill-reset="${esc(s.key)}">恢复预设</button>` : ""}
            ${canDelete ? `<button class="danger" data-skill-delete="${esc(s.key)}">删除</button>` : ""}
          </div>
        </details>
      </div>`;
      })
      .join("") || '<p class="hint">暂无 Skill，请点击右上角导入 .md/.txt 或新建 Skill。</p>';
}

async function loadSkills(preferredKey = "") {
  const { skills } = await api("/api/skills");
  state.skills = skills;
  renderSkillsList(preferredKey);
}

function renderSkillReport(report) {
  state.currentSkillReport = report || null;
  $("btnCopySkillReport").disabled = $("btnDownloadSkillReport").disabled = !report;
  if (!report) {
    $("skillReportMeta").textContent = "";
    $("skillReportView").innerHTML =
      '<p class="hint">选择课程与 Skill 后点击「开始 Skill 分析」，生成的 Markdown 报告会显示在这里，时间戳会自动转为可跳转链接。</p>';
    return;
  }
  const fallbackPage = report.pages?.length === 1 ? report.pages[0] : null;
  $("skillReportMeta").textContent =
    `${report.skill_name} (v${report.skill_version}) · ${report.coverage_scope} · ${report.model_name} · ` +
    `${report.request_count} 次请求 · ${localTime(report.created_at)}`;
  $("skillReportView").innerHTML = renderMarkdown(report.output_markdown, report.bvid, fallbackPage);
}

function renderSkillReportsList() {
  const list = state.skillReports || [];
  $("skillReportsList").innerHTML =
    list
      .map((r) => {
        const active = state.currentSkillReport?.id === r.id ? " active-report" : "";
        return `<div class="report-item${active}">
          <div class="row-body">
            <strong>${esc(r.skill_name)} · ${esc(r.coverage_scope)}</strong>
            <div class="meta">${esc(r.model_name)} · ${esc(localTime(r.created_at))}</div>
          </div>
          <div class="actions">
            <button data-report-view="${r.id}">查看</button>
            <button class="icon-btn danger" data-report-delete="${r.id}" title="删除报告" aria-label="删除报告">${icon("trash")}</button>
          </div>
        </div>`;
      })
      .join("") || '<p class="hint">该课程暂无历史分析报告。</p>';
}

async function loadSkillReports(courseId, preferReportId = null) {
  if (!courseId) {
    state.skillReports = [];
    renderSkillReport(null);
    renderSkillReportsList();
    return;
  }
  const seq = ++state.skillRequest;
  try {
    const { reports } = await api(`/api/courses/${courseId}/skill-reports`);
    if (seq !== state.skillRequest) return;
    state.skillReports = reports;
    const hit =
      (preferReportId && reports.find((r) => r.id === preferReportId)) ||
      (state.currentSkillReport?.course_id === courseId && reports.find((r) => r.id === state.currentSkillReport.id)) ||
      reports[0] ||
      null;
    renderSkillReport(hit);
    renderSkillReportsList();
  } catch (err) {
    if (seq === state.skillRequest) showToast(err.message);
  }
}

function renderSkillCourseState(preferredPages = null) {
  const course = selectedSkillCourse();
  renderSkillEpisodes(preferredPages);
  loadSkillReports(course?.id || null);
}

async function requireSkillApi() {
  if (!(await readyToAnalyze())) return false;
  if (!isApi(state.settings.provider_mode)) {
    openModel();
    notice("modelFeedback", "「Skill 分析」需要模型 API（支持云端 API 或本机 Ollama / LM Studio）。请先配置并保存。", "warning");
    return false;
  }
  return true;
}

async function runSelectedSkill(explicitKey = null) {
  if (state.analyzing) return;
  const course = selectedSkillCourse();
  if (!course) return showToast("请先选择课程");
  const pages = checkedSkillPages();
  if (!pages.length) return showToast("请至少勾选 1 个有字幕的分集");
  const skillKey = explicitKey || $("skillSelect").value;
  if (!skillKey) return showToast("请先选择要运行的 Skill");
  if (explicitKey) {
    $("skillSelect").value = explicitKey;
    renderSkillDescription();
  }
  if (!(await requireSkillApi())) return;

  const sk = state.skills.find((s) => s.key === skillKey);
  const confirmMsg = `将使用 ${state.settings.llm_model} 运行「${sk?.name || skillKey}」，发送所选 ${pages.length} 集字幕。${modelPrivacy(state.settings)}继续吗？`;
  if (!confirm(confirmMsg)) return;

  state.analyzing = true;
  const controls = [$("btnRunSkill"), $("skillCourseSelect"), $("skillSelect")];
  for (const el of controls) el.disabled = true;
  notice("skillFeedback", `正在准备 ${pages.length} 集字幕…`);
  let timer = null;
  const poll = async () => {
    try {
      const { detail } = await api(`/api/courses/${course.id}/analysis-status`);
      if (timer && detail) notice("skillFeedback", detail);
    } catch {
      /* 忽略进度轮询抖动 */
    }
    if (timer) timer = setTimeout(poll, 1500);
  };
  timer = setTimeout(poll, 600);
  try {
    const { report } = await post(`/api/courses/${course.id}/run-skill`, {
      skill_key: skillKey,
      pages,
      user_context: $("skillUserContext").value.trim(),
      model_revision: state.settings.model_revision,
    });
    clearTimeout(timer);
    timer = null;
    notice("skillFeedback", `分析完成 · ${report.model_name} · 共请求 ${report.request_count} 次`);
    showToast(`「${report.skill_name}」分析完成`);
    await loadSkillReports(course.id, report.id);
  } catch (err) {
    notice("skillFeedback", "分析未完成。" + err.message, "error");
    showToast(err.message);
  } finally {
    clearTimeout(timer);
    timer = null;
    state.analyzing = false;
    for (const el of controls) el.disabled = false;
  }
}

async function importSkillFiles(fileList, targetKey = "") {
  const files = Array.from(fileList || []);
  if (!files.length) return;
  const fd = new FormData();
  for (const file of files) fd.append("files", file);
  if (targetKey) fd.set("target_key", targetKey);
  const res = await post("/api/skills/import", fd);
  await loadSkills(res.skill.key);
  showToast((res.mode === "updated" ? "已覆盖更新 Skill：" : "已导入新 Skill：") + res.skill.name);
}

function bindSkills() {
  $("skillCourseSelect").addEventListener("change", () => {
    notice("skillFeedback", "");
    renderSkillCourseState();
  });
  $("skillSelect").addEventListener("change", renderSkillDescription);
  $("skillEpisodeList").addEventListener("change", updateSkillCoverageStats);
  $("btnSkillSelectAll").onclick = () => {
    const ready = _readyEpisodes(selectedSkillCourse());
    renderSkillEpisodes(ready.map((ep) => ep.page));
  };
  $("btnSkillSample").onclick = () => {
    const ready = _readyEpisodes(selectedSkillCourse());
    renderSkillEpisodes(_samplePages(ready));
  };
  $("btnSkillClearPages").onclick = () => {
    for (const el of document.querySelectorAll(".skill-ep-check")) el.checked = false;
    updateSkillCoverageStats();
  };
  action("btnRunSkill", () => runSelectedSkill());

  $("btnImportSkillFiles").onclick = () => {
    $("skillImportFile").value = "";
    $("skillImportFile").click();
  };
  $("skillImportFile").addEventListener("change", async (e) => {
    try {
      await importSkillFiles(e.target.files);
    } catch (err) {
      showToast(err.message);
    } finally {
      e.target.value = "";
    }
  });

  action("btnSyncRepoSkills", async () => {
    const { skills } = await post("/api/skills/sync-repo");
    state.skills = skills;
    renderSkillsList();
    showToast("已同步仓库 skills/ 目录");
  });

  action("btnCreateSkill", async () => {
    const name = $("newSkillName").value.trim();
    const description = $("newSkillDesc").value.trim();
    const prompt_template = $("newSkillPrompt").value.trim();
    if (!name || !prompt_template) return showToast("请填写 Skill 名称与提示词内容");
    const { skill } = await post("/api/skills", { name, description, prompt_template });
    $("newSkillName").value = $("newSkillDesc").value = $("newSkillPrompt").value = "";
    $("newSkillPanel").open = false;
    await loadSkills(skill.key);
    showToast("已创建 Skill：" + skill.name);
  });

  $("skillsEditorList").addEventListener("change", async (e) => {
    const targetKey = e.target.dataset.skillOverwrite;
    if (!targetKey || !e.target.files?.length) return;
    try {
      await importSkillFiles(e.target.files, targetKey);
    } catch (err) {
      showToast(err.message);
    } finally {
      e.target.value = "";
    }
  });

  $("skillsEditorList").addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const { skillPick, skillRun, skillSave, skillReset, skillDelete } = btn.dataset;
    try {
      if (skillPick) {
        $("skillSelect").value = skillPick;
        renderSkillDescription();
        showToast("已选用：" + (state.skills.find((s) => s.key === skillPick)?.name || skillPick));
      } else if (skillRun) {
        await runSelectedSkill(skillRun);
      } else if (skillSave) {
        const name = $("skillName_" + skillSave).value.trim();
        const description = $("skillDesc_" + skillSave).value.trim();
        const prompt_template = $("skillPrompt_" + skillSave).value.trim();
        if (!prompt_template) return showToast("提示词内容不能为空");
        const res = await api("/api/skills/" + encodeURIComponent(skillSave), {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name, description, prompt_template }),
        });
        await loadSkills(res.skill.key);
        showToast("已保存：" + res.skill.name);
      } else if (skillReset) {
        if (!confirm("确认恢复为仓库/系统初始提示词？当前手动修改将被覆盖。")) return;
        const res = await post(`/api/skills/${encodeURIComponent(skillReset)}/reset`);
        await loadSkills(res.skill.key);
        showToast("已恢复预设：" + res.skill.name);
      } else if (skillDelete) {
        if (!confirm("确认删除该自定义 Skill？")) return;
        await api(`/api/skills/${encodeURIComponent(skillDelete)}`, { method: "DELETE" });
        await loadSkills();
        showToast("已删除自定义 Skill");
      }
    } catch (err) {
      showToast(err.message);
    }
  });

  $("skillReportsList").addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const { reportView, reportDelete } = btn.dataset;
    try {
      if (reportView) {
        const hit = state.skillReports.find((r) => r.id === Number(reportView));
        if (hit) {
          renderSkillReport(hit);
          renderSkillReportsList();
        }
      } else if (reportDelete) {
        if (!confirm("确认删除这条分析报告？")) return;
        await api(`/api/skill-reports/${Number(reportDelete)}`, { method: "DELETE" });
        await loadSkillReports(selectedSkillCourse()?.id || null);
        showToast("报告已删除");
      }
    } catch (err) {
      showToast(err.message);
    }
  });

  action("btnCopySkillReport", async () => {
    const report = state.currentSkillReport;
    if (!report) return;
    try {
      await navigator.clipboard.writeText(report.output_markdown);
      showToast("已复制 Markdown 报告。");
    } catch {
      showToast("无法写入剪贴板，请直接导出 .md 文件。");
    }
  });

  action("btnDownloadSkillReport", () => {
    const report = state.currentSkillReport;
    if (!report) return;
    const fname = `${report.bvid || "course"}_${report.skill_key}.md`;
    saveBlob(new Blob([report.output_markdown + "\n"], { type: "text/markdown;charset=utf-8" }), fname);
  });
}
