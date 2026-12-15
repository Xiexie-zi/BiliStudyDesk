"""可选本地 Qwen 推理。每次独立子进程，退出后释放 CPU 和内存。"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

RUNTIME = Path(sys.prefix) / "local_notes"
MODEL = RUNTIME / "qwen2.5-1.5b-instruct-q4_k_m.gguf"
NAME = "Qwen2.5-1.5B-Instruct · 本机"


def available() -> bool:
    return MODEL.is_file() and (RUNTIME / "llama_cpp").is_dir()


def check_runtime():
    if not available():
        raise ValueError("未安装本地 Qwen，请按 README 配置本机模型或选择兼容接口。")


def generate(messages, schema, stopped):
    check_runtime()
    payload = json.dumps({"messages": messages, "schema": schema}, ensure_ascii=False).encode()
    with subprocess.Popen(
        [sys.executable, "-I", str(Path(__file__).resolve())],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as worker:
        deadline = time.monotonic() + 300
        try:
            while True:
                if stopped():
                    raise RuntimeError("已取消本地总结。")
                if time.monotonic() >= deadline:
                    raise RuntimeError("本地总结超时，请减小字幕长度或更换模型。")
                try:
                    out, _ = worker.communicate(input=payload, timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    payload = None
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.communicate()
        if worker.returncode or not out:
            raise RuntimeError("本地 Qwen 推理失败，请检查模型文件、依赖和可用内存。")
        return out.decode("utf-8")


if __name__ == "__main__":
    sys.path.insert(0, str(RUNTIME))
    from llama_cpp import Llama

    request = json.load(sys.stdin.buffer)
    model = Llama(model_path=str(MODEL), n_ctx=8192, n_threads=6, verbose=False, chat_format="chatml")
    result = model.create_chat_completion(
        messages=request["messages"], temperature=0.0, max_tokens=1000,
        response_format={"type": "json_object", "schema": request["schema"]},
    )
    sys.stdout.buffer.write(result["choices"][0]["message"]["content"].encode("utf-8"))
