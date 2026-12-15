"""通过临时回环 HTTP 服务验证设置、请求、课程卡和活动记录的一致性。"""

from __future__ import annotations

import json
import threading
from collections import deque
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app


KEY = "demo-access-key-123456"
COOKIE = "SESSDATA=demo-session-cookie"
SUBTITLE = "示例字幕：将参数传给函数"
OVERVIEW = {"summary": "来自模型的概述", "evidence_refs": [{"page": 3, "segment_id": 1}]}
QUALITY = {"structure_assessment": "先演示后解释", "evidence": [{"page": 3, "segment_id": 1}]}


@pytest.fixture
def workflow(tmp_path, monkeypatch):
    requests = []
    replies = deque()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            requests.append((self.command, self.path, self.headers, json.loads(raw) if raw else None))
            status, data = replies.popleft() if replies else (500, {"error": "unexpected request"})
            if status == 200 and self.command == "POST":
                data = {"choices": [{"message": {"content": json.dumps(data, ensure_ascii=False)}}]}
            payload = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = respond
        do_POST = respond

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        # 排除宿主机代理；即使调用方回退到默认地址，也不能把测试请求发往外网。
        monkeypatch.setenv("NO_PROXY", "*")
        monkeypatch.setenv("no_proxy", "*")
        send = httpx.HTTPTransport.handle_request

        def loopback_only(transport, request):
            assert (request.url.host, request.url.port) == server.server_address
            return send(transport, request)

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", loopback_only)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        config = {
            "provider_mode": "openai_compatible", "llm_api_key": KEY, "llm_model": "demo-model",
            "llm_base_url": f"http://127.0.0.1:{server.server_port}/v1",
        }
        try:
            with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
                yield client, config, requests, replies
        finally:
            server.shutdown()
            thread.join()


def _import_sample(client):
    added = client.post("/api/courses/inbox", json={"raw_text": "BV1ApiTest01?p=3"}).json()
    cid = added["added_or_matched"][0]["course"]["id"]
    batch = client.post("/api/batches", json={"selections": [{"course_id": cid, "pages": [3]}]}).json()["batch"]
    ep = batch["items"][0]["episode_id"]
    subtitle = f"[00:10] {SUBTITLE}\n[00:15] {KEY} {COOKIE}"
    assert client.post(f"/api/episodes/{ep}/import-subtitle", data={"subtitle_text": subtitle}).is_success
    return f"/api/courses/{cid}", f"/api/batches/{batch['id']}"


def test_trial_then_save_analyze_and_reuse_cache_over_http(workflow):
    client, config, requests, replies = workflow
    course, batch = _import_sample(client)
    before = client.get("/api/settings").json()
    replies.extend([(200, {"data": [{"id": "demo-model"}]}), (200, {"ok": True}), (200, OVERVIEW), (200, QUALITY)])

    listing = client.post("/api/settings/models", json={**config, "llm_model": ""})
    assert listing.json() == {"models": ["demo-model"]}
    probe = client.post("/api/settings/test-model", json=config)
    assert probe.json()["model"] == config["llm_model"]
    assert client.get("/api/settings").json() == before
    assert len(requests) == 2 and SUBTITLE not in str(requests[1][3])

    saved = client.put("/api/settings", json={**config, "bilibili_cookie_text": COOKIE})
    assert saved.is_success and KEY not in saved.text and COOKIE not in saved.text
    card = client.post(course + "/analyze", json={}).json()["card"]
    assert card["analysis"]["executed"] == ["overview", "quality"]
    assert card["analysis"]["requests"] == 2 and not card["analysis"]["reused"]
    assert card["generated"]["summary"] == OVERVIEW["summary"]
    assert card["generated"]["quality_assessment"]["structure_assessment"] == QUALITY["structure_assessment"]
    assert card["generated"]["evidence_refs"][0]["url"].endswith("?p=3&t=10")
    for skill in card["skills"].values():
        assert skill["provider_used"].startswith("openai_compatible:demo-model@")
        assert skill["request_count"] == 1

    assert [(method, path) for method, path, _, _ in requests] == [
        ("GET", "/v1/models"),
    ] + [("POST", "/v1/chat/completions")] * 3
    for _, _, headers, body in requests:
        assert headers["Authorization"] == f"Bearer {KEY}" and "Cookie" not in headers
        assert COOKIE not in str(body) and KEY not in str(body)
    assert all(SUBTITLE in str(body) and body["model"] == "demo-model" for _, _, _, body in requests[2:])

    # 同一地址的两种写法不应触发重复计费。
    same = {"llm_base_url": config["llm_base_url"] + "/chat/completions/"}
    assert client.put("/api/settings", json=same).is_success
    cached = client.post(batch + "/run?sync=true").json()["batch"]
    assert cached["status"] == "completed" and len(requests) == 4
    assert "复用 2 项" in cached["items"][0]["stage_detail"] and "请求 0 次" in cached["items"][0]["stage_detail"]
    assert client.get(course + "/card").json()["card"]["revision"] == card["revision"]
    calls = client.get("/api/model-calls").json()["calls"]
    assert len(calls) == 3 and calls[-1]["purpose"] == "连接测试" and calls[-1]["course_id"] is None
    assert all(call["status"] == "success" and call["duration_ms"] >= 0 for call in calls)
    assert all(call["bvid"] == "BV1ApiTest01" for call in calls[:2])

    assert client.put("/api/settings", json={"llm_model": "second-model"}).is_success
    replies.extend([(200, OVERVIEW), (200, QUALITY)])
    rerun = client.post(batch + "/run?sync=true").json()["batch"]
    assert rerun["status"] == "completed" and len(requests) == 6
    assert all(body["model"] == "second-model" for _, _, _, body in requests[4:])


