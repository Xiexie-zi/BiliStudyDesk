from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

from app.core import local_notes
from app.core.config import API_PROTOCOLS, AppSettings, redact_secrets
from app.core.model_protocols import (
    GEMINI_MODEL, LOCAL_APIS, LOOPBACK, chat_request, chat_text, model_base_url, model_names, request_headers,
)


def _validate_endpoint_and_key(settings: AppSettings) -> None:
    if settings.llm_protocol not in API_PROTOCOLS:
        raise ValueError("不支持此模型接口协议，请重新选择。")
    raw = settings.llm_base_url.strip()
    try:
        url = urlsplit(raw)
        valid = (
            url.scheme in {"http", "https"} and url.hostname and url.port != 0
            and url.username is None and raw.isprintable()
            and not re.search(r"[\s\\?#{}<>]", raw)
            and raw == redact_secrets(raw, [settings.llm_api_key, settings.bilibili_cookie_text])
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("请填写有效的 HTTP(S) 模型接口地址，不要包含登录信息、查询参数或片段。")
    local_api = settings.llm_protocol in LOCAL_APIS
    if local_api and url.hostname not in LOOPBACK:
        raise ValueError("本机接口只接受 localhost、127.0.0.1 或 [::1] 地址。")
    if url.scheme != "https" and url.hostname not in LOOPBACK:
        raise ValueError("远程模型接口地址必须使用 HTTPS，避免密钥和字幕明文传输。")
    key = settings.llm_api_key.strip()
    if not key:
        if local_api:
            return
        raise ValueError("请先填写 API Key，或选择本机模型。")
    if not key.isascii() or not key.isprintable() or " " in key:
        raise ValueError("API Key 格式无效，请仅粘贴密钥，不要包含 Bearer 前缀或空白字符。")


def validate_model_name(settings: AppSettings) -> None:
    model = settings.llm_model.strip()
    if not model or not model.isprintable():
        raise ValueError("请填写模型名称。")
    if model == settings.llm_api_key.strip() or model != redact_secrets(
        model, [settings.llm_api_key, settings.bilibili_cookie_text]
    ):
        raise ValueError("模型名称疑似包含凭据，请检查填写位置。")
    if settings.llm_protocol == "gemini" and not GEMINI_MODEL.fullmatch(model.removeprefix("models/")):
        raise ValueError("Gemini 模型名称无效，请从列表选择或填写模型 ID。")


def validate_model_settings(settings: AppSettings) -> None:
    """调用前也校验已保存的配置，兼容旧数据库和直接调用。"""
    _validate_endpoint_and_key(settings)
    validate_model_name(settings)


def _status_error(status: int) -> RuntimeError:
    hint = {
        400: "请核对协议和模型名称。若已开启 JSON Schema，请检查服务是否支持。",
        401: "认证失败，请检查 API Key。",
        402: "请检查模型服务的余额或可用额度。",
        403: "没有访问权限，请检查 API Key 和模型授权。",
        404: "找不到接口或模型，请检查接口地址和模型名称。",
        413: "请求内容过长，请缩短输入或选择更大上下文的模型。",
        429: "请求受限，请检查额度或稍后重试。",
    }.get(status, "请检查接口配置或稍后重试。")
    return RuntimeError(f"模型服务返回 HTTP {status}，{hint}")


def _request_json(settings: AppSettings, path: str, body: dict[str, Any] | None = None) -> Any:
    endpoint = model_base_url(settings.llm_base_url, settings.llm_protocol) + path
    headers = request_headers(settings)
    loopback = urlsplit(endpoint).hostname in LOOPBACK
    options = {"headers": headers, "trust_env": not loopback}
    # 网络异常和服务端的错误正文可能回显地址、密钥或字幕。只显示可操作的固定提示。
    try:
        if body is None:
            response = httpx.get(endpoint, timeout=15.0, **options)
        else:
            headers["Content-Type"] = "application/json"
            response = httpx.post(endpoint, json=body, timeout=180.0 if loopback else 90.0, **options)
    except httpx.TimeoutException:
        raise RuntimeError("模型服务请求超时，请检查网络或稍后重试。") from None
    except httpx.RequestError:
        if settings.llm_protocol in LOCAL_APIS:
            raise RuntimeError("无法连接本机模型，请先启动模型服务，再核对端口和接口地址。") from None
        raise RuntimeError("无法连接模型服务，请检查接口地址、网络和代理设置。") from None
    except Exception:
        raise RuntimeError("模型请求失败，请检查接口配置。") from None
    if not response.is_success:
        if body is None and response.status_code in {400, 404, 405, 501}:
            raise RuntimeError(f"该服务可能不支持列出模型（HTTP {response.status_code}）。")
        raise _status_error(response.status_code)
    try:
        return response.json()
    except (ValueError, RecursionError):
        raise RuntimeError("模型服务响应格式异常，未返回有效 JSON。") from None


def list_models(settings: AppSettings) -> list[str]:
    """仅查询模型列表，不要求已选定模型，也不发起对话。"""
    _validate_endpoint_and_key(settings)
    protocol = settings.llm_protocol
    path = "/api/tags" if protocol == "ollama" else "/models"
    models: dict[str, None] = {}
    # 仅相对于原服务拼接分页参数，不跟随服务端返回的任意下一页 URL。
    seen = set()
    for _ in range(10):
        try:
            result = _request_json(settings, path)
        except RuntimeError as exc:
            raise RuntimeError(f"{exc}也可以手动填写模型名称并测试连接。") from None
        for name in model_names(protocol, result):
            if name != settings.llm_api_key and name == redact_secrets(name, [settings.llm_api_key, settings.bilibili_cookie_text]):
                models[name] = None
        if protocol == "gemini":
            key, token = "pageToken", result.get("nextPageToken")
        elif protocol == "anthropic" and result.get("has_more"):
            key, token = "after_id", result.get("last_id")
        else:
            break
        if not isinstance(token, str) or not token or token in seen:
            break
        seen.add(token)
        path = "/models?" + urlencode({key: token})
    if not models:
        raise RuntimeError("未获取到可用模型，可手动填写模型名称并测试连接。")
    return list(models)


def chat_completion(settings: AppSettings, messages: list[dict[str, str]], *, schema: dict | None = None) -> str:
    validate_model_settings(settings)
    path, body = chat_request(settings, messages, schema)
    return chat_text(settings.llm_protocol, _request_json(settings, path, body))


def parse_model_json(raw_text: str) -> dict[str, Any]:
    text = re.sub(r"^\s*<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    if not text.startswith("{"):
        fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
        if fence:
            text = fence.group(1)
    try:
        result = json.loads(text)
    except (ValueError, RecursionError):
        raise ValueError("模型未返回有效 JSON，请检查提示词和模型输出。") from None
    if not isinstance(result, dict):
        raise ValueError("模型结果应为 JSON 对象。")
    return result


def test_model_connection(settings: AppSettings) -> dict[str, Any]:
    """仅用固定短消息验证对话接口和 JSON 输出，不读取课程或提示词。"""
    start = time.perf_counter()
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}},
              "required": ["ok"], "additionalProperties": False}
    messages = [{"role": "user", "content": '请只返回 JSON 对象 {"ok":true}。'}]
    if settings.provider_mode == "local_qwen":
        model = local_notes.NAME
        content = local_notes.generate(messages, schema, lambda: False)
    else:
        model = settings.llm_model
        content = chat_completion(settings, messages, schema=schema if settings.llm_structured else None)
    try:
        result = parse_model_json(content)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from None
    if result.get("ok") is not True:
        raise RuntimeError("模型已响应，但未按要求返回自检结果，请检查模型的 JSON 输出能力。")
    return {"model": model, "latency_ms": round((time.perf_counter() - start) * 1000)}
