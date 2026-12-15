import json
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.bilibili_adapter import SubtitleFetchResult, YtDlpBilibiliAdapter
from app.main import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    def offline(*a, **kw):
        pytest.fail("此测试不应访问外部服务")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    monkeypatch.setattr(YtDlpBilibiliAdapter, "fetch_episode_subtitles", offline)
    monkeypatch.setattr(YtDlpBilibiliAdapter, "download_episode_audio", offline)
    with TestClient(create_app(tmp_path, auto_recover=False), base_url="http://127.0.0.1") as c:
        c.put("/api/site-access", json={"platform_permission": True, "content_permission": True}).raise_for_status()
        c.put("/api/settings", json={"request_delay_sec": 0}).raise_for_status()
        yield c


def completed(client, batch):
    for _ in range(150):
        data = client.get(f"/api/batches/{batch['id']}").json()["batch"]
        if data["status"] not in {"queued", "running"}:
            assert data["status"] == "completed", data
            return data
        time.sleep(0.025)
    pytest.fail("批次执行超时")


def test_page_ranges_apply_to_preview_picker_and_direct_start(client, monkeypatch):
    data = {"raw_text": "【课程】https://www.bilibili.com/video/BV1ApiTest01?p=17", "page_range": "P2 - P4，3、８ 9至10"}
    expected = [2, 3, 4, 8, 9, 10]
    preview = client.post("/api/courses/preview", json=data).raise_for_status().json()
    assert not preview["errors"] and preview["can_set_pages"]
    assert [item["page"] for item in preview["items"]] == expected
    assert not client.get("/api/courses").json()["courses"]
    added = client.post("/api/courses/inbox", json=data).json()["added_or_matched"]
    assert len(added) == 1 and added[0]["preselected_pages"] == expected
    assert not client.get("/api/batches").json()["batches"]
    calls = []

    def fetch(self, bvid, page, **kwargs):
        calls.append(page)
        return SubtitleFetchResult("available", "human", segments=[{"start": 0, "end": 1, "text": f"P{page}"}])

    monkeypatch.setattr(YtDlpBilibiliAdapter, "fetch_episode_subtitles", fetch)
    response = client.post("/api/quick-start", data=data).raise_for_status()
    batch = completed(client, response.json()["batch"])
    assert [item["page"] for item in batch["items"]] == expected == calls


@pytest.mark.parametrize("page_range", ["0", "9-3", "2,3-ab", "1-31", "1-999999999", "1-30,88", "1.5"])
def test_rejects_invalid_or_huge_ranges_before_writing(client, page_range):
    data = {"raw_text": "BV1ApiTest01", "page_range": page_range}
    assert client.post("/api/courses/preview", json=data).json()["errors"]
    assert client.post("/api/quick-start", data=data).status_code == 400
    assert client.post("/api/courses/inbox", json=data).status_code == 400
    assert not client.get("/api/courses").json()["courses"]


def test_page_range_does_not_apply_to_multiple_videos_short_links_or_offline(client):
    data = {"raw_text": "BV1ApiTest01", "page_range": "1-30"}
    assert len(client.post("/api/courses/preview", json=data).json()["items"]) == 30
    for extra in [{"raw_text": "b23.tv/demo"}, {"raw_text": "BV1ApiTest01\nBV1ApiTest02"},
                  {"offline": True, "subtitle_text": "[00:00] 单集字幕"}]:
        assert client.post("/api/quick-start", data={**data, **extra}).status_code == 400
    for raw in ("BV1ApiTest01?p=0", "BV1ApiTest01 BV1ApiTest02"):
        assert client.post("/api/courses/inbox", json={"raw_text": raw}).status_code == 400
    assert not client.get("/api/courses").json()["courses"]


def test_external_web_page_cannot_start_a_task(client):
    data = {"raw_text": "BV1ApiTest01", "offline": True, "subtitle_text": "[00:01] 文本"}
    for header in ({"origin": "https://example.invalid"}, {"origin": "null"}, {"sec-fetch-site": "cross-site"}):
        assert client.post("/api/quick-start", headers=header, data=data).status_code == 403
    assert not client.get("/api/courses").json()["courses"]
    assert client.post("/api/quick-start", headers={"origin": "http://127.0.0.1"}, data=data).is_success