def test_saved_key_is_reused_only_for_same_service_and_trial_never_overwrites_it(workflow):
    client, config, requests, replies = workflow
    before = client.put("/api/settings", json=config).json()
    other = {"llm_base_url": config["llm_base_url"] + "/other"}
    for path in ("/api/settings/models", "/api/settings/test-model", "/api/settings"):
        response = client.request("PUT" if path == "/api/settings" else "POST", path, json=other)
        assert response.status_code == 400 and "API Key" in response.text and KEY not in response.text
    assert not requests and not client.get("/api/model-calls").json()["calls"]

    replies.extend([(200, {"ok": True}), (200, {"data": [{"id": "demo-model"}]})])
    trial = {**other, "llm_api_key": "other-test-key"}
    assert client.post("/api/settings/test-model", json=trial).is_success
    assert requests[0][2]["Authorization"] == "Bearer other-test-key"
    assert client.get("/api/settings").json() == before
    same = {"llm_base_url": config["llm_base_url"] + "/chat/completions/"}
    assert client.post("/api/settings/models", json=same).is_success
    assert requests[1][1] == "/v1/models" and requests[1][2]["Authorization"] == f"Bearer {KEY}"

    replies.append((401, {"error": f"private-error {KEY}"}))
    denied = client.post("/api/settings/test-model", json={})
    assert denied.status_code == 502 and "401" in denied.text
    assert KEY not in denied.text and "private-error" not in denied.text
    assert client.get("/api/settings").json() == before
    calls = client.get("/api/model-calls").json()["calls"]
    assert [call["status"] for call in calls] == ["failed", "success"]


def test_incomplete_ai_configuration_cannot_replace_working_settings(workflow):
    client, config, requests, _ = workflow
    assert client.put("/api/settings", json=config).is_success
    before = client.get("/api/settings").json()
    for field in ("llm_api_key", "llm_model", "llm_base_url"):
        invalid = {**config, field: "  "}
        assert client.put("/api/settings", json=invalid).status_code == 400
        assert client.post("/api/settings/test-model", json=invalid).status_code == 400
    assert client.get("/api/settings").json() == before
    assert not requests and not client.get("/api/model-calls").json()["calls"]


def test_settings_mistyped_secrets_are_not_echoed_or_logged(workflow):
    client, config, requests, _ = workflow
    for bad in ({"llm_base_url": config["llm_base_url"] + "?key=" + KEY}, {"llm_model": KEY}):
        for path, method in [("/api/settings", "PUT"), ("/api/settings/test-model", "POST")]:
            response = client.request(method, path, json={**config, **bad})
            assert response.status_code in (400, 422) and KEY not in response.text
    assert not requests and not client.get("/api/model-calls").json()["calls"]
    assert KEY not in client.get("/api/settings").text


def test_failed_ai_run_keeps_previous_card_and_records_attempts_without_content(workflow):
    client, config, requests, replies = workflow
    course, batch = _import_sample(client)
    local = client.post(course + "/analyze", json={}).json()["card"]
    assert local["analysis"]["requests"] == 0 and not client.get("/api/model-calls").json()["calls"]
    assert client.put("/api/settings", json={**config, "bilibili_cookie_text": COOKIE}).is_success
    private = [KEY, COOKIE, SUBTITLE, OVERVIEW["summary"], config["llm_base_url"], "private-error"]
    replies.extend([(200, OVERVIEW), (429, {"error": " ".join(private)}), (200, {"error": " ".join(private)})])
    failed = client.post(batch + "/run?sync=true").json()["batch"]
    assert failed["status"] == "partial" and failed["items"][0]["error_code"] == "skill_failed"
    assert "429" in failed["items"][0]["error_msg"]
    invalid = client.post(course + "/analyze", json={"skill_keys": ["overview"]})
    assert invalid.status_code == 502 and "summary" in invalid.text
    assert client.get(course + "/card").json()["card"]["revision"] == local["revision"]
    history = client.get("/api/model-calls")
    assert [call["status"] for call in history.json()["calls"]] == ["failed", "failed", "success"]
    assert len(requests) == 3
    for value in private:
        assert value not in history.text and value not in invalid.text and value not in str(failed)


def test_concurrent_generation_is_rejected_and_released_after_failure(workflow, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    client, config, _, _ = workflow
    course, batch = _import_sample(client)
    assert client.put("/api/settings", json=config).is_success
    entered, release = threading.Event(), threading.Event()

    def blocking(*args):
        entered.set()
        assert release.wait(5)
        raise RuntimeError("模拟接口超时")

    monkeypatch.setattr("app.skills.chat_completion", blocking)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(client.post, course + "/analyze", json={})
        try:
            assert entered.wait(3)
            assert "正在请求 AI" in client.get(course + "/analysis-status").json()["detail"]
            assert client.post(course + "/analyze", json={}).status_code == 409
            assert client.post(batch + "/run").status_code == 409
            assert client.put("/api/settings", json={"provider_mode": "local_extractive"}).status_code == 409
            assert client.get("/api/model-calls").json()["calls"][0]["status"] == "running"
        finally:
            release.set()
        assert future.result().status_code == 502
    assert not client.get(course + "/analysis-status").json()["detail"]
    assert client.put("/api/settings", json={"provider_mode": "local_extractive"}).is_success
    assert client.post(course + "/analyze", json={}).is_success
    assert len(client.get("/api/model-calls").json()["calls"]) == 1
