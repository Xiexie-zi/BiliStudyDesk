"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  courses: [],
  batches: [],
  skills: [],
  skillReports: [],
  currentSkillReport: null,
  pollTimer: null,
  pendingCourses: new Map(),
  pageHints: new Map(),
  skillRequest: 0,
  settings: null,
  modelDirty: false,
  analyzing: false,
  tab: "home",
  queueFilter: "all",
  queueOpen: new Set(),
  queueClosed: new Set(),
};

const STATUS_LABEL = {
  ready: "待运行",
  awaiting_analysis: "文本就绪 · 待分析",
  queued: "排队中",
  running: "运行中",
  fetching: "检查字幕中",
  downloading_audio: "下载音频中",
  loading_model: "加载 Whisper 模型中",
  transcribing: "本地转写中",
  analyzing: "生成笔记中",
  done: "已完成",
  no_subtitle: "无字幕待决定",
  needs_login: "需登录态",
  paused_rate_limit: "风控已暂停",
  cancelling: "正在取消",
  cancelled: "已取消",
  partial: "部分完成",
  completed: "全部完成",
  failed: "失败",
};

function labelStatus(st) {
  return STATUS_LABEL[st] || st || "未知";
}

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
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
      button.removeAttribute("aria-busy");
    }
  });
}

function updateOptions(select, html, preferred = select.value) {
  if (select.innerHTML !== html) select.innerHTML = html;
  if (Array.from(select.options).some((o) => o.value === String(preferred))) select.value = preferred;
}

const displayName = (course) => {
  if (!course) return "未命名课程";
  if (course.title && course.title !== course.bvid) return course.title;
  const ep = (course.episodes || []).find((e) => e.title && e.title !== "P" + e.page);
  return ep?.title || course.bvid || course.source_url;
};

const episodeLabel = (page, title) => "P" + page + (title && title !== "P" + page ? " · " + esc(title) : "");

const pageLabels = {
  home: ["开始处理", "按分集整理字幕、生成带时间戳简要笔记，点击时间戳回看原片。"],
  inbox: ["视频库", "查找已经保存的视频，选择分集或打开已有字幕。"],
  batches: ["选集与导入", "按需选择不同视频的分集，每批最多 30 集。"],
  queue: ["任务队列", "任务在本机依次执行，关闭浏览器后仍会继续。"],
  results: ["字幕与笔记", "左侧搜索原始字幕，右侧查看带时间戳的简要笔记，也可跳转到 Skill 分析深挖。"],
  skills: ["Skill 分析", "用仓库内置或自己导入的 Skill 评估课程质量、勘误排雷、整理精读笔记。"],
  settings: ["模型与设置", "选择笔记与 Skill 分析模型，管理 B 站会话与本机转写。"],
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
  document.querySelectorAll("#navTabs .tab").forEach((b) => {
    const selected = b.dataset.tab === name;
    b.classList.toggle("active", selected);
    if (selected) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + name));
  if (name === "results") {
    if (!updateHash && history.state?.results) state.resultTarget = history.state.results;
    refreshResults();
  }
  if (name === "skills" && typeof syncSkillCourseSelection === "function") syncSkillCourseSelection();
  if (name === "settings") showPrefs(state.prefTab || "ai");
  if (previous !== name) window.scrollTo(0, 0);
}

document.querySelectorAll("#navTabs .tab").forEach((btn) =>
  btn.addEventListener("click", () => showTab(btn.dataset.tab))
);
window.addEventListener("hashchange", () => showTab(location.hash.slice(1), false));
window.addEventListener("beforeunload", (e) => {
  if (state.modelDirty) {
    e.preventDefault();
    e.returnValue = true;
  }
});

