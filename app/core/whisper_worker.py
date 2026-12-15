from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_ETAG_TIMEOUT", "15")
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "60")

import httpx

from app.core.transcriber import FasterWhisperTranscriber


def _emit(event: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _check_endpoint_reachable(endpoint: str, timeout_sec: float = 8.0) -> tuple[bool, str]:
    target = (endpoint or "").strip() or "https://huggingface.co"
    try:
        resp = httpx.head(target, timeout=timeout_sec, follow_redirects=True)
        if resp.status_code < 500:
            return True, ""
        return False, f"HTTP {resp.status_code}"
    except Exception as exc:
        return False, str(exc)


class WorkerTranscriber(FasterWhisperTranscriber):
    """子进程优先使用离线缓存，仅在缓存缺失时探测模型源。"""

    def _load_model(
        self, source: str, device: str, compute_type: str,
        notify: Callable[[str, int, str], None],
    ) -> Any:
        from faster_whisper import WhisperModel
        from huggingface_hub.errors import LocalEntryNotFoundError

        notify("loading_model", 5, f"正在加载本地 Whisper 模型 ({device})...")
        try:
            return WhisperModel(source, device=device, compute_type=compute_type, local_files_only=True)
        except LocalEntryNotFoundError:
            if Path(source).is_dir() or os.environ.get("HF_HUB_OFFLINE", "").upper() in {"1", "YES", "ON", "TRUE"}:
                raise

        endpoint = os.environ.get("HF_ENDPOINT") or "https://huggingface.co"
        notify("loading_model", 6, "正在检查模型下载地址...")
        ok, err = _check_endpoint_reachable(endpoint)
        if not ok:
            raise RuntimeError(
                f"无法连接 Whisper 模型源 ({err})。请在设置中检查镜像地址或填写本地模型目录。"
            )
        notify("loading_model", 8, f"下载并加载 Whisper {source}...")
        return WhisperModel(source, device=device, compute_type=compute_type)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="独立可强杀 Whisper 转写子进程")
    parser.add_argument("--audio", required=True)
    parser.add_argument("--model-size", default="small")
    parser.add_argument("--device", default="auto")
    parser.add_argument("--hf-endpoint", default="")
    parser.add_argument("--model-path", default="")
    parser.add_argument("--terminology", default="")
    args = parser.parse_args()

    def progress(stage: str, pct: int, detail: str) -> None:
        _emit({"type": "progress", "stage": stage, "pct": pct, "detail": detail})

    try:
        result = WorkerTranscriber().transcribe(
            Path(args.audio), model_size=args.model_size, device=args.device,
            hf_endpoint=args.hf_endpoint, model_path=args.model_path, terminology=args.terminology, progress_callback=progress,
        )
    except Exception as exc:
        _emit({"type": "error", "message": str(exc)})
        return 1
    _emit({"type": "result", **vars(result)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
