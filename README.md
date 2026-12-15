# BiliStudyDesk · 分集字幕与学习笔记

[![CI](https://github.com/Xiexie-zi/BiliStudyDesk/actions/workflows/ci.yml/badge.svg)](https://github.com/Xiexie-zi/BiliStudyDesk/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-08796c)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776ab)](pyproject.toml)

把多集课程整理成能搜索、能回到原文的笔记。先保留带时间戳的字幕，再挑需要复习的分集生成总结。**已有字幕就跳过 Whisper**，只整理文字无需模型密钥。

[快速开始](#快速开始) · [使用与隐私](docs/usage.md) · [模型与转写](docs/models.md) · [参与开发](CONTRIBUTING.md) · [English](docs/README.en.md)

![用本机 Qwen 整理原创示例，左侧为可搜索的原始字幕，右侧为总结、带时间戳的要点和精炼正文](docs/workbench.png)

*图中是用[四行原创字幕](examples/queue.txt)和本机 Qwen 生成的结果。点击笔记要点可定位原文。示例没有对应视频。*

## 快速开始

### Windows

1. 安装 **Python 3.11–3.13 x64**，推荐 3.13。下载 [最新发布版](https://github.com/Xiexie-zi/BiliStudyDesk/releases/latest) 的 **Source code (zip)** 并完整解压到可写目录。
2. 双击 **启动工作台.cmd**。首次运行会在项目内建立虚拟环境并联网安装依赖。浏览器会打开本机页面，默认端口为 8766，被占用时自动换端口。
3. 保持 **本地字幕 → 仅字幕**，点 **填入示例字幕 → 导入字幕**。搜索“队列”，再点 **TXT** 或 **下载整批 ZIP**。这一步无需 B 站登录、模型或音频。
4. 关闭浏览器后后台任务仍会继续。退出时双击 **停止工作台.cmd**。可选的 **创建桌面快捷方式.cmd** 会创建启动与停止入口。

### 从源码运行

```sh
git clone https://github.com/Xiexie-zi/BiliStudyDesk.git
cd BiliStudyDesk
python -m venv .venv
```

Windows PowerShell 运行以下两行。

```powershell
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m app
```

Linux 下可使用 `python3` 创建虚拟环境，再从仓库根目录执行以下命令。

```sh
.venv/bin/python -m pip install -e .
.venv/bin/python -m app
```

命令行前台运行时按 Ctrl+C 退出。使用 `--no-browser` 只打印地址。仅限可信电脑单人使用，请勿将本机服务暴露到网络。

## 一门课怎么整理

| 手头有什么 | 怎么做 | 是否需要 Whisper |
| --- | --- | --- |
| SRT、VTT、BCC、JSON、JSON3 或带时间戳的文本 | 在本地字幕页填对应 BV 号和分集，导入文件或粘贴文字 | 不需要 |
| 多集本地资料 | 在视频链接页填完整 BV 号及分集范围，点「先选分集」→「仅创建，离线导入」，逐集添加文件 | 只有音频需要 |
| 已获许可的站点字幕 | 在授权范围内读取人工或 AI 字幕，过滤弹幕 | 有可用字幕就跳过 |
| 只有本地音频 | 在「选集与导入」选择目标分集，上传音频并转写 | 需要，首次可能下载权重 |
| 已有文本，想补做笔记 | 在结果页选「总结本集」或「总结本批已有字幕」 | 不需要 |

每批最多 **30 集**，支持跨视频选集、单集重试和复用已有文本。原文与笔记分开保存，模型失败后仍可导出字幕。真实视频的时间戳链接可回到对应分集。导出内容包括 TXT、生成成功的 Markdown 笔记和整批目录。

## 权限与隐私

> **站点采集和无字幕自动转写均默认关闭。** 使用自动获取功能前，需取得平台事先明确书面许可及相应内容处理授权。在「模型与设置 → 会话与转写」分别确认后仅本次服务有效，重启即关闭。登录、购买课程或勾选声明本身不会授予这些权利。请参阅[平台协议第 4.2.11 条](https://game.bilibili.com/licence/h5/)和[使用边界](docs/usage.md)。

- 本地导入不会访问 B 站。点击原片链接会由浏览器打开站点。安装依赖、下载模型与调用云端 AI 是独立的联网行为。
- 可以使用本机模型，也可配置自选 API。远程总结会把标题和相关字幕发送给模型服务，可能产生费用。语音识别和 AI 都可能误读术语或数字，请对照原文。
- `data/` 含原始资料、缓存、明文密钥及会话信息，请勿上传、同步或公开。详情见 [SECURITY.md](SECURITY.md)。

本项目由社区独立开发，与哔哩哔哩及模型服务商无隶属关系。项目以 [MIT](LICENSE) 发布。第三方软件、模型和课程内容的权利归各自权利人所有，详见[第三方声明](THIRD_PARTY_NOTICES.md)。
