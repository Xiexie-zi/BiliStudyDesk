from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, get_args

# 屏蔽 Windows 下未开启开发者模式时的 huggingface_hub 软链接提示
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


DEMO_BVID = "BV1DemoQueue"  # 仅供内置离线示例使用，不对应站点资源。
DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[2]
REPO_SKILLS_DIR = DEFAULT_PROJECT_ROOT / "skills"
ApiProtocol = Literal["openai_compatible", "openai_responses", "anthropic", "gemini", "ollama", "local_openai"]
API_PROTOCOLS = frozenset(get_args(ApiProtocol))


@dataclass(frozen=True)
class AppPaths:
    root: Path
    data_dir: Path
    db_path: Path
    audio_dir: Path
    transcripts_dir: Path
    exports_dir: Path
    secrets_dir: Path

    @classmethod
    def from_root(cls, root: Path | str | None = None) -> "AppPaths":
        base = Path(root) if root is not None else Path(
            os.environ.get("BILISTUDY_HOME", str(DEFAULT_PROJECT_ROOT))
        )
        base = base.resolve()
        data_dir = base / "data"
        return cls(
            root=base,
            data_dir=data_dir,
            db_path=data_dir / "app.db",
            audio_dir=data_dir / "audio",
            transcripts_dir=data_dir / "transcripts",
            exports_dir=data_dir / "exports",
            secrets_dir=data_dir / "secrets",
        )

    def ensure_dirs(self) -> None:
        for d in (
            self.data_dir,
            self.audio_dir,
            self.transcripts_dir,
            self.exports_dir,
            self.secrets_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)


@dataclass
class AppSettings:
    provider_mode: str = "local_extractive"
    # 切到字幕或内置 Qwen 后也保留原密钥绑定的协议，防止通过中间模式跨服务复用。
    llm_last_protocol: str = "openai_compatible"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_api_key: str = field(default="", repr=False)
    llm_key_revision: str = ""
    llm_structured: bool = False
    bilibili_cookie_path: str = ""
    bilibili_cookie_text: str = field(default="", repr=False)
    whisper_model_size: str = "small"
    whisper_device: str = "auto"  # "auto" | "cuda" | "cpu"
    hf_endpoint: str = ""
    whisper_model_path: str = ""
    request_delay_sec: float = 1.5
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def llm_protocol(self) -> str:
        return self.provider_mode if self.provider_mode in API_PROTOCOLS else self.llm_last_protocol

    @property
    def model_revision(self) -> str:
        fields = [self.provider_mode, self.llm_protocol, self.llm_base_url, self.llm_model,
                  self.llm_structured, self.llm_key_revision, bool(self.llm_api_key)]
        return hashlib.sha256(json.dumps(fields).encode()).hexdigest()[:16]

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "provider_mode": self.provider_mode,
            "model_revision": self.model_revision,
            "llm_protocol": self.llm_protocol,
            "llm_base_url": self.llm_base_url,
            "llm_model": self.llm_model,
            "llm_structured": self.llm_structured,
            "has_llm_api_key": bool(self.llm_api_key.strip()),
            "llm_api_key_masked": _mask_secret(self.llm_api_key) if self.llm_api_key else "",
            "has_bilibili_cookie": bool(self.bilibili_cookie_path.strip() or self.bilibili_cookie_text.strip()),
            "bilibili_cookie_path": self.bilibili_cookie_path,
            "whisper_model_size": self.whisper_model_size,
            "whisper_device": self.whisper_device,
            "hf_endpoint": self.hf_endpoint,
            "whisper_model_path": self.whisper_model_path,
            "request_delay_sec": self.request_delay_sec,
        }


def _mask_secret(value: str) -> str:
    v = value.strip()
    if len(v) <= 8:
        return "***"
    return f"{v[:3]}***{v[-3:]}"


_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)((?:x-goog-api-key|x-api-key)\s*[:=]\s*)[^\s,;\"']+"), r"\1[REDACTED]"),
    (re.compile(r"\bAIza[\w-]{24,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(cookie\s*[:=]\s*)[^\r\n]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(SESSDATA\s*=)[^;\s\r\n]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(bili_jct\s*=)[^;\s\r\n]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(DedeUserID\s*=)[^;\s\r\n]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(DedeUserID__ckMd5\s*=)[^;\s\r\n]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(ac_time_value\s*=)[^;\s\r\n]+"), r"\1[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"), "[REDACTED_API_KEY]"),
]


def redact_secrets(text: str, extra_secrets: list[str] | None = None) -> str:
    """脱敏文本中的 API Key、B 站会话 Cookie 等敏感凭据。"""
    if not text:
        return ""
    out = text
    if extra_secrets:
        for secret in extra_secrets:
            s = (secret or "").strip()
            if len(s) >= 6:
                out = out.replace(s, "[REDACTED]")
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out
