# BiliStudyDesk · 分集字幕与学习笔记

[![CI](https://github.com/Xiexie-zi/BiliStudyDesk/actions/workflows/ci.yml/badge.svg)](https://github.com/Xiexie-zi/BiliStudyDesk/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Xiexie-zi/BiliStudyDesk?color=0f766e)](https://github.com/Xiexie-zi/BiliStudyDesk/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-08796c)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776ab?logo=python&logoColor=white)](pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](pyproject.toml)
[![Pydantic](https://img.shields.io/badge/Pydantic-v2-e92063?logo=pydantic&logoColor=white)](pyproject.toml)
[![SQLite](https://img.shields.io/badge/SQLite-WAL-003b57?logo=sqlite&logoColor=white)](docs/architecture.md)
[![faster-whisper](https://img.shields.io/badge/faster--whisper-1.2%2B-4a5568)](docs/models.md)
[![yt-dlp](https://img.shields.io/badge/yt--dlp-2026.6%2B-d93025)](pyproject.toml)
[![Vanilla JS](https://img.shields.io/badge/Frontend-Vanilla%20JS-f7df1e?logo=javascript&logoColor=000)](docs/architecture.md)
[![LLM APIs](https://img.shields.io/badge/LLM-OpenAI%20%7C%20Claude%20%7C%20Gemini%20%7C%20Ollama-6366f1)](docs/models.md)
[![Agent Skills](https://img.shields.io/badge/Agent%20Skills-SKILL.md-0f766e)](skills/README.md)

看长视频学东西，很多时候最缺的不是“再来一个千篇一律的 AI 总结”，而是一份**按分集收齐、带时间戳、能随时搜关键词并跳回原片核对**的干净字幕底稿。

BiliStudyDesk 是一个本地优先的分集字幕与学习笔记工作台。它会先帮你把多集课程的带时间戳字幕整理妥当——**已有字幕就跳过 Whisper**，纯整理文字无需配置任何模型或 API 密钥；你可以把导出的干净底稿直接喂给**自己常用的或自己编写的 Skill** 深度加工，也可以按需在工作台里补做内置 AI 笔记。

[解决什么痛点](#为什么做这个工具能用来做什么) · [搭配自己的 Skill](#强烈推荐导出字幕搭配自己的-skill-使用) · [内置 Skill](skills/README.md) · [快速开始](#快速开始) · [日常怎么用](#日常怎么用) · [架构说明](docs/architecture.md) · [权限与隐私](#权限与隐私) · [使用与隐私](docs/usage.md) · [模型与转写](docs/models.md) · [参与开发](CONTRIBUTING.md) · [English](docs/README.en.md)

![用本机 Qwen 整理原创示例，左侧为可搜索的原始字幕，右侧为总结、带时间戳的要点和精炼正文](docs/workbench.png)

*图中是用[四行原创字幕](examples/queue.txt)和本机 Qwen 生成的结果。左侧可搜索原文，右侧要点点击即可定位到对应句子；真实视频还会附带跳转原片时间点的链接。*

## 为什么做这个工具？能用来做什么

如果你经常在 B 站看几十集甚至上百集的系统课，下面这些瞬间大概率很熟悉：

- **课程质量鱼龙混杂，选课试错成本太高**：一个几十集的系列课到底讲得深不深、废话多不多、结构顺不顺，不硬着头皮整体看一遍根本没法判断，经常看到一半才发现踩雷，时间已经搭进去了。
- **课里藏着口误、过时用法或知识错误，初学者很难察觉**：作为正在学这门课的人，很多时候根本分不清哪句是笔误口误、哪个写法早就过时、哪块逻辑其实有问题，照单全收反倒把错的记牢了；如果把字幕底稿交给 AI 过一遍，就能提前帮你做一层交叉校验和排错。
- **看的时候觉得懂了，过两周全忘光**：想回查某个概念或踩坑提示是在第几集第几分钟讲的，只能一集一集拖进度条盲翻。
- **一集集手动弄太折腾**：零散找字幕、转格式、合并时间戳非常磨人，或者明明已有字幕却每次都傻傻重跑语音转写。
- **通用 AI 总结看着漂亮，一核对就发虚，模板还不合胃口**：很多总结只给一段笼统大白话，省略前提和限制，也没法一键跳回原文确认原话；不同学科和复习习惯想要的笔记结构完全不一样，一套提示词很难好用。

BiliStudyDesk 想做的事情很实在——**先把“素材底座”稳稳搭好，再帮你低成本看清一门课、校验内容并按自己的方式消化它**：

- **批量收齐干净字幕底稿**：单批最多处理 **30 集**，支持跨视频选集、单集重试、复用已保存的字幕缓存。优先用已有文本或授权范围内的字幕轨，确实只有音频时再按需调用本机 Whisper 转写。
- **课前质量初筛 + AI 交叉勘误**：不用先把几十小时视频硬刷完，导出多集字幕就能让 AI（或你自己的 Skill）先评估讲解结构、信息密度和前置要求，同时把疑似过时、前后矛盾或可疑的表述标出来，帮你避开“学了半天发现是错的/过时的”坑。
- **全文检索 + 回到原文与原片核对**：左右分栏对照阅读，原文区支持关键词搜索和上下跳转；AI 标出存疑点或要点后，真实课程的时间戳链接能直接跳回对应分集的时间点核实原话、代码或画面。
- **一键打包导出，接入你自己的工作流**：支持单集导出带 `[MM:SS]` 时间戳的 TXT / Markdown，也支持一键**下载整批 ZIP**（含每集的 `.txt`、生成成功的 `.md` 和一份 `目录.txt`）。
- **本地优先，原文与笔记解耦**：纯整理字幕不联网也不花钱；原文与笔记分开保存，就算后续某个模型请求失败，整理好的字幕依然完好，随时可以导出或重试。

## 强烈推荐：导出字幕，搭配自己的 Skill 使用

说句实在话：**工作台自带的 AI 总结提示词比较通用、偏模板化，真要拿来做深度学习笔记，其实并不算好用。** 不同学科、不同基础、不同复习习惯，对笔记的要求差别很大——与其迁就一套固定提示词，更推荐把 BiliStudyDesk 当成**“字幕采集与清洗前置站”**：

1. **第一步：用 BiliStudyDesk 稳稳拿到干净底稿**  
   处理模式保持默认的 **「仅字幕」** 就好。把课程按批导入或整理完成后，在 **「字幕与笔记」** 页点 **TXT** 导出单集，或点 **下载整批 ZIP** 打包整批课程。导出的每集 `.txt` 都是干净的 `[00:08] 字幕内容` 格式，还附带一份汇总各集状态的 `目录.txt`——去掉了冗余标签，既省 Token，又保留了可溯源的时间戳。
2. **第二步：交给仓库内置 Skill 或你自己的 Skill 深度整理**  
   把导出的 `.txt` 或解压后的整批文件夹丢进你顺手的工具（比如 **Claude Code、Cursor、Codex、Antigravity** 等支持自定义 Skill 的 AI Agent，或者 **Obsidian / NotebookLM**）：
   - **直接开箱即用（项目已内置）**：仓库的 [`skills/`](skills/README.md) 目录里已经为你准备好了 [**课程质量与适配度评估 Skill**](skills/course-quality-evaluator/SKILL.md)（完整量表见 [rubric.md](skills/course-quality-evaluator/references/rubric.md)）。它基于 Quality Matters、Merrill 首要教学原理、Biggs 建构性一致与认知负荷理论设计了 **100 分六维科学打分 + 准确性/结构底线封顶 + 学习者适配度独立诊断**，并按 `[高危错误 / 过时风险 / 口误存疑]` 做带 `[P集数 MM:SS]` 时间戳的勘误排查，拿来选课排雷非常趁手。
   - **也可以按自己习惯接着改或自写 Skill**：
     - **课程精读笔记 Skill**：保留关键 `[MM:SS]` 时间戳作为回看锚点，按你的章节习惯梳理前置条件、核心原理、易错点与适用边界。
     - **代码与实操课 Skill**：专门提取命令行、配置参数和“看屏幕/看代码”处的待核对清单，不脑补原话里没出现的参数。
     - **面试 / 复习刷题 Skill**：把整批字幕转成问答卡片（Q&A）、Anki 记忆卡或自测题清单，方便过几天复盘。
     - **跨集知识串联 Skill**：一次性把多集的 `.txt` 喂给长上下文模型，按概念重新组织跨分集脉络，而不是被原本的分集切碎。

如果你正准备自己写一个搭配用的 Skill，可以参考下面这个最小约束骨架（按你的学科继续往里加规则即可）：

```markdown
---
name: course-notes-from-transcript
description: 将 BiliStudyDesk 导出的带 [MM:SS] 时间戳字幕整理为结构化学习笔记并做基础勘误
---

输入是带 `[MM:SS]` 时间戳的口播字幕，请遵守以下原则：
1. 只依据字幕原文整理，不脑补说话人未提到的命令、结论或屏幕细节；遇到明显同音误识别，可结合上下文修正并用括号标注存疑。
2. 如果发现讲解中可能存在知识性错误、过时写法或前后矛盾，单独列在「存疑与勘误提示」中说明原因，不要直接替原讲师悄悄改写事实。
3. 每条核心结论、步骤、踩坑点或存疑处后保留对应 `[MM:SS]` 时间戳，方便我回看原片核对。
4. 去掉口头禅、寒暄和重复啰嗦，按「核心结论 / 前置知识 / 具体做法与例子 / 存疑与勘误提示 / 待回看屏幕核对」组织成我习惯的 Markdown 格式。
```

> 如果想直接在工作台内完成整理，现在也很顺手：
> - **逐集带时间戳简要笔记**：「字幕与笔记」页只生成极简的「一句话核心概览 + 按时间顺序排列的知识点要点」，并在页面上方标明来源与提示词（位于 [episode_notes.py](app/services/episode_notes.py)），不再输出冗长正文。
> - **独立一级菜单「Skill 分析」**：工作台已自动同步仓库 [`skills/`](skills/README.md) 下的 `course-quality-evaluator` 等预设，支持**直接导入 `.md` / `.txt` 提示词文件**（可多选同时导入 `SKILL.md` 和参考文档）、新建编辑、自由输出 Markdown 报告并自动把 `[P集数 MM:SS]` 转成原片跳转链接。如果你想用外部 Agent（如 Claude Code / Codex / Cursor）深度串联多门课，依然可以一键导出 TXT / ZIP 交给它们。

## 快速开始

### Windows 一键启动

1. 先确认本机装有 **Python 3.11–3.13（64 位）**，推荐 3.13。前往 [最新发布版](https://github.com/Xiexie-zi/BiliStudyDesk/releases/latest) 下载 **Source code (zip)** 并完整解压到一个可写目录。
2. 双击 **启动工作台.cmd**。首次运行会自动在项目目录内创建虚拟环境并联网安装依赖，随后在浏览器打开工作台（默认端口 `8766`，被占用时会自动顺延换端口）。
3. 建议先做一次 1 分钟零配置体验：保持 **本地字幕 → 仅字幕**，点 **填入示例字幕 → 导入字幕**。跳到结果页后，在左侧原文里搜一下“队列”，再试着点 **TXT** 或 **下载整批 ZIP**。这一步不需要 B 站登录、API 密钥或 Whisper。
4. 关闭浏览器标签页后，后台任务仍会继续运行。全部用完要退出服务时，双击 **停止工作台.cmd**。如需快捷入口，可运行 **创建桌面快捷方式.cmd**。

### 从源码运行

```sh
git clone https://github.com/Xiexie-zi/BiliStudyDesk.git
cd BiliStudyDesk
python -m venv .venv
```

Windows PowerShell 运行以下两行：

```powershell
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m app
```

Linux 下可使用 `python3` 创建虚拟环境，再从仓库根目录执行以下命令：

```sh
.venv/bin/python -m pip install -e .
.venv/bin/python -m app
```

命令行前台运行时按 `Ctrl+C` 退出；加上 `--no-browser` 参数可只打印访问地址不自动弹窗。程序仅限可信个人电脑单人使用，请勿将本机服务暴露到局域网或公网。

## 日常怎么用

| 手头有什么 | 怎么做 | 是否需要 Whisper |
| --- | --- | --- |
| SRT、VTT、BCC、JSON、JSON3 或带时间戳文本 | 在「开始处理 → 本地字幕」填对应 BV 号和分集，上传文件或粘贴文字 | 不需要 |
| 多集本地资料 | 在「开始处理 → 视频链接」填完整 BV 号及分集范围，点「先选分集」→「仅创建，离线导入」，逐集添加文件 | 只有音频需要 |
| 已获许可的站点字幕 | 在授权范围内读取人工或 AI 字幕，自动过滤弹幕 | 有可用字幕就跳过 |
| 只有本地音频 | 在「选集与导入」选择目标分集，上传音频并转写 | 需要，首次可能下载权重 |
| 已有文本，想补做简要笔记 | 在「字幕与笔记」页点「生成简要笔记」或「批量生成简要笔记」 | 不需要 |
| 用 Skill 深度评估 / 勘误 / 精读 | 在左侧一级菜单「Skill 分析」选课程与分集，导入或选用 Skill 直接运行 | 不需要 |

按常见场景，具体操作路径如下：

1. **单集离线字幕整理**  
   打开 **「开始处理 → 本地字幕」**，填入对应的 BV 号或完整链接（可在链接后加 `?p=3` 指定第 3 集）。上传 UTF-8 编码的字幕文件（支持 SRT、VTT、BCC、JSON、JSON3 与带时间戳 TXT，单文件不超过 8 MiB），或直接粘贴带时间戳的文本，保持 **「仅字幕」** 点 **导入字幕** 即可。
2. **多集课程批量整理**  
   切到 **「开始处理 → 视频链接」**，每行贴一条 BV 号或完整链接（单个 BV 可在「指定分集」填如 `2-5, 8`），点 **「先选分集」** 进入 **「选集与导入」**。每批最多选 **30 集**，支持跨视频拼批。如果你手里是离线文件，点 **「仅创建，离线导入」**，再展开下方的 **「导入字幕或本机音频」** 逐集导入即可。
3. **只有本地音频时用本机 Whisper 转写**  
   在 **「选集与导入」** 选好对应分集后上传本地音频（支持常见音频格式如 `.mp3`、`.wav`、`.m4a`）并点击转写。转写模型大小（`tiny` / `base` / `small` / `medium`）、设备（`auto` / `cuda` / `cpu`）、HuggingFace 镜像地址或已下载的本地模型目录，都可以在 **「模型与设置 → 会话与转写」** 里调整；详见[模型与转写](docs/models.md)。
4. **已获授权的站点字幕获取**  
   如果你已取得平台明确书面许可及内容授权，可在 **「模型与设置 → 会话与转写」** 确认两项声明后开启本次采集。运行普通任务时，工作台会优先复用已有缓存，未命中时按人工字幕 → AI 字幕顺序读取并过滤弹幕。
5. **导出给外部 Agent，或在工作台内运行「Skill 分析」 / 简要笔记**  
   在 **「字幕与笔记」** 页可以搜索本集字幕、点击复制，或点 **TXT** / **下载整批 ZIP** 导出底稿，也可以点 **「生成简要笔记」** 提炼带时间戳的简要知识点，或点 **「用 Skill 深挖」** 跳转。在独立一级菜单 **「Skill 分析」** 页，你可以配置好模型 API（云端 API 或本机 Ollama / LM Studio，详见[模型与转写](docs/models.md)），直接选用仓库内置 Skill 或导入自己的 `.md` / `.txt` Skill 文件，对全课或抽样分集运行并导出 Markdown 报告。

**几个使用小贴士：**
- 同一 BV 号与分集共用一份缓存字幕，重新导入或重转写会覆盖它，重要结果建议先导出。
- 画面里直接烧录的硬字幕没有独立字幕轨，本项目不包含 OCR，这类内容建议结合时间戳跳回原片查看。
- 批次中单集失败不会影响其他分集，已完成的字幕可照常导出或单独重试失败分集。

## 权限与隐私

> **站点采集和无字幕自动转写均默认关闭。** 使用自动获取功能前，需取得平台事先明确书面许可及相应内容处理授权。在「模型与设置 → 会话与转写」分别确认后仅本次服务有效，重启即关闭。登录、购买课程或勾选声明本身不会授予这些权利。请参阅[平台协议第 4.2.11 条](https://game.bilibili.com/licence/h5/)和[使用边界](docs/usage.md)。

- 本地导入不会访问 B 站。点击原片链接会由浏览器打开站点。安装依赖、下载模型与调用云端 AI 是独立的联网行为。
- 可以使用本机模型，也可配置自选 API。远程总结会把标题和相关字幕发送给模型服务，可能产生费用。语音识别和 AI 都可能误读术语或数字，请对照原文核实。
- 仅限可信个人电脑单人使用，请勿将本机服务暴露到网络。`data/` 含原始资料、缓存、明文密钥及会话信息，请勿上传、同步或公开。详情见 [SECURITY.md](SECURITY.md)。

本项目由社区独立开发，与哔哩哔哩及模型服务商无隶属关系。项目以 [MIT](LICENSE) 发布。第三方软件、模型和课程内容的权利归各自权利人所有，详见[第三方声明](THIRD_PARTY_NOTICES.md)。
