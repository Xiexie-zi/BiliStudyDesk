# BiliStudyDesk

[简体中文](../README.md) · [MIT](../LICENSE) · [Security](../SECURITY.md)

A local, single-user workbench for multi-episode course material. Import timestamped subtitles, search the original text, generate optional per-episode notes, and jump from a note back to the supporting line. The UI and prompts are in Simplified Chinese.

![Original sample subtitles and locally generated notes](workbench.png)

## Try it

Use 64-bit Python 3.11–3.13. On Windows, extract the [source release](https://github.com/Xiexie-zi/BiliStudyDesk/releases/latest) to a writable folder and double-click **启动工作台.cmd**. The first launch installs dependencies into the project virtual environment. Use **停止工作台.cmd** to shut the service down.

For a manual setup, run these commands from the project root. On Windows replace `.venv/bin/python` with `.venv\Scripts\python.exe`.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python -m app
```

The app opens on the loopback interface, normally port 8766. Try **填入示例字幕** (load sample) and **导入字幕** (import). No account, speech model or API key is needed for this example. Its video ID is synthetic. For real courses use the corresponding BV ID and episode number. You can import SRT, VTT, BCC, JSON, JSON3 or timestamped text, one episode at a time. Group up to 30 episodes per batch. Export individual TXT or Markdown files and ZIP bundles.

## Privacy and permissions

- Site access and automatic speech transcription are **off by default**. Only enable collection if you have obtained express prior written permission from the platform and the necessary content rights. See [section 4.2.11 of the platform agreement](https://game.bilibili.com/licence/h5/). The two confirmations apply to the running service only. Login or payment alone does not grant permission.
- Existing transcripts are reused. Authorized site tasks prefer human captions, then AI captions. Optional speech recognition runs locally using faster-whisper. Downloading dependencies and model weights may require a network connection.
- Local subtitle import does not contact Bilibili. Remote model calls send titles and text to your chosen provider and can incur charges. Local gateways may also forward requests. Review all generated notes against the source.
- Never expose this unauthenticated service to a network. Local data, credentials and profile copies may be stored in plain text under `data/`. Never share that folder. Use [private security reports](https://github.com/Xiexie-zi/BiliStudyDesk/security/advisories/new) for sensitive issues.

Independent project, unaffiliated with Bilibili or the model providers. The MIT license applies to the original code and examples. Content, model weights and third-party components remain subject to their respective rights and terms. See [third-party notices](../THIRD_PARTY_NOTICES.md).
