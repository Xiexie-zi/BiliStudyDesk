"""使用合成内容验证各协议从设置到笔记的整个链路，禁止外部网络请求。"""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import llm_client, local_notes, model_protocols
from app.core.config import AppSettings
from app.main import create_app

KEY = "synthetic-private-key"
COOKIE = "SESSDATA=synthetic-session"
BASE = "http://127.0.0.1:12588/proxy/v1"
MODES = ["openai_compatible", "openai_responses", "anthropic", "gemini", "ollama", "local_openai"]
ROUTES = {
    "openai_compatible": "/chat/completions", "openai_responses": "/responses",
    "anthropic": "/messages", "gemini": "/models/demo:generateContent",
    "ollama": "/api/chat", "local_openai": "/chat/completions",
}
NOTE = {"summary": "队列先进先出",
        "points": [{"text": "队头出队", "segment_id": 1}]}


@pytest.fixture
def client(tmp_path, monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail("意外连接外网")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", deny)
    with TestClient(create_app(tmp_path, auto_recover=False), base_url="http://127.0.0.1") as c:
        yield c


def configuration(mode, **overrides):
    key = "" if mode in {"ollama", "local_openai"} else KEY
    return {"provider_mode": mode, "llm_base_url": BASE + ROUTES[mode] + "/", "llm_api_key": key,
            "llm_model": "demo", "llm_structured": True, **overrides}


def mock_reply(mode, value):
    text = value if isinstance(value, str) else json.dumps(value)
    if mode == "openai_responses":
        return {"output": [{"type": "reasoning"}, {"type": "message", "content": [
            {"type": "output_text", "text": text[:4]}, {"type": "output_text", "text": text[4:]}]}]}
    if mode == "anthropic":
        return {"content": [{"type": "thinking", "text": "skip"}, {"type": "text", "text": text}]}
    if mode == "gemini":
        return {"candidates": [{"content": {"parts": [{"thought": True, "text": "skip"}, {"text": text}]}}]}
    if mode == "ollama":
        return {"message": {"content": text}, "done": True}
    return {"choices": [{"message": {"content": text}}]}


def saved_episode(client):
    added = client.post("/api/courses/inbox", json={"raw_text": "BV1ApiTest01?p=2"}).json()
    cid = added["added_or_matched"][0]["course"]["id"]
    batch = client.post("/api/batches", json={
        "selections": [{"course_id": cid, "pages": [2]}], "selected_skills": ["saved_text_notes"],
    }).json()["batch"]
    eid = batch["items"][0]["episode_id"]
    client.post(f"/api/episodes/{eid}/import-subtitle",
                data={"subtitle_text": f"[00:08] 队头出队 {COOKIE}"}).raise_for_status()
    return f"/api/batches/{batch['id']}/run?sync=true", f"/api/episodes/{eid}/result", cid


def test_disabled_api_cannot_be_probed_from_saved_key(client):
    client.put("/api/settings", json=configuration("openai_compatible")).raise_for_status()
    client.put("/api/settings", json={"provider_mode": "local_extractive"}).raise_for_status()
    for path in ("models", "test-model"):
        result = client.post(f"/api/settings/{path}", json={})
        assert result.status_code == 400 and KEY not in result.text
    response = client.post("/api/settings/models", json={"provider_mode": "local_qwen"})
    assert response.status_code == 400
    assert not client.get("/api/model-calls").json()["calls"]


def test_replacing_key_with_same_mask_changes_revision_without_exposing_key(client):
    keys = ("sk-first-person-123", "sk-other-person-123")
    revisions = []
    for key in keys + keys[-1:]:
        response = client.put("/api/settings", json=configuration("openai_compatible", llm_api_key=key))
        settings = response.raise_for_status().json()["settings"]
        assert key not in response.text and "llm_key_revision" not in response.text
        revisions.append(settings["model_revision"])
    assert revisions[0] != revisions[1] == revisions[2]
    run, _, course = saved_episode(client)
    assert client.post(run + "&model_revision=" + revisions[0]).status_code == 409
    assert client.post(f"/api/courses/{course}/run-skill", json={"skill_key": "course-quality-evaluator", "model_revision": revisions[0]}).status_code == 409
    assert not client.get("/api/model-calls").json()["calls"]


def test_anthropic_base_url_supports_sdk_address_and_http_route():
    for root in ("https://api.anthropic.com", "https://example.invalid/anthropic"):
        for suffix in ("", "/", "/v1", "/v1/messages/"):
            assert model_protocols.model_base_url(root + suffix, "anthropic") == root + "/v1"


@pytest.mark.parametrize("mode", MODES)
def test_listing_probe_notes_cache_and_course_card(client, monkeypatch, mode):
    cfg = configuration(mode)
    run, result, cid = saved_episode(client)
    sent = []

    def check_auth(headers):
        if mode == "anthropic":
            assert headers["x-api-key"] == KEY and headers["anthropic-version"]
        elif mode == "gemini":
            assert headers["x-goog-api-key"] == KEY
        elif cfg["llm_api_key"]:
            assert headers["Authorization"] == "Bearer " + KEY
        else:
            assert "Authorization" not in headers
        assert COOKIE not in str(headers)

    def listing(url, **kwargs):
        assert url == BASE + ("/api/tags" if mode == "ollama" else "/models")
        assert kwargs["trust_env"] is False
        check_auth(kwargs["headers"])
        rows = {"data": [{"id": "demo"}, {"id": cfg["llm_api_key"]}, {"id": "demo"}]}
        if mode == "ollama":
            rows = {"models": [{"name": "demo"}, {"model": "demo"}]}
        if mode == "gemini":
            rows = {"models": [{"name": "models/demo", "supportedGenerationMethods": ["generateContent"]},
                               {"name": "models/embedding", "supportedGenerationMethods": ["embedContent"]}]}
        return httpx.Response(200, json=rows)

    def reply(url, **kwargs):
        assert url == BASE + ROUTES[mode]
        assert kwargs["trust_env"] is False
        check_auth(kwargs["headers"])
        body = kwargs["json"]
        assert COOKIE not in str(body) and KEY not in str(body)
        sent.append(body)
        data = [{"ok": True}, NOTE, "# 课程质量评估\n\n- [P2 00:08] 队头出队讲解清晰"]
        return httpx.Response(200, json=mock_reply(mode, data[len(sent) - 1]))

    monkeypatch.setattr(httpx, "get", listing)
    monkeypatch.setattr(httpx, "post", reply)
    before = client.get("/api/settings").json()
    assert client.post("/api/settings/models", json={**cfg, "llm_model": ""}).json() == {"models": ["demo"]}
    assert client.post("/api/settings/test-model", json=cfg).json()["model"] == "demo"
    assert client.get("/api/settings").json() == before and "队头" not in str(sent)
    saved = client.put("/api/settings", json={**cfg, "bilibili_cookie_text": COOKIE})
    assert saved.json()["settings"]["llm_protocol"] == mode and KEY not in saved.text and COOKIE not in saved.text
    assert client.post(run).json()["batch"]["status"] == "completed"
    assert client.get(result).json()["notes"]["points"][0]["start"] == 8
    client.put("/api/settings", json={"llm_base_url": BASE}).raise_for_status()
    assert client.post(run).json()["batch"]["status"] == "completed" and len(sent) == 2
    assert "队头出队" in str(sent[-1])
    for index, body in enumerate(sent):
        if mode == "openai_responses":
            assert body["store"] is False and "input" in body
            schema = body["text"]["format"]["schema"]
        elif mode == "anthropic":
            assert bool(body.get("system")) == bool(index) and body["max_tokens"] > 0
            assert body["messages"][0]["role"] == "user"
            schema = body["output_config"]["format"]["schema"]
        elif mode == "gemini":
            assert bool(body.get("systemInstruction")) == bool(index)
            assert body["contents"][0]["role"] == "user"
            schema = body["generationConfig"]["responseJsonSchema"]
        elif mode == "ollama":
            assert body["stream"] is False
            schema = body["format"]
        else:
            schema = body["response_format"]["json_schema"]["schema"]
        assert ("points" if index else "ok") in schema["properties"]
    report = client.post(f"/api/courses/{cid}/run-skill", json={"skill_key": "course-quality-evaluator"}).json()["report"]
    assert "课程质量评估" in report["output_markdown"]
    assert report["provider_used"].startswith(mode + ":demo@") and len(sent) == 3
    assert KEY not in client.get("/api/model-calls").text


def test_same_base_different_protocol_requires_key_and_invalidates_cache(client, monkeypatch):
    run, result, _ = saved_episode(client)
    sent = []

    def reply(url, **kwargs):
        sent.append(url)
        if len(sent) == 2:
            return httpx.Response(401, text="private " + KEY)
        return httpx.Response(200, json=mock_reply("openai_compatible", NOTE))

    monkeypatch.setattr(httpx, "post", reply)
    client.put("/api/settings", json=configuration("openai_compatible", llm_base_url=BASE)).raise_for_status()
    assert client.post(run).json()["batch"]["status"] == "completed"
    saved = client.get(result).json()
    client.put("/api/settings", json={"provider_mode": "local_extractive"}).raise_for_status()
    for route in ("models", "test-model"):
        denied = client.post("/api/settings/" + route, json={"provider_mode": "anthropic"})
        assert denied.status_code == 400 and KEY not in denied.text
    assert client.put("/api/settings", json={"provider_mode": "anthropic"}).status_code == 400
    client.put("/api/settings", json=configuration("anthropic", llm_api_key="another-key")).raise_for_status()
    assert client.put("/api/settings", json={"provider_mode": "local_extractive"}).json()["settings"]["llm_protocol"] == "anthropic"
    client.put("/api/settings", json={"provider_mode": "anthropic"}).raise_for_status()
    failed = client.post(run)
    assert failed.json()["batch"]["status"] == "partial" and "401" in failed.text and KEY not in failed.text
    assert sent == [BASE + "/chat/completions", BASE + "/messages"]
    assert saved == client.get(result).json()


@pytest.mark.parametrize("mode", ["ollama", "local_openai"])
def test_no_unauthenticated_nonlocal_endpoint(client, mode):
    cfg = configuration(mode, llm_base_url="http://127.0.0.1.example.com")
    for url in ("/api/settings/test-model", "/api/settings/models"):
        assert client.post(url, json=cfg).status_code == 400
    assert client.put("/api/settings", json=cfg).status_code == 400


@pytest.mark.parametrize("name", ["demo/../../x", "demo?key=secret", "models/demo:generateContent", "../x", "#a"])
def test_gemini_rejects_path_components(client, name):
    cfg = configuration("gemini", llm_model=name)
    assert client.post("/api/settings/test-model", json=cfg).status_code == 400
    assert client.put("/api/settings", json=cfg).status_code == 400


@pytest.mark.parametrize(("mode", "data"), [
    ("openai_responses", {"status": "incomplete", "output": []}),
    ("anthropic", {"stop_reason": "max_tokens", "content": [{"type": "text", "text": '{"ok":true}'}]}),
    ("gemini", {"candidates": [{"finishReason": "SAFETY"}]}),
    ("ollama", {"done": False, "message": {"content": '{"ok":true}'}}),
    ("openai_compatible", {"choices": [{"finish_reason": "length"}]}),
])
def test_truncated_results_and_refusals_fail(client, monkeypatch, mode, data):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(200, json={**data, "error": KEY}))
    response = client.post("/api/settings/test-model", json=configuration(mode))
    assert response.status_code == 502 and KEY not in response.text
    assert client.get("/api/model-calls").json()["calls"][0]["status"] == "failed"


def test_gemini_model_listing_can_page_without_following_external_urls(monkeypatch):
    settings = AppSettings(**configuration("gemini"))
    urls = []

    def listing(url, **kwargs):
        urls.append(url)
        return httpx.Response(200, json={"models": [{"name": f"models/m{len(urls)}"}],
                                         "nextPageToken": "https://elsewhere.invalid?x=1"})

    monkeypatch.setattr(httpx, "get", listing)
    assert llm_client.list_models(settings) == ["m1", "m2"]
    assert urls[1].startswith(BASE + "/models?pageToken=https%3A%2F%2F")


def test_qwen_probe_uses_only_local_runtime(client, monkeypatch):
    monkeypatch.setattr(local_notes, "available", lambda: True)
    monkeypatch.setattr(local_notes, "generate", lambda *args: '{"ok":true}')
    response = client.post("/api/settings/test-model", json={"provider_mode": "local_qwen"})
    assert response.json()["model"] == local_notes.NAME
    assert client.get("/api/settings").json()["settings"]["provider_mode"] == "local_extractive"