async function loadHealth() {
  try {
    const h = await api("/api/health");
    state.legacy = !h.skills_workbench;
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

function _tsToSeconds(ts) {
  const parts = String(ts).split(":").map(Number);
  if (parts.some(Number.isNaN)) return 0;
  if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
  if (parts.length === 2) return parts[0] * 60 + parts[1];
  return parts[0] || 0;
}

function _formatInlineMarkdown(raw, bvid, fallbackPage) {
  const codeTokens = [];
  let text = esc(raw).replace(/`([^`\n]+)`/g, (_, code) => {
    const idx = codeTokens.length;
    codeTokens.push(`<code>${code}</code>`);
    return `\u0000C${idx}\u0000`;
  });
  text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, label, url) => {
    return `<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });
  const canJump = Boolean(bvid && /^BV[0-9A-Za-z]{10}$/.test(bvid) && bvid !== DEMO_BVID);
  text = text.replace(/\[P(\d+)\s+(\d{1,2}:\d{2}(?::\d{2})?)\]/gi, (_, page, ts) => {
    if (!canJump) return `<code class="ts-tag">[P${page} ${ts}]</code>`;
    const href = `https://www.bilibili.com/video/${esc(bvid)}?p=${Number(page)}&t=${_tsToSeconds(ts)}`;
    return `<a class="ts-link" href="${href}" target="_blank" rel="noopener noreferrer">[P${page} ${ts}]</a>`;
  });
  if (fallbackPage) {
    text = text.replace(/\[(\d{1,2}:\d{2}(?::\d{2})?)\]/g, (_, ts) => {
      if (!canJump) return `<code class="ts-tag">[${ts}]</code>`;
      const href = `https://www.bilibili.com/video/${esc(bvid)}?p=${Number(fallbackPage)}&t=${_tsToSeconds(ts)}`;
      return `<a class="ts-link" href="${href}" target="_blank" rel="noopener noreferrer">[${ts}]</a>`;
    });
  }
  text = text.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  return text.replace(/\u0000C(\d+)\u0000/g, (_, idx) => codeTokens[Number(idx)] || "");
}

function renderMarkdown(md, bvid = "", fallbackPage = null) {
  const normalized = String(md ?? "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const blocks = [];
  const withPlaceholders = normalized.replace(/```([^\n]*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const idx = blocks.length;
    blocks.push(`<pre><code${lang ? ` data-lang="${esc(lang.trim())}"` : ""}>${esc(code)}</code></pre>`);
    return `\n\u0000B${idx}\u0000\n`;
  });

  const lines = withPlaceholders.split("\n");
  const out = [];
  let i = 0;
  const inline = (s) => _formatInlineMarkdown(s, bvid, fallbackPage);
  const splitRow = (line) => {
    let s = line.trim();
    if (s.startsWith("|")) s = s.slice(1);
    if (s.endsWith("|")) s = s.slice(0, -1);
    return s.split("|").map((c) => c.trim());
  };
  const isAlignRow = (line) => /^\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?$/.test(line.trim());

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();
    if (!trimmed) {
      i++;
      continue;
    }
    const blockHit = trimmed.match(/^\u0000B(\d+)\u0000$/);
    if (blockHit) {
      out.push(blocks[Number(blockHit[1])] || "");
      i++;
      continue;
    }
    if (/^(-{3,}|\*{3,})$/.test(trimmed)) {
      out.push("<hr />");
      i++;
      continue;
    }
    const heading = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (heading) {
      const level = heading[1].length;
      out.push(`<h${level}>${inline(heading[2])}</h${level}>`);
      i++;
      continue;
    }
    if (trimmed.startsWith(">")) {
      const quoteLines = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        quoteLines.push(inline(lines[i].trim().replace(/^>\s?/, "")));
        i++;
      }
      out.push(`<blockquote>${quoteLines.join("<br />")}</blockquote>`);
      continue;
    }
    if (trimmed.includes("|") && i + 1 < lines.length && isAlignRow(lines[i + 1])) {
      const headers = splitRow(trimmed);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim().includes("|") && lines[i].trim()) {
        rows.push(splitRow(lines[i]));
        i++;
      }
      const thead = `<thead><tr>${headers.map((h) => `<th>${inline(h)}</th>`).join("")}</tr></thead>`;
      const tbody = rows.length
        ? `<tbody>${rows.map((r) => `<tr>${headers.map((_, c) => `<td>${inline(r[c] || "")}</td>`).join("")}</tr>`).join("")}</tbody>`
        : "";
      out.push(`<div class="md-table-wrap"><table>${thead}${tbody}</table></div>`);
      continue;
    }
    if (/^[-*+]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
        items.push(`<li>${inline(lines[i].trim().replace(/^[-*+]\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ul>${items.join("")}</ul>`);
      continue;
    }
    if (/^\d+\.\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(`<li>${inline(lines[i].trim().replace(/^\d+\.\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ol>${items.join("")}</ol>`);
      continue;
    }
    const para = [];
    while (i < lines.length) {
      const t = lines[i].trim();
      if (!t || /^(#{1,4}\s|>|[-*+]\s|\d+\.\s|-{3,}|\*{3,}|\u0000B\d+\u0000$)/.test(t)) break;
      if (t.includes("|") && i + 1 < lines.length && isAlignRow(lines[i + 1])) break;
      para.push(inline(t));
      i++;
    }
    out.push(`<p>${para.join("<br />")}</p>`);
  }
  return out.join("");
}
