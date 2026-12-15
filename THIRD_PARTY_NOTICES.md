# Third-party software

The MIT license covers BiliStudyDesk's original code, documentation and example text. This repository contains source code only. Installing the app brings in separately licensed software. The installed distributions and their license files are authoritative for the versions you use.

| Direct dependency | Purpose | License of the Python project |
| --- | --- | --- |
| [FastAPI](https://github.com/fastapi/fastapi) | Local HTTP API | MIT |
| [Uvicorn](https://github.com/encode/uvicorn) | Loopback server | BSD-3-Clause |
| [Pydantic](https://github.com/pydantic/pydantic) | Request validation | MIT |
| [python-multipart](https://github.com/Kludex/python-multipart) | Local file upload | Apache-2.0 |
| [HTTPX](https://github.com/encode/httpx) | Model and site requests | BSD-3-Clause |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp#license) | Optional authorized site access | Unlicense for the core project |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) | Local speech recognition | MIT |
| [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg) | FFmpeg executable discovery | BSD-2-Clause for the wrapper |
| [NumPy](https://github.com/numpy/numpy) | Audio arrays | BSD-3-Clause and bundled notices |
| [pytest](https://github.com/pytest-dev/pytest) | Tests only | MIT |

Binary wheels can include other programs and libraries. In particular, the FFmpeg executable and libraries distributed in some imageio-ffmpeg and PyAV wheels are subject to their own build-dependent terms. Review the [FFmpeg legal information](https://ffmpeg.org/legal.html) and all applicable notices before redistributing binaries. This release includes no runtime, wheels, FFmpeg build or speech/language model weights.

Model licenses, provider terms, platform permissions and rights in audio, subtitles, videos and generated results are separate from the project's license. BiliStudyDesk is independent and is not affiliated with or endorsed by Bilibili or the model providers.
