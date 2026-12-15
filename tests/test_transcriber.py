from __future__ import annotations

import json
from pathlib import Path

import os
import types
import sys
import pytest

from app.core.transcriber import (
    FasterWhisperTranscriber,
    SubprocessWhisperTranscriber,
    TranscriptionCancelledError,
    decode_audio_ffmpeg,
    load_transcript_file,
    parse_subtitle_text,
    save_transcript_file,
)


def _write_test_wav(path: Path, duration_sec: float = 0.5, sample_rate: int = 16000) -> Path:
    import wave

    n_frames = int(duration_sec * sample_rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)
    return path


def test_parse_srt_vtt_bcc_and_txt() -> None:
    srt = "1\n00:00:01,500 --> 00:00:04,000\n你好 FastAPI\n\n2\n00:00:05,000 --> 00:00:08,000\n第二句\n"
    segs_srt = parse_subtitle_text(srt, "srt")
    assert len(segs_srt) == 2
    assert segs_srt[0]["start"] == 1.5
    assert segs_srt[0]["text"] == "你好 FastAPI"

    vtt = "WEBVTT\n\n00:01.200 --> 00:03.500\n<b>依赖注入</b>\n"
    segs_vtt = parse_subtitle_text(vtt, "vtt")
    assert len(segs_vtt) == 1
    assert segs_vtt[0]["text"] == "依赖注入"

    bcc = json.dumps({"body": [{"from": 2.0, "to": 5.0, "content": "B站 BCC 字幕"}]})
    segs_bcc = parse_subtitle_text(bcc, "bcc")
    assert len(segs_bcc) == 1
    assert segs_bcc[0]["start"] == 2.0

    txt = "[01:05] 路由模块拆分\n[02:10] Pydantic 校验"
    segs_txt = parse_subtitle_text(txt, "txt")
    assert len(segs_txt) == 2
    assert segs_txt[0]["start"] == 65.0
    assert segs_txt[1]["start"] == 130.0


def test_save_and_load_transcript_roundtrip(tmp_path: Path) -> None:
    out = save_transcript_file(
        tmp_path,
        "BV1TestRound1",
        3,
        [{"start": 10.0, "end": 15.0, "text": "测试片段"}],
        metadata={"source": "bilibili_human"},
    )
    loaded = load_transcript_file(out)
    assert loaded["bvid"] == "BV1TestRound1"
    assert loaded["page"] == 3
    assert loaded["segments"][0]["id"] == 1
    assert loaded["segments"][0]["text"] == "测试片段"


def test_decode_audio_ffmpeg_outputs_16k_mono_float32(tmp_path: Path) -> None:
    import numpy as np

    wav = _write_test_wav(tmp_path / "real.wav", duration_sec=0.5, sample_rate=44100)
    arr = decode_audio_ffmpeg(wav, sample_rate=16000)
    assert isinstance(arr, np.ndarray)
    assert arr.dtype == np.float32
    assert arr.ndim == 1
    assert 7500 <= len(arr) <= 8500


def test_faster_whisper_cuda_fallback_to_cpu(tmp_path: Path, monkeypatch) -> None:
    import types
    import sys
    import numpy as np

    audio = _write_test_wav(tmp_path / "sample.wav")
    calls: list[tuple[str, str]] = []
    received_inputs: list[object] = []

    class FakeSeg:
        def __init__(self, start: float, end: float, text: str) -> None:
            self.start = start
            self.end = end
            self.text = text

    class FakeInfo:
        duration = 12.5
        language = "zh"

    class FakeWhisperModel:
        def __init__(self, model_size: str, device: str, compute_type: str) -> None:
            calls.append((device, compute_type))
            if device == "cuda":
                raise RuntimeError("cublas64_12.dll not found")

        def transcribe(self, audio_input, vad_filter: bool = True, beam_size: int = 5):
            received_inputs.append(audio_input)
            return [FakeSeg(0.0, 2.5, "CUDA 回退 CPU 转写成功")], FakeInfo()

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeWhisperModel))
    tr = FasterWhisperTranscriber()
    monkeypatch.setattr(tr, "_detect_cuda", lambda: True)

    res = tr.transcribe(audio, model_size="small", device="auto")
    assert calls == [("cuda", "float16"), ("cpu", "int8")]
    assert isinstance(received_inputs[0], np.ndarray) and received_inputs[0].dtype == np.float32
    assert res.device_used == "cpu"
    assert res.compute_type == "int8"
    assert "CUDA 转写失败已回退 CPU" in res.fallback_reason
    assert res.segments[0]["text"] == "CUDA 回退 CPU 转写成功"


