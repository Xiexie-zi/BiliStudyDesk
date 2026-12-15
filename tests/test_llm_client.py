from __future__ import annotations

import httpx
import pytest

from app.core import llm_client
from app.core.config import AppSettings


@pytest.fixture
def settings() -> AppSettings:
    return AppSettings(
        llm_base_url="https://service.invalid/v1/",
        llm_api_key="test-private-token",
        llm_model="demo",
        bilibili_cookie_text="SESSDATA=private-cookie",
    )


@pytest.mark.parametrize(("field", "value", "message"), [
    ("llm_api_key", " ", "API Key"),
    ("llm_api_key", "Bearer test-private-token", "API Key"),
    ("llm_api_key", "abc\r\nxyz", "API Key"),
    ("llm_model", "  ", "模型名称"),
    ("llm_base_url", "", "接口地址"),
    ("llm_base_url", "file:///test", "接口地址"),
    ("llm_base_url", "https://user:private@service.invalid/v1", "接口地址"),
    ("llm_base_url", "https://service.invalid/v1?key=private", "接口地址"),
    ("llm_base_url", "https://service.invalid/v1#private", "接口地址"),
    ("llm_base_url", "http://service.invalid/v1", "HTTPS"),
    ("llm_base_url", "http://service.invalid:65536", "接口地址"),
    ("llm_base_url", "https://[bad", "接口地址"),
])
def test_invalid_config_fails_before_dispatch(settings, monkeypatch, field, value, message):
    setattr(settings, field, value)
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("无效配置不应联网"))
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: pytest.fail("无效配置不应联网"))
    with pytest.raises(ValueError, match=message) as exc:
        llm_client.test_model_connection(settings)
    assert "private" not in str(exc.value)
    if field != "llm_model":
        with pytest.raises(ValueError, match=message):
            llm_client.list_models(settings)


@pytest.mark.parametrize("suffix", ["", "/", "/chat/completions", "/chat/completions/"])
def test_model_listing_preserves_base_and_order_without_chat_or_model_name(settings, monkeypatch, suffix):
    base = "https://service.invalid/custom/v1"
    settings.llm_base_url = f" {base}{suffix} "
    settings.llm_model = ""
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return httpx.Response(200, json={"data": [
            {"id": "second"}, {"id": " first "}, {"id": "second "},
            None, {}, {"id": 42}, {"id": " "}, {"id": "x\nbroken"},
        ]})

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("列模型时不应发起对话"))
    assert llm_client.model_base_url(settings.llm_base_url) == base
    assert llm_client.list_models(settings) == ["second", "first"]
    assert len(calls) == 1
    endpoint, request = calls[0]
    assert endpoint == base + "/models"
    assert request["headers"] == {"Authorization": f"Bearer {settings.llm_api_key}"}
    assert request["timeout"] > 0
    assert settings.bilibili_cookie_text not in str(request)


@pytest.mark.parametrize(("reply", "message"), [
    (httpx.TimeoutException("private timeout"), "超时"),
    (httpx.Response(401, text="private"), "401.*API Key"),
    (httpx.Response(404, text="private"), "不支持.*404"),
    (httpx.Response(200, text="private"), "格式"),
    (httpx.Response(200, json={"data": "private"}), "格式"),
    (httpx.Response(200, json={"data": []}), "未获取"),
])
def test_unavailable_listing_allows_manual_test_without_exposing_details(settings, monkeypatch, reply, message):
    def get(*args, **kwargs):
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(httpx, "get", get)
    with pytest.raises(RuntimeError, match=message) as exc:
        llm_client.list_models(settings)
    assert "手动填写" in str(exc.value)
    assert "private" not in str(exc.value) and "service.invalid" not in str(exc.value)
    ok = httpx.Response(200, json={"choices": [{"message": {"content": '{"ok":true}'}}]})
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: ok)
    assert llm_client.test_model_connection(settings)["model"] == settings.llm_model


@pytest.mark.parametrize("suffix", ["", "/", "/chat/completions", "/chat/completions/"])
def test_probe_uses_same_chat_endpoint_and_sends_only_fixed_message(settings, monkeypatch, suffix):
    settings.llm_base_url = "http://127.0.0.1:8000/v1" + suffix
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        content = '```json\n{"ok": true}\n```'
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(httpx, "post", post)
    result = llm_client.test_model_connection(settings)
    assert result["model"] == settings.llm_model
    assert isinstance(result["latency_ms"], int) and result["latency_ms"] >= 0
    assert len(calls) == 1
    endpoint, request = calls[0]
    assert endpoint == "http://127.0.0.1:8000/v1/chat/completions"
    assert request["headers"]["Authorization"] == f"Bearer {settings.llm_api_key}"
    assert request["json"] == {
        "model": "demo", "messages": [{"role": "user", "content": '请只返回 JSON 对象 {"ok":true}。'}]
    }
    assert settings.bilibili_cookie_text not in str(request)
    assert request["timeout"] > 0


@pytest.mark.parametrize(("reply", "message"), [
    (httpx.TimeoutException("private timeout"), "超时"),
    (httpx.ConnectError("private endpoint"), "网络"),
    (RuntimeError("private token"), "请求失败"),
    (httpx.Response(401, text="private"), "401.*API Key"),
    (httpx.Response(404, text="private"), "404.*接口地址"),
    (httpx.Response(429, text="private"), "429.*额度"),
    (httpx.Response(503, text="private"), "503"),
    (httpx.Response(200, text="private"), "格式"),
    (httpx.Response(200, json={"choices": []}), "格式"),
    (httpx.Response(200, json={"choices": [{"message": {"content": None}}]}), "有效文本"),
    (httpx.Response(200, json={"choices": [{"message": {"content": " "}}]}), "有效文本"),
])
def test_chat_errors_keep_diagnostics_but_hide_sensitive_values(settings, monkeypatch, reply, message):
    def post(*args, **kwargs):
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(httpx, "post", post)
    with pytest.raises(RuntimeError, match=message) as exc:
        llm_client.chat_completion(settings, [{"role": "user", "content": "private subtitle"}])
    assert "private" not in str(exc.value) and "service.invalid" not in str(exc.value)


@pytest.mark.parametrize("content", ["private", '["private"]', '{"ok": 1}', '{"ok": false}', '{"other": true}'])
def test_probe_rejects_unexpected_success_body(settings, monkeypatch, content):
    response = httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: response)
    with pytest.raises(RuntimeError, match="JSON") as exc:
        llm_client.test_model_connection(settings)
    assert "private" not in str(exc.value)
