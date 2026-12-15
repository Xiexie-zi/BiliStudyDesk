# BiliStudyDesk 配套 Skills

虽然 BiliStudyDesk 自带基础的 AI 总结功能，但我们更推荐把工作台当作**“本地字幕采集与清洗前置站”**：先用默认的 **「仅字幕」** 模式收齐带 `[MM:SS]` 时间戳的干净底稿（`.txt` / 整批 ZIP），再交给顺手的 AI Agent 和专业 Skill 深度处理。

本目录收拢了仓库内置、可直接配合导出字幕使用的 Skill。

## 已内置 Skill

| Skill | 适用场景 | 核心思路 | 入口文件 |
| :--- | :--- | :--- | :--- |
| **课程质量与适配度评估**<br>`course-quality-evaluator` | 选课排雷、评估几十集长课值不值得看、排查口误/过时写法/知识硬伤、判断是否适合自己当前水平 | 双轨评估（客观质量 100 分 + 学习者适配度独立诊断），基于 QM / Merrill / Biggs / 认知负荷与 BARS 行为锚点，强制引用 `[P集数 MM:SS]` 证据打分，并含准确性/结构底线封顶机制 | [SKILL.md](course-quality-evaluator/SKILL.md) · [科学量表](course-quality-evaluator/references/rubric.md) |

## 怎么用

### 方式一：在支持 Agent Skills 的工具里直接挂载

把整个 `skills/course-quality-evaluator/` 文件夹复制到你常用工具的 skills 目录即可触发：

- **Antigravity / Codex**：放到工作区 `.agents/skills/course-quality-evaluator/`（或全局 `~/.gemini/config/skills/` / `~/.codex/skills/`）
- **Claude Code**：放到 `.claude/skills/course-quality-evaluator/`
- **Cursor**：放到 `.cursor/skills/course-quality-evaluator/`

挂好之后，把 BiliStudyDesk 导出的整批 ZIP 解压到一个文件夹里，直接对 Agent 说：

> “帮我用 `course-quality-evaluator` 评估一下这个文件夹里的课程质量。我目前有 Python 基础，想用这门课系统学后端，看看值不值得跟学、有没有明显错误或过时内容。”

### 方式二：直接复制到普通对话模型

如果你暂时没用 Agent 工具，也可以把 [SKILL.md](course-quality-evaluator/SKILL.md) 和 [rubric.md](course-quality-evaluator/references/rubric.md) 的内容作为提示词发给支持长上下文的对话模型，再附上导出的 `目录.txt` 和抽样分集 `.txt`（例如 `P1` + 中段 2 集 + 尾集）。

## 按自己的学科微调

`rubric.md` 里的权重（`25% / 20% / 20% / 15% / 10% / 10%`）和锚点都可以按你的习惯直接改：
- **考公 / 考研应试**：可以提高 **D4 信息密度** 和 **D2 结构** 的权重，要求输出高频考点清单。
- **工程实操课**：可以提高 **D1 时效性** 和 **D5 可复现性** 的权重，重点排查废弃 API 与环境坑。
- **纯人文 / 导论课**：可以沿用 `rubric.md` 里为纯理论课准备的 D5 锚点，重点看逻辑自洽与概念迁移。
