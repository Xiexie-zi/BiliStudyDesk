# 参与开发

感谢你有兴趣参与 **BiliStudyDesk** 的开发与完善！建议先用首页内置示例走一遍流程定位问题；提交 [Issue](https://github.com/Xiexie-zi/BiliStudyDesk/issues/new/choose) 时请写明操作步骤、预期结果、实际结果和版本环境。涉及密钥或安全隐患的问题请走 [私密安全报告](SECURITY.md)。

---

## 项目结构

仓库采用**后端三层架构（`api` / `services` / `core`）+ 零构建原生前端 + 可插拔 `skills/` 目录**；本机运行时产生的 `data/` 与 `.venv/` 均已加入 `.gitignore`，不会进入版本控制。

```text
BiliStudyDesk/
├── app/
│   ├── __main__.py                 # 本机单实例启动入口（端口探测、文件锁、优雅退出）
│   ├── main.py                     # FastAPI 应用装配、安全中间件（Host/CSRF/CSP）与静态托管
│   ├── api/                        # HTTP 路由层（参数校验、权限/并发锁检查、状态码映射）
│   │   ├── deps.py                 # WorkbenchRuntime 运行时容器与课程互斥锁
│   │   ├── courses.py              # 链接预览、收件箱、快捷处理、字幕/音频导入与转写
│   │   ├── batches.py              # 批次队列调度、恢复、取消、重试与整批 ZIP 导出
│   │   ├── skills.py               # Skill CRUD、.md/.txt 导入、仓库同步与 Markdown 报告运行
│   │   └── settings.py             # 健康检查、进程级站点授权开关、模型配置与调用记录
│   ├── services/                   # 业务编排层（不直接依赖 HTTP 框架对象）
│   │   ├── quick_start.py          # 链接解析、分集范围展开与去重
│   │   ├── batch_runner.py         # 字幕采集/缓存复用/Whisper 转写编排与断点恢复
│   │   ├── task_manager.py         # 单工作线程 FIFO 队列与超时看门狗
│   │   ├── episode_notes.py        # 逐集带时间戳简要笔记（概览 + 要点定位 + ZIP 打包）
│   │   └── skill_runner.py         # 通用 Markdown Skill 引擎、YAML 解析与超长文本分段汇总
│   ├── core/                       # 底层能力与外部适配器
│   │   ├── config.py               # AppPaths（支持 BILISTUDY_HOME）、AppSettings 与凭据脱敏
│   │   ├── db.py                   # SQLite WAL 连接、Schema 初始化与向后兼容迁移
│   │   ├── parsers.py              # BV 号 / 视频链接 / 分享文本解析
│   │   ├── bilibili_adapter.py     # yt-dlp 封装、弹幕过滤与默认关闭的站点访问门禁
│   │   ├── transcriber.py          # 多格式字幕解析与 SubprocessWhisperTranscriber
│   │   ├── whisper_worker.py       # 独立子进程 faster-whisper 推理脚本
│   │   ├── llm_client.py           # 多协议 HTTP 模型请求与响应解析
│   │   ├── model_protocols.py      # OpenAI/Anthropic/Gemini/Ollama/LM Studio 协议转换
│   │   └── local_notes.py          # 可选本机 Qwen2.5-1.5B-Instruct 子进程推理
│   └── static/                     # 零构建前端工作台（严格 CSP，无内联脚本）
│       ├── index.html              # 主页面骨架与标签页视图
│       ├── styles.css              # 全局样式与 Markdown 报告排版
│       ├── core.js                 # 状态管理、API 请求、路由与安全 renderMarkdown()
│       ├── home.js                 # 「开始处理」表单与最近任务
│       ├── batches.js              # 「视频库」「选集与导入」「任务队列」
│       ├── results.js              # 「字幕与笔记」左右对照检索、简要笔记与来源展示
│       ├── skills.js               # 「Skill 分析」运行、历史报告与文件导入管理
│       ├── models.js               # 「模型与设置」多协议配置、收藏夹与调用记录
│       ├── icons.js / main.js      # 内嵌 SVG 图标与全局事件委托初始化
│       └── providers.json / mark.svg
├── skills/                         # 仓库内置可复用 Skill（启动自动同步到「Skill 分析」）
│   ├── README.md                   # Skill 目录说明与外部 Agent 挂载方式
│   └── course-quality-evaluator/   # 科学选课评估与勘误 Skill（SKILL.md + references/rubric.md）
├── docs/                           # architecture.md / usage.md / models.md / README.en.md
├── examples/                       # 零配置体验用原创字幕示例（queue.txt）
├── scripts/                        # 首次启动环境与依赖检查脚本（prepare_env.py）
├── tests/                          # pytest 自动化测试套件（全离线模拟，无真实站点/付费请求）
├── 启动工作台.cmd / 停止工作台.cmd / 创建桌面快捷方式.cmd
└── pyproject.toml                  # Python 依赖与包配置
```

---

## 代码入口与分层职责

更详细的数据流与边界设计见 [架构说明](docs/architecture.md)。

| 层级 | 位置 | 职责边界 |
| :--- | :--- | :--- |
| **入口与装配** | `app/__main__.py`, `app/main.py` | 本机单实例启动、FastAPI 装配、安全中间件与路由挂载 |
| **API 路由层** | `app/api/` | 处理 HTTP 请求、参数校验与异常映射，调用 `services/` 执行业务 |
| **业务服务层** | `app/services/` | 任务队列、逐集简要笔记、Skill 加载与执行等核心流程编排 |
| **核心底层层** | `app/core/` | SQLite 持久化、配置脱敏、解析器、站点边界、Whisper 与模型协议 |
| **前端工作台** | `app/static/` | 无打包构建步骤，严禁引入外部 CDN 或内联 `onclick` / `<script>` |
| **内置 Skill** | `skills/` | 遵循 `skills/<name>/SKILL.md` 规范，启动时自动同步到工作台 |

---

## 常见贡献与扩展方式

- **贡献新的内置 Skill**：在 `skills/<skill-name>/` 下添加 `SKILL.md`（带 `name` / `description` YAML frontmatter）和可选 `references/*.md`。`skill_runner.py` 会在启动时自动扫描并内联同目录下的本地引用文档；请在 `tests/test_skills.py` 补充加载与执行验证。
- **扩展后端功能**：遵循 `api -> services -> core` 单向依赖。新增路由放进 `app/api/` 对应子模块，业务状态流转放进 `app/services/`，数据库表或字段变更必须写入 `app/core/db.py` 的 `_migrate_columns()` 保证老库平滑升级。
- **修改前端页面**：所有 JS 文件需通过 `node --check` 检查，动态渲染的文本与 Markdown 必须经 `esc()` 转义后再插入 DOM，保持严格 CSP 兼容。

---

## 本地开发与验证

在仓库根目录用 Python 3.11–3.13 创建虚拟环境。Windows PowerShell 执行 `.venv\Scripts\Activate.ps1`（CMD 为 `.venv\Scripts\activate`），Linux 执行 `source .venv/bin/activate` 后运行：

```sh
python -m pip install -e ".[dev]"
python -m pip check
python -m pytest -q
python -m app --no-browser
```

- 测试以临时目录隔离数据库，使用模拟的字幕、模型、采集器以及本机回环 HTTP 服务。无需 B 站会话、平台访问许可、模型密钥或模型权重，**严禁让测试联系真实站点或付费接口**。
- 修改前端 JS 后，请对 `app/static/*.js` 运行 `node --check`，并在浏览器走一遍示例导入、检索、Skill 跳转和 ZIP 下载。
- 本地调试运行时建议设置环境变量 `BILISTUDY_HOME` 指向独立临时目录，避免与个人日常 `data/` 数据混淆。

---

## 拉取请求与安全底线

- **小步提交**：一次聚焦解决一个问题，写清复现与测试方式；修复缺陷时补充对应的回归测试。
- **合规边界**：保持默认本地使用、站点权限仅在当前进程生效以及遇限制/验证码时停止。请勿提交任何规避登录、付费、验证码或风控的功能。
- **隐私与密钥保护**：数据库迁移需向后兼容；避免将 API Key、Cookie 或本地路径写入异常、响应、日志和导出内容。提交前务必检查 `git diff --cached`。
- **许可声明**：只贡献你有权按 [MIT](LICENSE) 发布的代码和素材；新增依赖时核对许可证、说明用途并同步更新 [第三方声明](THIRD_PARTY_NOTICES.md)。