def test_faster_whisper_progress_cancel_and_hf_endpoint(tmp_path: Path, monkeypatch) -> None:
    import numpy as np

    audio = _write_test_wav(tmp_path / "sample2.wav")
    custom_model_dir = tmp_path / "local_whisper"
    custom_model_dir.mkdir()
    loaded_sources: list[str] = []

    class FakeSeg:
        def __init__(self, start: float, end: float, text: str) -> None:
            self.start = start
            self.end = end
            self.text = text

    class FakeInfo:
        duration = 10.0
        language = "zh"

    class FakeWhisperModel:
        def __init__(self, model_source: str, device: str, compute_type: str) -> None:
            loaded_sources.append(model_source)

        def transcribe(self, audio_input, vad_filter: bool = True, beam_size: int = 5):
            assert isinstance(audio_input, np.ndarray) and audio_input.dtype == np.float32
            return [FakeSeg(0.0, 4.0, "第一段"), FakeSeg(4.0, 9.0, "第二段")], FakeInfo()

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeWhisperModel))
    assert os.environ.get("HF_HUB_DISABLE_SYMLINKS_WARNING") == "1"

    tr = FasterWhisperTranscriber()
    monkeypatch.setattr(tr, "_detect_cuda", lambda: False)
    progress_events: list[tuple[str, int]] = []

    res = tr.transcribe(
        audio,
        model_size="small",
        device="cpu",
        hf_endpoint="https://hf-mirror.com",
        model_path=str(custom_model_dir),
        progress_callback=lambda st, pct, _msg: progress_events.append((st, pct)),
    )
    assert loaded_sources[0] == str(custom_model_dir)
    assert os.environ.get("HF_ENDPOINT") == "https://hf-mirror.com"
    assert progress_events[0][0] == "loading_model"
    assert any(st == "transcribing" and pct >= 90 for st, pct in progress_events)
    assert len(res.segments) == 2

    # 在产出第一段后触发取消
    step = {"n": 0}

    def _cancel_after_first() -> bool:
        step["n"] += 1
        return step["n"] >= 5

    import pytest

    with pytest.raises(TranscriptionCancelledError):
        tr.transcribe(audio, model_size="small", device="cpu", cancel_check=_cancel_after_first)


