# 模型与转写

[返回首页](../README.md) · [数据流](usage.md)

**整理已有字幕不需要 AI。** 默认使用「仅字幕」。Whisper 负责把音频变成文字，笔记模型负责把文字整理为「一句话概览 + 带时间戳要点」的简要笔记，也可用于「Skill 分析」生成自由格式 Markdown 报告。这两项可以独立使用。

## 生成笔记

进入「模型与设置 → 模型配置」选择生成方式。推荐先用一集原创示例检查效果，再处理长课程。

### 本机模型服务

已在电脑上运行 Ollama 或 LM Studio 时，选「模型 API」，在全部服务商中选择对应协议。核对地址，获取模型列表或输入你已安装的模型名称，测试连接后保存。仅接受回环地址。无需鉴权时可留空密钥。确认本机服务是否会转发请求。

### 远程 API

使用自己的密钥，选择与服务一致的协议和服务地址。支持 OpenAI 兼容的 Chat Completions、Responses、Claude Messages 和 Gemini 等。预设模型名仅作输入起点，以账号实际可用模型为准。远程地址必须使用 HTTPS。不要把密钥写在 URL、模型名或问题报告中。

「获取模型列表」不生成笔记，部分服务不支持该操作，可手填模型 ID。「测试连接」会向选定服务发送固定文本，可能计费。支持 JSON Schema 的服务可启用结构化输出。长课会分段请求，再合并摘要。先核对费用和内容许可。更换协议或服务地址时需重新提供密钥。

### 可选的本机 Qwen

此模式在独立 CPU 子进程中运行 Qwen2.5-1.5B-Instruct。源码不含运行库和模型权重。若本机已有推理服务，优先使用上面的本机接口即可。

1. 在项目虚拟环境的 `local_notes/` 下安装与系统和 Python 匹配的 [llama-cpp-python](https://github.com/abetlen/llama-cpp-python)。例如在 Windows 项目根目录执行 `.\.venv\Scripts\python.exe -m pip install --target .venv/local_notes llama-cpp-python`。没有匹配的预编译包时可能需要编译工具链，安装方法以该项目说明为准。
2. 核对模型许可和完整性，从 [Qwen 官方 GGUF 仓库](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF) 获取对应文件，放到 `.venv/local_notes/qwen2.5-1.5b-instruct-q4_k_m.gguf`。同一目录还应包含 `llama_cpp/`。不要安装来源不明的动态库。
3. 重启工作台，选择「本机 Qwen」，先测试连接再保存。小模型可能混淆术语、数字或说话顺序，请点击要点定位原文复核。「Skill 分析」使用模型 API，内置本机 Qwen 用于逐集简要笔记。

## Whisper

在「模型与设置 → 会话与转写」选择模型大小和设备。首次使用可先用 CPU 及较小模型检查环境。缺少权重时可能需要网络。已准备好本机模型时，可指定与 [faster-whisper](https://github.com/SYSTRAN/faster-whisper) 兼容的 CTranslate2 模型目录。不要填入 GGUF 文件或普通 Whisper 权重路径。

- **只做字幕**　保持自动转写未勾选。已导入或已缓存的文本可以直接搜索、下载和总结。
- **已有本地音频**　在选集页创建离线批次，选中目标分集，上传音频并转写。失败后可复用已保留的音频。
- **独立音轨不可用**　站点采集不会退回到下载完整视频。请使用自己有权处理的本地文件。
- **加载或解码失败**　确认目录可写、磁盘和内存充足、FFmpeg 可用。Windows 上遇到 DLL 问题先检查 [VC++ 运行库](https://learn.microsoft.com/zh-cn/cpp/windows/latest-supported-vc-redist) 和 [CTranslate2 依赖](https://opennmt.net/CTranslate2/installation.html)。GPU 配置与驱动有关，可改用 CPU。
