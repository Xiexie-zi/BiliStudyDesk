# BiliStudyDesk 架构说明

[返回首页](../README.md) · [参与开发](../CONTRIBUTING.md)

BiliStudyDesk 是一个**本地单人使用的桌面级 Web 工作台**：后端采用 **FastAPI + SQLite + 独立子进程** 的三层结构，前端采用 **零构建原生 HTML/CSS/JS**，不依赖打包工具或外部 CDN。

---

## 1. 总体分层架构

```mermaid
flowchart LR
  UI["前端工作台 app/static/\nindex.html + core / home / batches / results / skills / models / main.js"]
  MAIN["装配与安全边界\napp/__main__.py · app/main.py"]
  API["API 路由层 app/api/\ncourses · batches · skills · settings · deps"]
  SVC["业务服务层 app/services/\nquick_start · batch_runner · task_manager\nepisode_notes · skill_runner"]
  CORE["核心与适配器 app/core/\nconfig · db · parsers · bilibili_adapter\ntranscriber · whisper_worker · llm_client · model_protocols · local_notes"]
  REPO["仓库内置 Skills\nskills/*/SKILL.md (+ references/*.md)"]
  DATA[("本地数据目录 data/\napp.db · transcripts/ · audio/")]

  UI --> MAIN --> API --> SVC --> CORE --> DATA
  REPO --> SVC
```

---

## 2. 目录与模块职责

### 启动与装配层（`app/`）

| 文件 | 职责 |
| :--- | :--- |
| `app/__main__.py` | 命令行与 Windows `.cmd` 入口；文件锁单实例检测、自动选端口（默认 `8766`）、打开浏览器、优雅退出 |
| `app/main.py` | `create_app()` 工厂；挂载 `TrustedHostMiddleware`、CSRF Origin/Sec-Fetch-Site 校验、CSP 响应头、静态资源缓存版本号及分域路由 |

### API 路由层（`app/api/`）

| 文件 | 职责 |
| :--- | :--- |
| `app/api/deps.py` | `WorkbenchRuntime`：集中持有 `AppPaths`、`Database`、站点适配器、`BatchTaskManager` 与课程级并发互斥锁 |
| `app/api/courses.py` | 链接预览、收件箱、目录解析、快捷启动（`/api/quick-start`）、单集字幕/音频导入与转写 |
| `app/api/batches.py` | 批次创建、排队运行、恢复、取消、单集重试、删除清理与整批 ZIP 下载 |
| `app/api/skills.py` | Skill 列表、新建/编辑/恢复/删除、多文件 `.md/.txt` 导入、仓库同步、按课程/分集运行 Markdown Skill 与历史报告管理 |
| `app/api/settings.py` | 健康检查、站点采集权限开关（进程内存态）、模型配置测试/列模型/收藏夹与调用记录 |

### 业务服务层（`app/services/`）

| 文件 | 职责 |
| :--- | :--- |
| `app/services/quick_start.py` | 链接解析预览、分集范围表达式展开（`2-5, 8`）与去重 |
| `app/services/batch_runner.py` | 批次校验、缓存复用、站点获取与转写编排、限流暂停与启动恢复 |
| `app/services/task_manager.py` | 单工作线程 FIFO 队列调度、取消超时看门狗与异常兜底 |
| `app/services/episode_notes.py` | 逐集带时间戳简要笔记生成（`summary` + `points`）、要点原文定位与整批 ZIP 打包 |
| `app/services/skill_runner.py` | 仓库 `skills/*/SKILL.md` 自动发现与参考文件内联、多文件解析、通用 Markdown Skill 执行引擎（单次直跑与超长文本分段汇总）及报告存储 |

### 核心底层层（`app/core/`）

| 文件 | 职责 |
| :--- | :--- |
| `app/core/config.py` | `AppPaths`（支持 `BILISTUDY_HOME`）、`AppSettings`（`model_revision` 计算）与敏感凭据脱敏 `redact_secrets` |
| `app/core/db.py` | SQLite WAL 模式连接、Schema 初始化、向后兼容列迁移与调用耗时日志 |
| `app/core/parsers.py` | B 站链接 / BV 号 / 分享文本正则解析 |
| `app/core/bilibili_adapter.py` | `yt-dlp` 封装、字幕轨过滤（排除弹幕）、默认关闭的站点访问门禁 |
| `app/core/transcriber.py` / `whisper_worker.py` | 字幕格式解析（SRT/VTT/BCC/JSON/JSON3/TXT）与独立子进程 `faster-whisper` 音频转写 |
| `app/core/llm_client.py` / `model_protocols.py` / `local_notes.py` | 多协议 HTTP 模型适配（OpenAI Chat/Responses、Anthropic、Gemini、Ollama、LM Studio）及可选本机 Qwen2.5 子进程 |

### 前端页面层（`app/static/`）

无打包构建步骤，全部静态文件经 `index.html` 顺序加载，严格遵守无内联脚本 CSP：

- `core.js`：全局状态、请求封装、Tab 路由与零依赖 XSS 安全的 `renderMarkdown()`（含 `[P集数 MM:SS]` 原片跳转链接自动识别）
- `home.js` / `batches.js`：首页快捷处理、视频库、选集与导入、任务队列轮询
- `results.js`：左右分栏对照（原文全文检索 + 带时间戳简要笔记 + 来源与提示词预览 + 「用 Skill 深挖」跳转）
- `skills.js`：独立一级菜单「Skill 分析」（课程/分集勾选与抽样、补充说明、Markdown 报告渲染与导出、历史报告、`.md/.txt` 文件导入与在线编辑）
- `models.js` / `icons.js` / `main.js`：模型配置面板、内嵌 SVG 图标、全局事件委托与启动引导

---

## 3. 两条核心处理链路

1. **字幕获取与简要笔记链路**  
   输入链接或本地字幕 → 复用已有 `data/transcripts/<BVID>/p<N>.json` 或在授权下读取字幕 / 本机 Whisper 转写 → 若勾选简要笔记，按分片提取「一句话核心概览 + `[MM:SS]` 知识点列表」存入 `episode_notes` 表 → 在「字幕与笔记」左右对照阅读或打包 ZIP 导出。
2. **Skill 深度分析链路**  
   启动时自动同步仓库 `skills/*/SKILL.md`（及同目录 `references/*.md`）到 `skills` 表；用户也可直接上传 `.md`/`.txt` 文件或在线新建 → 在「Skill 分析」选定课程与全集/抽样分集并运行 → `skill_runner` 按 `28,000` 字阈值自动选择单次送入或分段提炼汇总 → 自由格式 Markdown 报告存入 `skill_reports` 表并在前端渲染（支持点击时间戳直接回看原片）。

---

## 4. 安全与隐私不变量

- **站点访问默认关闭**：权限确认仅保存在当前进程内存，服务重启立即归零。
- **仅限本地可信单机**：绑定 `127.0.0.1`，校验 `Host`、`Origin` 与 `Sec-Fetch-Site` 防止跨站页面代发请求。
- **最小发送原则 & 脱敏**：模型请求仅附带课程标题与字幕片段，不携带本地 Cookie 或文件路径；异常、任务记录与报告落盘前均经过 `redact_secrets` 脱敏。