def test_known_catalog_never_silently_drops_out_of_bounds_pages(client):
    bv = "BV1ApiTest01"
    added = client.post("/api/courses/inbox", json={"raw_text": bv}).json()["added_or_matched"][0]
    with client.app.state.db.session() as conn:
        conn.execute("UPDATE courses SET total_episodes = 4 WHERE id = ?", (added["course"]["id"],))
    for data in ({"raw_text": bv + "?p=5"}, {"raw_text": bv, "page_range": "1-5"}):
        for response in (client.post("/api/courses/inbox", json=data), client.post("/api/quick-start", data=data)):
            assert response.status_code == 400 and "4 集" in response.text
    assert not client.get("/api/batches").json()["batches"]


def test_preview_is_local_and_invalid_input_does_not_create_any_jobs(client):
    body = "BV1ApiTest01\n\n【公开课】https://b23.tv/abc?spm=tracking\nBV1ApiTest01?p=1\ninvalid"
    response = client.post("/api/courses/preview", json={"raw_text": body})
    data = response.json()
    assert data["items"][0]["page"] == 1 and data["items"][1]["short"]
    assert "tracking" not in response.text and data["duplicates"] == 1
    assert "第 5 行" in data["errors"][0]
    assert not client.get("/api/courses").json()["courses"]
    for raw in (body, "BV1ApiTest01?p=0", "BV1ApiTest01 BV1ApiTest02",
                "\n".join(f"BV1ApiTest01?p={page}" for page in range(1, 32))):
        assert client.post("/api/quick-start", data={"raw_text": raw}).status_code == 400
    assert not client.get("/api/courses").json()["courses"]
    assert not client.get("/api/batches").json()["batches"]


def test_paste_run_resolves_short_links_once_keeps_page_and_reuses_subtitles(client, monkeypatch):
    requests, episodes = [], []

    def redirect(url, **kwargs):
        assert not kwargs["follow_redirects"] and "headers" not in kwargs
        requests.append(url)
        return httpx.Response(302, headers={"location": "https://www.bilibili.com/video/BV1ApiTest01?p=4"})

    def fetch(self, bvid, page, **kw):
        episodes.append((bvid, page))
        return SubtitleFetchResult("available", "bilibili_human", segments=[
            {"start": 3.5, "end": 5, "text": "课堂内容"}], video_title=f"Python 公开课 {page}", duration_sec=32)

    monkeypatch.setattr(httpx, "get", redirect)
    monkeypatch.setattr(YtDlpBilibiliAdapter, "fetch_episode_subtitles", fetch)
    links = "b23.tv/demo\nb23.tv/demo\nBV1ApiTest01?p=4\nBV1ApiTest01?p=2\nBV1ApiTest02"
    result = client.post("/api/quick-start", data={"raw_text": links, "auto_transcribe_if_no_sub": True})
    batch = completed(client, result.json()["batch"])
    assert requests == ["https://b23.tv/demo"]
    assert episodes == [("BV1ApiTest01", 4), ("BV1ApiTest01", 2), ("BV1ApiTest02", 1)]
    assert batch["auto_transcribe_if_no_sub"] and batch["selected_skills"] == []
    assert batch["items"][0]["episode_title"] == "Python 公开课 4"
    response = client.post("/api/quick-start", data={"raw_text": "BV1ApiTest01?p=2"})
    cached = completed(client, response.raise_for_status().json()["batch"])
    assert cached["items"][0]["reused_transcript"] and len(episodes) == 3