def test_subprocess_transcriber_kills_blocked_worker_quickly(tmp_path: Path) -> None:
    import time
    import pytest

    audio = tmp_path / "slow.wav"
    audio.write_bytes(b"RIFF0000WAVE")

    # 用一个临时 Python 模块模拟卡在 5% 下载的 worker 子进程
    pkg_dir = tmp_path / "fake_mod"
    pkg_dir.mkdir()
    (pkg_dir / "slow_worker.py").write_text(
        "import json, sys, time\n"
        "sys.stdout.write(json.dumps({'type':'progress','stage':'loading_model','pct':5,'detail':'stuck'})+'\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )

    tr = SubprocessWhisperTranscriber(worker_module="slow_worker")
    # 通过 PYTHONPATH 注入临时模块路径
    old_pp = os.environ.get("PYTHONPATH", "")
    os.environ["PYTHONPATH"] = str(pkg_dir) + (os.pathsep + old_pp if old_pp else "")
    t0 = time.perf_counter()
    progress_seen: list[int] = []
    try:
        with pytest.raises(TranscriptionCancelledError):
            tr.transcribe(
                audio,
                progress_callback=lambda _st, pct, _d: progress_seen.append(pct),
                cancel_check=lambda: len(progress_seen) >= 1,
            )
    finally:
        if old_pp:
            os.environ["PYTHONPATH"] = old_pp
        else:
            os.environ.pop("PYTHONPATH", None)

    elapsed = time.perf_counter() - t0
    assert 5 in progress_seen
    assert elapsed < 3.0, f"强杀子进程耗时过长: {elapsed:.2f}s"


def test_detect_cuda_checks_cublas_dll_on_windows(monkeypatch) -> None:
    import ctypes
    import types

    monkeypatch.setitem(sys.modules, "ctranslate2", types.SimpleNamespace(get_cuda_device_count=lambda: 1))

    def _raise_missing(_name: str):
        raise OSError("cublas64_12.dll missing")

    monkeypatch.setattr(ctypes, "WinDLL", _raise_missing, raising=False)
    tr = FasterWhisperTranscriber()
    if os.name == "nt":
        assert tr._detect_cuda() is False


def test_transcript_replace_rejects_empty_or_damaged_content(tmp_path, monkeypatch):
    path = save_transcript_file(tmp_path, "BV1ApiTest01", 1, [{"start": 2, "text": "原始字幕"}])
    original = path.read_bytes()
    assert parse_subtitle_text(original.decode()) == load_transcript_file(path)["segments"]
    for damaged in ([], [{"start": float("inf"), "text": "新"}], [{"start": 1, "text": "  "}]):
        with pytest.raises(ValueError):
            save_transcript_file(tmp_path, "BV1ApiTest01", 1, damaged)
    monkeypatch.setattr(Path, "replace", lambda *_: pytest.fail("不应写入损坏的文件"))
    with pytest.raises(TypeError):
        save_transcript_file(tmp_path, "BV1ApiTest01", 1, [{"start": 0, "text": "新"}], {"bad": object()})
    assert path.read_bytes() == original
    assert list(path.parent.iterdir()) == [path]


def test_worker_drains_stderr_and_checks_exit_code(tmp_path, monkeypatch):
    import time

    audio = _write_test_wav(tmp_path / "test.wav")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    for rc in (0, 7):
        name = f"noisy_worker_{rc}"
        (tmp_path / f"{name}.py").write_text(
            "import json, sys\n"
            "sys.stderr.write('x' * 500000 + 'tail')\n"
            "print(json.dumps({'type':'result','segments':[{'start': 0, 'text':'ok'}]}))\n"
            f"sys.exit({rc})\n", encoding="utf-8"
        )
        tr = SubprocessWhisperTranscriber(worker_module=name)
        deadline = time.monotonic() + 5
        if rc:
            with pytest.raises(RuntimeError, match="exit=7.*tail"):
                tr.transcribe(audio, cancel_check=lambda: time.monotonic() > deadline)
        else:
            assert tr.transcribe(audio, cancel_check=lambda: time.monotonic() > deadline).segments[0]["text"] == "ok"


def test_invalid_local_model_never_downloads(tmp_path):
    audio = _write_test_wav(tmp_path / "test.wav")
    with pytest.raises(FileNotFoundError, match="模型目录"):
        FasterWhisperTranscriber().transcribe(audio, device="cpu", model_path=str(tmp_path / "missing"))


def test_worker_falls_back_when_cuda_fails_during_iteration(tmp_path, monkeypatch):
    from app.core.whisper_worker import WorkerTranscriber

    devices = []

    class Model:
        def __init__(self, source, device, **kwargs):
            self.device = device
            devices.append(device)

        def transcribe(self, *args, **kwargs):
            def segments():
                yield types.SimpleNamespace(start=0, end=1, text=self.device)
                if self.device == "cuda":
                    raise RuntimeError("CUDA failed while decoding")
            return segments(), types.SimpleNamespace(duration=2, language="zh")

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=Model))
    res = WorkerTranscriber().transcribe(_write_test_wav(tmp_path / "test.wav"), device="cuda")
    assert devices == ["cuda", "cpu"]
    assert [seg["text"] for seg in res.segments] == ["cpu"]
