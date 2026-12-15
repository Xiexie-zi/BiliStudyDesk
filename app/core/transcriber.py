from __future__ import annotations

import ctypes
import json
import math
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

import numpy as np

from app.core.bilibili_adapter import resolve_ffmpeg_executable

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_ETAG_TIMEOUT", "15")
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "60")


class TranscriptionCancelledError(RuntimeError):
    """转写任务被用户取消。"""


def decode_audio_ffmpeg(audio_path: Path, sample_rate: int = 16000) -> np.ndarray:
    """使用 ffmpeg / imageio-ffmpeg 将音频解码为 16kHz 单声道 float32 numpy 数组，绕开 PyAV av.open。"""
    audio = Path(audio_path)
    if not audio.is_file():
        raise FileNotFoundError(f"音频文件不存在: {audio}")
    ffmpeg_exe = resolve_ffmpeg_executable()
    if not ffmpeg_exe:
        raise RuntimeError("未找到可用的 ffmpeg 可执行文件（请确认 imageio-ffmpeg 已安装）。")

    cmd = [
        ffmpeg_exe,
        "-nostdin",
        "-v",
        "error",
        "-protocol_whitelist",
        "file,pipe",
        "-threads",
        "0",
        "-i",
        str(audio),
        "-f",
        "f32le",
        "-acodec",
        "pcm_f32le",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        err_tail = proc.stderr.decode("utf-8", errors="replace").strip()[-400:]
        raise RuntimeError(f"ffmpeg 音频解码失败 (exit={proc.returncode}): {err_tail}")
    if not proc.stdout:
        raise RuntimeError(f"ffmpeg 解码输出为空: {audio}")
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
)
VTT_TIME_RE = re.compile(
    r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[.](\d{1,3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[.](\d{1,3})"
)
TXT_LINE_RE = re.compile(r"^\[(\d{1,2}):(\d{2})(?::(\d{2}))?(?:[.](\d{1,3}))?\]\s*(.+)$")


@dataclass
class TranscriptionResult:
    segments: list[dict[str, Any]]
    device_used: str
    compute_type: str
    elapsed_sec: float
    audio_duration_sec: float
    language: str
    fallback_reason: str = ""


class TranscriberProtocol(Protocol):
    def transcribe(
        self, audio_path: Path, model_size: str = "small", device: str = "auto"
    ) -> TranscriptionResult:
        ...


def _to_seconds(h: str | None, m: str, s: str, ms: str) -> float:
    hours = int(h or 0)
    mins = int(m)
    secs = int(s)
    millis = int(ms.ljust(3, "0")[:3])
    return round(hours * 3600 + mins * 60 + secs + millis / 1000.0, 3)


def title_terms(*titles: str) -> str:
    """只给识别器提示标题中的术语，避免整句营销文案污染字幕。"""
    found = {}
    for title in titles:
        for term in re.findall(r"[A-Za-z][A-Za-z0-9+#_.-]{1,32}", title):
            if re.fullmatch(r"(?i)BV\w{10}|P\d+|https?|www|com|bilibili", term):
                continue
            found.setdefault(term.lower(), term)
    return ", ".join(list(found.values())[:12])


def format_timestamp(seconds: float) -> str:
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def normalize_segments(raw_segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for seg in raw_segments:
        if not isinstance(seg, dict) or not isinstance(seg.get("text"), str):
            continue
        text = seg["text"].strip()
        if not text:
            continue
        try:
            start = float(seg.get("start"))
            end = float(seg.get("end", start))
        except (ValueError, TypeError, OverflowError):
            continue
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start <= end):
            continue
        start, end = round(start, 3), round(end, 3)
        normalized.append({"id": len(normalized) + 1, "start": start, "end": end, "text": text})
    return normalized


def decode_subtitle_bytes(data: bytes) -> str:
    """兼容 Windows 字幕文件，禁止带替换符的乱码覆盖已有字幕。"""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gb18030")


def parse_subtitle_text(content: str, ext_hint: str = "") -> list[dict[str, Any]]:
    """统一解析 B 站 json/bcc、json3、srt、vtt 与 [mm:ss] 文本为标准化时间戳片段。"""
    text = (content or "").lstrip("\ufeff").strip()
    if not text:
        return []

    ext = ext_hint.lower().lstrip(".")
    if text.startswith("{") or text.startswith("[") or ext in {"json", "json3", "bcc"}:
        try:
            obj = json.loads(text)
            # B站 BCC / json 格式: {"body": [{"from": 0.1, "to": 2.3, "content": "..."}]}
            if isinstance(obj, dict) and isinstance(obj.get("body"), list):
                items = [
                    {
                        "start": item.get("from"),
                        "end": item.get("to", item.get("from")),
                        "text": item.get("content", ""),
                    }
                    for item in obj["body"]
                    if isinstance(item, dict)
                ]
                return normalize_segments(items)
            # YouTube / yt-dlp json3 格式: {"events": [{"tStartMs": 100, "dDurationMs": 2000, "segs": [{"utf8": "..."}]}]}
            if isinstance(obj, dict) and isinstance(obj.get("events"), list):
                items = []
                for ev in obj["events"]:
                    if not isinstance(ev, dict) or not isinstance(ev.get("segs"), list):
                        continue
                    segs = ev.get("segs") or []
                    joined = "".join(str(s.get("utf8", "")) for s in segs if isinstance(s, dict)).strip()
                    if not joined or joined == "\n":
                        continue
                    try:
                        start = float(ev.get("tStartMs")) / 1000.0
                        dur = float(ev.get("dDurationMs", 0)) / 1000.0
                    except (ValueError, TypeError, OverflowError):
                        continue
                    items.append({"start": start, "end": start + dur, "text": joined})
                return normalize_segments(items)
            # 列表格式: [{"start": ..., "end": ..., "text": ...}]
            if isinstance(obj, dict) and isinstance(obj.get("segments"), list):
                return normalize_segments(obj["segments"])
            if isinstance(obj, list):
                return normalize_segments([x for x in obj if isinstance(x, dict)])
        except json.JSONDecodeError:
            pass

    # SRT / VTT
    blocks = re.split(r"\r?\n\s*\r?\n", text)
    parsed_blocks: list[dict[str, Any]] = []
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines or lines[0].upper().startswith("WEBVTT"):
            continue
        time_idx = -1
        start_s = 0.0
        end_s = 0.0
        for i, ln in enumerate(lines):
            m_srt = SRT_TIME_RE.search(ln)
            if m_srt:
                start_s = _to_seconds(m_srt.group(1), m_srt.group(2), m_srt.group(3), m_srt.group(4))
                end_s = _to_seconds(m_srt.group(5), m_srt.group(6), m_srt.group(7), m_srt.group(8))
                time_idx = i
                break
            m_vtt = VTT_TIME_RE.search(ln)
            if m_vtt:
                start_s = _to_seconds(m_vtt.group(1), m_vtt.group(2), m_vtt.group(3), m_vtt.group(4))
                end_s = _to_seconds(m_vtt.group(5), m_vtt.group(6), m_vtt.group(7), m_vtt.group(8))
                time_idx = i
                break
        if time_idx != -1:
            body_lines = [re.sub(r"<[^>]+>", "", ln).strip() for ln in lines[time_idx + 1 :]]
            body_text = " ".join(x for x in body_lines if x)
            if body_text:
                parsed_blocks.append({"start": start_s, "end": end_s, "text": body_text})
    if parsed_blocks:
        return normalize_segments(parsed_blocks)

    # [mm:ss] 或 [hh:mm:ss] 文本
    txt_items: list[dict[str, Any]] = []
    for line in text.splitlines():
        m = TXT_LINE_RE.match(line.strip())
        if not m:
            continue
        p1, p2, p3, ms, body = m.groups()
        if int(p2) >= 60 or (p3 is not None and int(p3) >= 60):
            continue
        if p3 is not None:
            start_s = _to_seconds(p1, p2, p3, ms or "0")
        else:
            start_s = _to_seconds("0", p1, p2, ms or "0")
        txt_items.append({"start": start_s, "end": start_s + 2.0, "text": body.strip()})
    return normalize_segments(txt_items)


def save_transcript_file(
    transcripts_dir: Path,
    bvid: str,
    page: int,
    segments: list[dict[str, Any]],
    metadata: dict[str, Any] | None = None,
) -> Path:
    normalized = normalize_segments(segments)
    if not normalized:
        raise ValueError("未检测到有效语音或时间戳字幕，未覆盖原文件。")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", bvid) or page < 1:
        raise ValueError("无效的课程或分集编号。")
    target_dir = transcripts_dir / bvid
    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = target_dir / f"p{page}.json"
    payload = {
        "bvid": bvid,
        "page": page,
        "metadata": metadata or {},
        "segments": normalized,
    }
    with tempfile.NamedTemporaryFile(dir=target_dir, delete=False) as tmp:
        temp_path = Path(tmp.name)
    try:
        temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temp_path.replace(out_path)
    finally:
        temp_path.unlink(missing_ok=True)
    return out_path


def load_transcript_file(path: Path | str) -> dict[str, Any]:
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8"))


class FasterWhisperTranscriber:
    """使用 faster-whisper 进行本地语音转写，优先 GPU，失败安全回退 CPU。"""

    def _load_model(
        self, source: str, device: str, compute_type: str,
        notify: Callable[[str, int, str], None],
    ) -> Any:
        from faster_whisper import WhisperModel  # type: ignore

        notify("loading_model", 5, f"加载 Whisper 模型 ({source} · {device})...")
        return WhisperModel(source, device=device, compute_type=compute_type)

    def _detect_cuda(self) -> bool:
        try:
            import ctranslate2  # type: ignore

            if ctranslate2.get_cuda_device_count() <= 0:
                return False
        except Exception:
            return False
        if os.name == "nt":
            try:
                ctypes.WinDLL("cublas64_12.dll")
            except OSError:
                return False
        return True

    def transcribe(
        self,
        audio_path: Path,
        model_size: str = "small",
        device: str = "auto",
        hf_endpoint: str = "",
        model_path: str = "",
        progress_callback: Callable[[str, int, str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        terminology: str = "",
    ) -> TranscriptionResult:
        if cancel_check and cancel_check():
            raise TranscriptionCancelledError("转写启动前已取消。")

        if hf_endpoint and hf_endpoint.strip():
            os.environ["HF_ENDPOINT"] = hf_endpoint.strip()

        audio = Path(audio_path)
        if not audio.is_file():
            raise FileNotFoundError(f"音频文件不存在: {audio}")

        t0 = time.perf_counter()
        fallback_reason = ""
        chosen_device = device
        if chosen_device == "auto":
            chosen_device = "cuda" if self._detect_cuda() else "cpu"

        compute_type = "float16" if chosen_device == "cuda" else "int8"
        custom_dir = model_path.strip() if model_path else ""
        if custom_dir and not Path(custom_dir).is_dir():
            raise FileNotFoundError("指定的本地 Whisper 模型目录不存在，请检查路径或清空该设置。")
        model_source = custom_dir or model_size

        def _notify(stage: str, pct: int, detail: str) -> None:
            if progress_callback:
                progress_callback(stage, pct, detail)

        def _run_with_device(dev: str, ctype: str) -> tuple[list[dict[str, Any]], Any]:
            model = self._load_model(model_source, dev, ctype, _notify)
            if cancel_check and cancel_check():
                raise TranscriptionCancelledError("模型加载完成后任务已取消。")
            segments_iter, info_obj = model.transcribe(
                audio_array,
                vad_filter=True,
                beam_size=5,
                **({"hotwords": terminology, "condition_on_previous_text": False} if terminology else {}),
            )
            total_dur = max(1.0, float(getattr(info_obj, "duration", 0.0) or 0.0))
            _notify("transcribing", 10, f"开始转写（总时长 {format_timestamp(total_dur)}）")
            collected: list[dict[str, Any]] = []
            for seg in segments_iter:
                if cancel_check and cancel_check():
                    raise TranscriptionCancelledError("转写过程中任务已取消。")
                collected.append({"start": seg.start, "end": seg.end, "text": seg.text})
                pct = min(98, max(10, int(10 + 88 * (float(seg.end) / total_dur))))
                _notify(
                    "transcribing",
                    pct,
                    f"转写中 {format_timestamp(float(seg.end))} / {format_timestamp(total_dur)}",
                )
            return collected, info_obj

        audio_array = decode_audio_ffmpeg(audio)
        if cancel_check and cancel_check():
            raise TranscriptionCancelledError("音频解码完成后任务已取消。")
        try:
            seg_list, info = _run_with_device(chosen_device, compute_type)
        except TranscriptionCancelledError:
            raise
        except Exception as exc:
            if chosen_device == "cuda":
                fallback_reason = f"CUDA 转写失败已回退 CPU: {exc}"
                chosen_device = "cpu"
                compute_type = "int8"
                seg_list, info = _run_with_device("cpu", "int8")
            else:
                raise

        elapsed = round(time.perf_counter() - t0, 3)
        normalized = normalize_segments(seg_list)
        if not normalized:
            raise RuntimeError("未检测到可识别的语音，请检查音频内容。")
        _notify("transcribing", 99, f"转写完成，共 {len(normalized)} 段（耗时 {elapsed}s）")
        return TranscriptionResult(
            segments=normalized,
            device_used=chosen_device,
            compute_type=compute_type,
            elapsed_sec=elapsed,
            audio_duration_sec=round(float(getattr(info, "duration", 0.0) or 0.0), 3),
            language=str(getattr(info, "language", "") or ""),
            fallback_reason=fallback_reason,
        )


class SubprocessWhisperTranscriber:
    """在独立子进程运行 Whisper 转写，支持 8 秒连通性预检与毫秒级强制终止取消。"""

    def __init__(self, worker_module: str = "app.core.whisper_worker", python_exe: str | None = None) -> None:
        self.worker_module = worker_module
        self.python_exe = python_exe or sys.executable

    def transcribe(
        self,
        audio_path: Path,
        model_size: str = "small",
        device: str = "auto",
        hf_endpoint: str = "",
        model_path: str = "",
        progress_callback: Callable[[str, int, str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        terminology: str = "",
    ) -> TranscriptionResult:
        if cancel_check and cancel_check():
            raise TranscriptionCancelledError("转写启动前已取消。")

        audio = Path(audio_path)
        if not audio.is_file():
            raise FileNotFoundError(f"音频文件不存在: {audio}")

        cmd = [
            self.python_exe,
            "-m",
            self.worker_module,
            "--audio",
            str(audio),
            "--model-size",
            model_size,
            "--device",
            device,
            "--hf-endpoint",
            hf_endpoint or "",
            "--model-path",
            model_path or "",
        ]
        if terminology:
            cmd.extend(["--terminology", terminology])
        env = dict(os.environ)
        env.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )

        lines_q: queue.Queue[str | None] = queue.Queue()
        stderr_tail: deque[str] = deque(maxlen=2)

        # yt-dlp/Whisper 依赖可能大量写入进度日志。与 stdout 并发排空管道，
        # 否则 stderr 填满后子进程会永久阻塞，无法再发送结果。
        def _drain_stderr() -> None:
            assert proc.stderr is not None
            with proc.stderr:
                for chunk in iter(lambda: proc.stderr.read(2048), ""):
                    stderr_tail.append(chunk)

        def _reader() -> None:
            assert proc.stdout is not None
            try:
                with proc.stdout:
                    for line in proc.stdout:
                        lines_q.put(line)
            finally:
                lines_q.put(None)

        t_reader = threading.Thread(target=_reader, daemon=True)
        t_err = threading.Thread(target=_drain_stderr, daemon=True)
        t_reader.start()
        t_err.start()

        result_payload: dict[str, Any] | None = None
        error_msg = ""
        eof_reached = False

        try:
            while not eof_reached:
                if cancel_check and cancel_check():
                    proc.terminate()
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2.0)
                    raise TranscriptionCancelledError("用户取消了本地转写任务。")

                try:
                    line = lines_q.get(timeout=0.2)
                except queue.Empty:
                    continue

                if line is None:
                    eof_reached = True
                    break

                raw = line.strip()
                if not raw:
                    continue
                try:
                    ev = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                if not isinstance(ev, dict):
                    continue
                ev_type = ev.get("type")
                if ev_type == "progress" and progress_callback:
                    progress_callback(
                        str(ev.get("stage") or "transcribing"),
                        int(ev.get("pct") or 0),
                        str(ev.get("detail") or ""),
                    )
                elif ev_type == "result":
                    result_payload = ev
                elif ev_type == "error":
                    error_msg = str(ev.get("message") or "转写子进程报错")

            rc = proc.wait(timeout=5.0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)
            t_reader.join(timeout=0.5)
            t_err.join(timeout=0.5)

        if error_msg:
            raise RuntimeError(error_msg)
        if rc != 0 or result_payload is None:
            tail = "".join(stderr_tail).strip()[-400:]
            raise RuntimeError(f"转写子进程异常退出 (exit={rc}) {tail}".strip())

        segments = normalize_segments(result_payload.get("segments") or [])
        if not segments:
            raise RuntimeError("转写子进程未返回有效语音片段。")
        return TranscriptionResult(
            segments=segments,
            device_used=str(result_payload.get("device_used") or "cpu"),
            compute_type=str(result_payload.get("compute_type") or "int8"),
            elapsed_sec=float(result_payload.get("elapsed_sec") or 0.0),
            audio_duration_sec=float(result_payload.get("audio_duration_sec") or 0.0),
            language=str(result_payload.get("language") or ""),
            fallback_reason=str(result_payload.get("fallback_reason") or ""),
        )
