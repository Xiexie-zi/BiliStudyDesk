# BiliStudyDesk · Multi-Episode Subtitle & AI Study Notes Workbench

[![CI](https://github.com/Xiexie-zi/BiliStudyDesk/actions/workflows/ci.yml/badge.svg)](https://github.com/Xiexie-zi/BiliStudyDesk/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Xiexie-zi/BiliStudyDesk?color=0f766e)](https://github.com/Xiexie-zi/BiliStudyDesk/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-08796c)](../LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776ab?logo=python&logoColor=white)](../pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](../pyproject.toml)
[![Pydantic](https://img.shields.io/badge/Pydantic-v2-e92063?logo=pydantic&logoColor=white)](../pyproject.toml)
[![SQLite](https://img.shields.io/badge/SQLite-WAL-003b57?logo=sqlite&logoColor=white)](architecture.md)
[![faster-whisper](https://img.shields.io/badge/faster--whisper-1.2%2B-4a5568)](models.md)
[![yt-dlp](https://img.shields.io/badge/yt--dlp-2026.6%2B-d93025)](../pyproject.toml)
[![Vanilla JS](https://img.shields.io/badge/Frontend-Vanilla%20JS-f7df1e?logo=javascript&logoColor=000)](architecture.md)
[![LLM APIs](https://img.shields.io/badge/LLM-OpenAI%20%7C%20Claude%20%7C%20Gemini%20%7C%20Ollama-6366f1)](models.md)
[![Agent Skills](https://img.shields.io/badge/Agent%20Skills-SKILL.md-0f766e)](../skills/README.md)

When learning from long video courses, what you usually lack is not yet another generic AI summary—it is a **clean, timestamped, episode-by-episode transcript** where you can search any keyword and jump straight back to the original video to verify what was actually said.

BiliStudyDesk is a local-first, single-user workbench for multi-episode course subtitles and AI study notes. It organizes timestamped transcripts across episodes first—**reusing existing subtitles and skipping Whisper whenever captions are available**, requiring no model or API key for pure transcript organization. Export clean transcripts directly into **your own or built-in Agent Skills**, or generate concise per-episode notes and Markdown Skill reports right inside the workbench.

*Note: The web UI and built-in prompts are in Simplified Chinese.*

[Why BiliStudyDesk?](#why-bilistudydesk-what-can-it-do) · [Use with Your Own Skills](#recommended-workflow-export-transcripts-for-your-own-skills) · [Built-in Skills](../skills/README.md) · [Quick Start](#quick-start) · [Daily Workflows](#daily-workflows) · [Architecture](architecture.md) · [Privacy & Permissions](#privacy-and-permissions) · [Usage & Data Flow](usage.md) · [Models & Transcription](models.md) · [Contributing](../CONTRIBUTING.md) · [Changelog](../CHANGELOG.md) · [Security](../SECURITY.md) · [简体中文](../README.md)

![Original sample subtitles on the left and locally generated Qwen notes on the right](workbench.png)

*Shown above: results generated from the [four-line synthetic sample](../examples/queue.txt) using a local Qwen model. Search the original transcript on the left, click key points on the right to jump straight to the supporting line, and follow timestamp links back to the original video for real courses.*

## Why BiliStudyDesk? What Can It Do?

If you regularly follow multi-dozen or hundred-episode courses on Bilibili, these problems probably sound familiar:

- **Uneven course quality and high trial-and-error cost**: It is hard to tell whether a 50-episode series has real depth, clear structure, or mostly filler until you are halfway through and already hours deep.
- **Hidden slips, outdated APIs, or factual mistakes**: Beginners often cannot tell a minor slip of the tongue from a deprecated pattern or logical flaw, risking memorizing wrong concepts. Running transcripts through an AI cross-check catches suspect points early.
- **Understanding during playback, forgetting two weeks later**: Finding which episode and minute covered a specific concept or caveat turns into blind timeline scrubbing.
- **Tedious manual prep**: Hunting for subtitles episode by episode, converting formats, merging timestamps, or needlessly re-running speech-to-text when captions already exist.
- **Generic AI summaries feel ungrounded and rigid**: Broad paraphrases drop preconditions and caveats, cannot jump back to the exact spoken quote, and rarely fit your own subject or study format.

BiliStudyDesk builds a reliable transcript foundation first so you can evaluate, fact-check, and digest a course on your own terms:

- **Batch clean transcripts**: Process up to **30 episodes** per batch with cross-video selection, single-episode retries, and reusable local transcript caches. Existing text and authorized subtitle tracks come first; local `faster-whisper` transcription runs only when you have audio without text.
- **Pre-course quality screening & AI errata checks**: Without watching dozens of hours first, export multi-episode transcripts so an AI (or your own Skill) can assess structure, information density, and prerequisites while flagging potentially outdated, contradictory, or questionable statements.
- **Full-text search & click-to-source verification**: Read transcripts and notes side by side, search keywords across the original lines, and click timestamp links on real courses to jump directly to the matching episode and second in the video.
- **One-click export into your own workflow**: Export single episodes as `[MM:SS]`-timestamped TXT or Markdown, or download an entire **batch ZIP** containing per-episode `.txt` files, generated `.md` notes, and a `目录.txt` index.
- **Local-first, decoupled storage**: Organizing transcripts requires no network calls or fees. Transcripts and notes are stored separately—even if a model request fails later, your clean transcripts remain intact for export or retry.

## Recommended Workflow: Export Transcripts for Your Own Skills

To be candid, **generic built-in summary prompts are rarely ideal for deep studying**. Different subjects, experience levels, and review habits call for very different note structures. Rather than forcing one fixed prompt, we strongly recommend using BiliStudyDesk as your **local subtitle acquisition and cleaning front-end**:

1. **Step 1: Collect clean transcripts with BiliStudyDesk**  
   Keep the default **Subtitles only** (`仅字幕`) mode. Once your batch is imported or processed, go to **Subtitles & Notes** (`字幕与笔记`) and click **TXT** for a single episode or **Download Batch ZIP** (`下载整批 ZIP`) for the full batch. Each `.txt` uses a clean `[00:08] subtitle text` format alongside a `目录.txt` manifest—stripping noisy markup to save tokens while preserving verifiable timestamps.
2. **Step 2: Run the built-in Skill or your own custom Skills**  
   Drop the exported `.txt` files or unzipped batch folder into your preferred AI tool (**Claude Code, Cursor, Codex, Antigravity**, or **Obsidian / NotebookLM**):
   - **Ready out of the box (bundled in repo)**: The [`skills/`](../skills/README.md) directory includes [**`course-quality-evaluator`**](../skills/course-quality-evaluator/SKILL.md) (full scoring scale in [rubric.md](../skills/course-quality-evaluator/references/rubric.md)). Grounded in Quality Matters, Merrill's First Principles of Instruction, Biggs' Constructive Alignment, and Cognitive Load Theory, it combines a **100-point 6-dimension scientific rubric**, **accuracy/structure essential-gate caps**, **separate learner-fit diagnosis**, and `[P<ep> MM:SS]`-cited errata screening (`High-Risk Error / Outdated Risk / Possible Slip`).
   - **Adapt or write your own Skills**:
     - **Deep Study Notes Skill**: Preserve `[MM:SS]` anchors while organizing prerequisites, core principles, common pitfalls, and boundaries in your preferred layout.
     - **Code & Hands-on Lab Skill**: Extract exact CLI commands, config flags, and "check-the-screen" verification checklists without fabricating unmentioned parameters.
     - **Interview / Review Drill Skill**: Turn an entire batch into Q&A sets, Anki flashcards, or self-test checklists.
     - **Cross-Episode Synthesis Skill**: Feed multiple `.txt` episodes to a long-context model to reorganize concepts across episodes rather than following raw video splits.

If you want to author your own companion Skill, here is a minimal `SKILL.md` skeleton you can extend for your subject:

```markdown
---
name: course-notes-from-transcript
description: Turn BiliStudyDesk [MM:SS] transcripts into structured study notes with basic errata checks
---

The input is a spoken-word transcript with `[MM:SS]` timestamps. Follow these rules:
1. Rely strictly on the transcript; never invent commands, conclusions, or on-screen details not mentioned by the speaker. For obvious homophone ASR slips, correct in context and mark as uncertain in parentheses.
2. If you spot potential factual mistakes, outdated practices, or contradictions, list them separately under "Errata & Verification Flags" with reasons instead of silently rewriting the speaker's claim.
3. Keep the corresponding `[MM:SS]` timestamp next to every key takeaway, step, caveat, or flag so I can verify against the original video.
4. Strip filler words and repetition, and organize the notes into: Core Takeaways / Prerequisites / Methods & Examples / Errata & Verification Flags / On-Screen Items to Rewatch.
```

> Prefer staying inside the workbench? v0.2.0 makes that straightforward too:
> - **Concise per-episode timestamped notes**: The **Subtitles & Notes** (`字幕与笔记`) page now generates a compact "one-sentence core summary + chronological timestamped key points" without verbose prose, displaying the note source and prompt preview (defined in [episode_notes.py](../app/services/episode_notes.py)) right at the top.
> - **Dedicated top-level "Skill Analysis" (`Skill 分析`) workbench**: Automatically syncs presets under [`skills/`](../skills/README.md) (such as `course-quality-evaluator`), supports **importing `.md` / `.txt` prompt files** (including multi-select import of `SKILL.md` plus reference docs), inline creating/editing/resetting, long-transcript chunked synthesis, free-form Markdown reports, and automatic conversion of `[P<ep> MM:SS]` citations into clickable video jump links. You can still export TXT / ZIP anytime for external agents.

## Quick Start

### Windows One-Click Launch

1. Make sure **64-bit Python 3.11–3.13** is installed (3.13 recommended). Download **Source code (zip)** from the [latest release](https://github.com/Xiexie-zi/BiliStudyDesk/releases/latest) and extract it into a writable directory.
2. Double-click **`启动工作台.cmd`**. On first launch it creates `.venv` inside the project folder, installs dependencies over the network, and opens the workbench in your browser (default port `8766`, automatically advancing if occupied).
3. Try the 1-minute zero-config walkthrough: keep **Local Subtitles → Subtitles only** (`本地字幕 → 仅字幕`), click **Load Sample** (`填入示例字幕`) → **Import Subtitles** (`导入字幕`). On the results page, search the left transcript pane and try exporting **TXT** or **Download Batch ZIP** (`下载整批 ZIP`). No Bilibili account, API key, or Whisper model is required.
4. Background jobs continue running after you close the browser tab. Double-click **`停止工作台.cmd`** to stop the server cleanly, or run **`创建桌面快捷方式.cmd`** to create a desktop shortcut.

### Run from Source

```sh
git clone https://github.com/Xiexie-zi/BiliStudyDesk.git
cd BiliStudyDesk
python -m venv .venv
```

On Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m app
```

On Linux (use `python3` to create the virtual environment):

```sh
.venv/bin/python -m pip install -e .
.venv/bin/python -m app
```

Press `Ctrl+C` to stop when running in the foreground; pass `--no-browser` to print the URL without opening a browser tab. This app is strictly for single-user use on a trusted personal machine—never expose the local server to a LAN or public network.

## Daily Workflows

| What you have | How to do it | Whisper needed? |
| --- | --- | --- |
| SRT, VTT, BCC, JSON, JSON3, or timestamped text | Open `开始处理 → 本地字幕`, enter the BV ID and episode, upload a file or paste text | No |
| Multi-episode local files | Open `开始处理 → 视频链接`, enter full BV IDs and episode ranges, click `先选分集` → `仅创建，离线导入`, then add files per episode | Only for audio |
| Authorized site subtitles | Within your authorized scope, fetch human or AI captions with danmaku filtered out | Skipped if captions exist |
| Local audio only | Pick the target episode in `选集与导入`, upload the audio file, and transcribe locally | Yes (first run may download weights) |
| Existing text needing concise notes | On `字幕与笔记`, click `生成简要笔记` or `批量生成简要笔记` | No |
| Deep evaluation / errata / study notes via Skill | Open top-level `Skill 分析`, select course & episodes, pick or import a Skill, and run | No |

Common step-by-step paths:

1. **Single-episode offline subtitle cleanup**  
   Open **`开始处理 → 本地字幕`**, enter the BV ID or full URL (append `?p=3` for episode 3), upload a UTF-8 subtitle file (SRT, VTT, BCC, JSON, JSON3, or timestamped TXT, up to 8 MiB) or paste timestamped text, keep **`仅字幕`**, and click **`导入字幕`**.
2. **Multi-episode batch organization**  
   Switch to **`开始处理 → 视频链接`**, paste one BV ID or full URL per line (for a single BV, specify ranges like `2-5, 8`), and click **`先选分集`** to enter **`选集与导入`**. Select up to **30 episodes** per batch, even across different videos. For offline files, click **`仅创建，离线导入`** and upload per episode under **`导入字幕或本机音频`**.
3. **Local Whisper transcription for audio-only episodes**  
   In **`选集与导入`**, select the episode, upload local audio (`.mp3`, `.wav`, `.m4a`, etc.), and start transcription. Configure model size (`tiny` / `base` / `small` / `medium`), device (`auto` / `cuda` / `cpu`), HuggingFace mirror, or a local CTranslate2 model directory under **`模型与设置 → 会话与转写`** (see [Models & Transcription](models.md)).
4. **Authorized site subtitle collection**  
   Only if you hold express prior written platform permission and the necessary content rights, confirm both declarations under **`模型与设置 → 会话与转写`** for the current service process. Normal jobs reuse cached transcripts first, then read human captions followed by AI captions while filtering out danmaku.
5. **Export to external Agents, or run Skill Analysis / Concise Notes locally**  
   On **`字幕与笔记`**, search/copy transcripts, export **TXT** or **batch ZIP**, click **`生成简要笔记`** for concise timestamped notes, or click **`用 Skill 深挖`** to jump straight into **`Skill 分析`**. Configure a cloud LLM API (OpenAI Chat/Responses, Anthropic Claude, Google Gemini, OpenRouter, or OpenAI-compatible providers) or local **Ollama / LM Studio** under **`模型与设置 → 模型配置`** (see [Models & Transcription](models.md)), then run bundled or imported `.md` / `.txt` Skills on full or sampled episodes and export Markdown reports.

**Tips:**
- Episodes with the same BV ID and page share a single cached transcript; re-importing or re-transcribing overwrites it, so export important results first.
- Hardcoded subtitles burned into video frames have no separate caption track; this project does not perform OCR—use timestamps to inspect those moments in the video.
- A single failed episode never blocks the rest of a batch; completed transcripts can still be exported and failed episodes retried individually.

## Privacy and Permissions

> **Site access and automatic speech transcription are off by default.** Before enabling automated collection, you must obtain express prior written permission from the platform and the necessary content rights. Confirming the two declarations under `模型与设置 → 会话与转写` applies only to the running process and resets on restart. Logging in, purchasing a course, or checking boxes does not grant these rights. See [section 4.2.11 of the platform user agreement](https://game.bilibili.com/licence/h5/) and [Usage Boundaries & Data Flow](usage.md).

- Local subtitle import does not contact Bilibili. Clicking original-video links opens the site in your browser. Installing dependencies, downloading Whisper weights, and calling cloud LLM APIs are separate network actions.
- You can use local models or your own API keys. Remote model calls send course titles and relevant transcript excerpts to your selected provider and may incur charges. Both speech recognition and AI models can misread terms or numbers—always verify against the original transcript.
- Intended strictly for single-user use on a trusted personal computer; the server binds to loopback (`127.0.0.1`) with Host/CSRF/CSP checks and no multi-user authentication. Never expose it to a network. `data/` may contain raw transcripts, caches, plaintext API keys, and session info—never upload, sync, or publish it. For security vulnerabilities, use [private security reports](https://github.com/Xiexie-zi/BiliStudyDesk/security/advisories/new) (see [SECURITY.md](../SECURITY.md)).

BiliStudyDesk is an independent community project unaffiliated with Bilibili or any model provider. Original code, docs, and examples are released under the [MIT License](../LICENSE). Third-party software, model weights, and course content remain subject to their respective rights and licenses—see [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).
