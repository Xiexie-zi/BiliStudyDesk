"""各模型 HTTP 协议的请求和响应转换。这里不发网络请求，也不记录原始请求。"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from app.core.config import AppSettings

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
LOCAL_APIS = {"ollama", "local_openai"}
_SUFFIXES = {
    "openai_compatible": "/chat/completions",
    "local_openai": "/chat/completions",
    "openai_responses": "/responses",
    "anthropic": "/messages",
    "ollama": "/api/chat",
}
GEMINI_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def model_base_url(value: str, protocol: str = "openai_compatible") -> str:
    """去除完整调用路径，保留代理的版本号和自定义前缀。"""
    base = value.strip().rstrip("/")
    path = urlsplit(base).path
    if protocol == "gemini":
        return re.sub(r"/models/[^/]+:generateContent$", "", base) if path else base
    suffix = _SUFFIXES[protocol]
    if path.endswith(suffix):
        return base.removesuffix(suffix).rstrip("/")
    if protocol == "anthropic" and not re.search(r"/v\d+(?:beta)?$", path):
        # Anthropic SDK 公布的 Base URL 往往省略 /v1，也允许粘贴完整 /v1/messages。
        return base + "/v1"
    if protocol == "ollama" and path.endswith("/api"):
        return base.removesuffix("/api")
    return base


def endpoint_identity(settings: AppSettings) -> tuple[str, str]:
    try:
        return settings.llm_protocol, model_base_url(settings.llm_base_url, settings.llm_protocol)
    except (ValueError, KeyError):
        raise ValueError("请检查模型接口地址和协议。") from None


def request_headers(settings: AppSettings) -> dict[str, str]:
    key = settings.llm_api_key.strip()
    if settings.llm_protocol == "anthropic":
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    if settings.llm_protocol == "gemini":
        return {"x-goog-api-key": key}
    return {"Authorization": f"Bearer {key}"} if key else {}


def model_names(protocol: str, data: Any) -> list[str]:
    key = "models" if protocol in {"ollama", "gemini"} else "data"
    rows = data.get(key) if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise RuntimeError("模型列表格式不兼容，可手动填写模型名称并测试连接。")
    names = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if protocol == "gemini":
            methods = row.get("supportedGenerationMethods")
            if methods is not None and (not isinstance(methods, list) or "generateContent" not in methods):
                continue
            name = row.get("name")
            if isinstance(name, str):
                name = name.removeprefix("models/")
                if not GEMINI_MODEL.fullmatch(name):
                    continue
        elif protocol == "ollama":
            name = row.get("name") or row.get("model")
        else:
            name = row.get("id")
        if isinstance(name, str) and (name := name.strip()) and name.isprintable():
            names.append(name)
    return names


def _claude_schema(value: Any) -> Any:
    # 部分 Messages 服务不支持数组长度约束，段数上下限仍由笔记校验器检查。
    if isinstance(value, dict):
        return {k: _claude_schema(v) for k, v in value.items() if k not in {"minItems", "maxItems"}}
    if isinstance(value, list):
        return [_claude_schema(v) for v in value]
    return value


def chat_request(settings: AppSettings, messages: list[dict[str, str]], schema: dict | None) -> tuple[str, dict]:
    protocol, model = settings.llm_protocol, settings.llm_model.strip()
    if protocol in {"anthropic", "gemini"}:
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        turns = [m for m in messages if m["role"] != "system"]
        if protocol == "anthropic":
            body = {"model": model, "messages": turns, "max_tokens": 4096}
            if system:
                body["system"] = system
            if schema is not None:
                body["output_config"] = {"format": {"type": "json_schema", "schema": _claude_schema(schema)}}
        else:
            contents = [{"role": "model" if m["role"] == "assistant" else "user",
                         "parts": [{"text": m["content"]}]} for m in turns]
            body = {"contents": contents}
            if system:
                body["systemInstruction"] = {"parts": [{"text": system}]}
            if schema is not None:
                body["generationConfig"] = {"responseMimeType": "application/json", "responseJsonSchema": schema}
            return "/models/" + model.removeprefix("models/") + ":generateContent", body
    elif protocol == "openai_responses":
        body = {"model": model, "input": messages, "store": False}
        if schema is not None:
            body["text"] = {"format": {"type": "json_schema", "name": "video_notes",
                                       "strict": True, "schema": schema}}
    elif protocol == "ollama":
        body = {"model": model, "messages": messages, "stream": False, "format": schema or "json"}
    else:
        body = {"model": model, "messages": messages}
        if schema is not None:
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "video_notes", "strict": True, "schema": schema,
            }}
    return _SUFFIXES[protocol], body


def _text_parts(parts: list[dict], kind: str | None) -> str:
    # 不将推理、工具调用或安全拒答当成正文。
    return "".join(part["text"] for part in parts if isinstance(part, dict)
                   and (kind is None or part.get("type") == kind) and not part.get("thought")
                   and isinstance(part.get("text"), str))


def chat_text(protocol: str, data: Any) -> str:
    try:
        if protocol == "openai_responses":
            if data.get("status", "completed") != "completed":
                raise RuntimeError("模型响应未完成，请检查模型限制和输出长度。")
            content = "".join(_text_parts(msg["content"], "output_text")
                              for msg in data["output"] if msg.get("type") == "message")
        elif protocol == "anthropic":
            if data.get("stop_reason") in {"max_tokens", "refusal", "pause_turn"}:
                raise RuntimeError("Claude 未完成输出，请检查内容和输出长度。")
            content = _text_parts(data["content"], "text")
        elif protocol == "gemini":
            candidate = data["candidates"][0]
            if candidate.get("finishReason", "STOP") != "STOP":
                raise RuntimeError("Gemini 未正常完成输出，请检查内容和模型限制。")
            content = _text_parts(candidate["content"]["parts"], None)
        elif protocol == "ollama":
            if data.get("done") is False or data.get("done_reason") == "length":
                raise RuntimeError("Ollama 输出不完整，请调整本机模型的上下文长度。")
            content = data["message"]["content"]
        else:
            choice = data["choices"][0]
            if choice.get("finish_reason") in {"length", "content_filter"}:
                raise RuntimeError("模型输出被截断或过滤，请检查内容和模型限制。")
            content = choice["message"]["content"]
            if isinstance(content, list):
                content = _text_parts(content, "text")
    except (TypeError, KeyError, IndexError, AttributeError):
        raise RuntimeError("模型响应格式异常，请核对所选 API 协议和服务地址。") from None
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("模型未返回有效文本，请检查模型和输出设置。")
    return content.strip()