def test_finished_status_is_published_after_worker_releases_the_course(client, monkeypatch):
    manager = client.app.state.task_manager
    run = manager.runner_fn
    saved, release = threading.Event(), threading.Event()

    def delayed_runner(*args, **kwargs):
        result = run(*args, **kwargs)
        saved.set()
        release.wait(5)
        return result

    monkeypatch.setattr(manager, "runner_fn", delayed_runner)
    bv = "BV1ApiTest01"
    client.post("/api/quick-start", data={"raw_text": bv, "offline": True, "subtitle_text": "[00:01] 字幕"}).raise_for_status()
    batch = client.post("/api/quick-start", data={"raw_text": bv}).raise_for_status().json()["batch"]
    try:
        assert saved.wait(4)
        assert client.get(f"/api/batches/{batch['id']}").json()["batch"]["status"] == "running"
        assert client.get("/api/batches").json()["batches"][0]["status"] == "running"
        assert client.post("/api/quick-start", data={"raw_text": bv}).status_code == 409
    finally:
        release.set()
    completed(client, batch)
    next_batch = client.post("/api/quick-start", data={"raw_text": bv}).raise_for_status().json()["batch"]
    assert completed(client, next_batch)["items"][0]["reused_transcript"]


def test_short_link_error_does_not_start_partial_batch(client, monkeypatch):
    def redirect(url, **kwargs):
        return httpx.Response(302, headers={"location": "https://elsewhere.invalid/video/BV1ApiTest01"})

    monkeypatch.setattr(httpx, "get", redirect)
    response = client.post("/api/quick-start", data={"raw_text": "BV1ApiTest01\nb23.tv/demo"})
    assert response.status_code == 400 and "第 2 行" in response.text
    assert not client.get("/api/batches").json()["batches"]


def test_local_import_no_network_validates_first_and_confirms_overwrite(client):
    data = {"offline": True, "raw_text": "BV1ApiTest01?p=7", "subtitle_text": "[00:08] 原有文本"}
    for change in ({"raw_text": "b23.tv/demo"}, {"raw_text": "BV1ApiTest01\nBV1ApiTest02"},
                   {"subtitle_text": "没有时间戳"}, {"subtitle_text": ""}):
        assert client.post("/api/quick-start", data={**data, **change}).status_code == 400
    assert not client.get("/api/courses").json()["courses"]
    initial = client.post("/api/quick-start", data=data).json()["batch"]
    assert initial["status"] == "completed"
    item = initial["items"][0]
    assert item["page"] == 7 and item["subtitle_source"] == "manual_import"
    replacement = {"offline": True, "raw_text": data["raw_text"]}
    files = {"file": ("new.srt", "1\n00:00:04,000 --> 00:00:06,000\n新的字幕\n".encode())}
    denied = client.post("/api/quick-start", data=replacement, files=files)
    assert denied.status_code == 409 and denied.json()["replace_episode_id"] == item["episode_id"]
    assert len(client.get("/api/batches").json()["batches"]) == 1
    path = f"/api/episodes/{item['episode_id']}/result"
    assert "原有文本" in client.get(path).text
    replacement["replace_episode_id"] = item["episode_id"]
    client.post("/api/quick-start", data=replacement, files=files).raise_for_status()
    assert "新的字幕" in client.get(path).text


def test_quick_notes_checks_saved_model_and_keeps_offline_import_offline(client, monkeypatch):
    data = {"offline": True, "with_notes": True, "raw_text": "BV1ApiTest01?p=7", "subtitle_text": "[00:08] 队头出队"}
    assert client.post("/api/quick-start", data=data).status_code == 400
    settings = client.put("/api/settings", json={
        "provider_mode": "ollama", "llm_base_url": "http://localhost:11434", "llm_model": "test-local",
    }).json()["settings"]
    assert client.post("/api/quick-start", data={**data, "model_revision": "old"}).status_code == 409
    assert not client.get("/api/batches").json()["batches"]

    def summarize(s, messages):
        assert s.llm_model == "test-local"
        return json.dumps({"summary": "先进先出", "refined": "从队头出队",
                           "points": [{"segment_id": 1, "text": "队头出队"}]})

    monkeypatch.setattr("app.episode_notes.chat_completion", summarize)
    response = client.post("/api/quick-start", data={**data, "model_revision": settings["model_revision"]})
    batch = completed(client, response.json()["batch"])
    assert batch["selected_skills"] == ["saved_text_notes"]
    doc = client.get(f"/api/episodes/{batch['items'][0]['episode_id']}/result").json()
    assert doc["notes"]["summary"] == "先进先出"
