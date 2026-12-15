from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.transcriber import TranscriptionResult


def test_end_to_end_api_flow(tmp_path: Path) -> None:
    app = create_app(root_dir=tmp_path, auto_recover=False)
    client = TestClient(app, base_url="http://127.0.0.1")

    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"

    home = client.get("/")
    assert home.status_code == 200
    assert "B站课程批量整理" in home.text

    # 设置含 API Key 与 HF 镜像，读回必须脱敏
    s_put = client.put(
        "/api/settings",
        json={
            "llm_api_key": "sk-test-token-1234567890",
            "provider_mode": "local_extractive",
            "hf_endpoint": "https://hf-mirror.com",
            "whisper_model_path": "C:/models/whisper-small",
        },
    )
    assert s_put.status_code == 200
    s_get = client.get("/api/settings").json()["settings"]
    assert s_get["has_llm_api_key"] is True
    assert "1234567890" not in s_get["llm_api_key_masked"]
    assert s_get["hf_endpoint"] == "https://hf-mirror.com"
    assert s_get["whisper_model_path"] == "C:/models/whisper-small"

    # 收件箱粘贴 + 去重
    add1 = client.post("/api/courses/inbox", json={"raw_text": "【Test API 课】 https://www.bilibili.com/video/BV1ApiTest01?p=1\nBV1ApiTest01"})
    assert add1.status_code == 200
    items = add1.json()["added_or_matched"]
    assert items[0]["duplicate"] is False
    assert items[1]["duplicate"] is True
    cid = items[0]["course"]["id"]

    # 创建批次导入人工字幕（不需要真实 B 站网络）
    batch_res = client.post(
        "/api/batches",
        json={"selections": [{"course_id": cid, "pages": [1]}], "selected_skills": ["overview", "content", "knowledge", "quality"]},
    )
    assert batch_res.status_code == 200
    ep_id = batch_res.json()["batch"]["items"][0]["episode_id"]

    sub_res = client.post(
        f"/api/episodes/{ep_id}/import-subtitle",
        data={
            "subtitle_text": "[00:05] 本集介绍 FastAPI TestClient 接口集成测试。\n[00:25] 看屏幕这段代码演示 SQLite 事务。\n[00:45] 验证导出 Markdown 推荐卡。"
        },
    )
    assert sub_res.status_code == 200
    assert sub_res.json()["segments_count"] == 3

    # 分析、审核认可、导出与隔离 RAG 检索
    an = client.post(f"/api/courses/{cid}/analyze", json={"skill_keys": ["overview", "content", "knowledge", "quality"]})
    assert an.status_code == 200

    rev = client.put(
        f"/api/courses/{cid}/review",
        json={
            "review_status": "approved",
            "internal_notes": "私密评语",
            "human_fields": {"target_audience": "接口测试入门同学", "recommendation_reason": "覆盖 TestClient 实操"},
        },
    )
    assert rev.status_code == 200
    assert rev.json()["card"]["review_status"] == "approved"

    exp = client.post("/api/exports", json={"batch_id": batch_res.json()["batch"]["id"]})
    assert exp.status_code == 200
    assert exp.json()["export"]["exported_bvids"] == ["BV1ApiTest01"]
    assert exp.json()["export"]["batch_index"]["summary"]["completed"] == 1

    vers = client.get(f"/api/courses/{cid}/versions")
    assert vers.status_code == 200
    assert len(vers.json()["versions"]) == 1

    bidx = client.get(f"/api/batches/{batch_res.json()['batch']['id']}/index")
    assert bidx.status_code == 200
    assert bidx.json()["buckets"]["completed"][0]["bvid"] == "BV1ApiTest01"

    rag_hit = client.post("/api/rag/test-query", json={"question": "FastAPI TestClient 接口集成测试怎么写？"})
    assert rag_hit.status_code == 200
    assert rag_hit.json()["abstained"] is False
    assert rag_hit.json()["hits"][0]["bvid"] == "BV1ApiTest01"

    # 测试取消批次、移除单集、删除批次与删除课程（含文件清理）
    bid = batch_res.json()["batch"]["id"]
    item_id = batch_res.json()["batch"]["items"][0]["id"]
    cancel_res = client.post(f"/api/batches/{bid}/cancel")
    assert cancel_res.status_code == 200
    assert cancel_res.json()["batch"]["status"] == "cancelled"

    del_item = client.delete(f"/api/batches/{bid}/items/{item_id}")
    assert del_item.status_code == 200
    assert del_item.json()["deleted"] is True

    del_batch = client.delete(f"/api/batches/{bid}")
    assert del_batch.status_code == 200
    assert del_batch.json()["deleted"] is True

    del_course = client.delete(f"/api/courses/{cid}?delete_files=true")
    assert del_course.status_code == 200
    assert del_course.json()["deleted"] is True
    assert not (tmp_path / "data" / "transcripts" / "BV1ApiTest01" / "p1.json").exists()


@pytest.fixture
def offline(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        inbox = client.post("/api/courses/inbox", json={"raw_text": "BV1ApiTest01?p=3\n错误输入"}).json()
        assert len(inbox["errors"]) == 1
        cid = inbox["added_or_matched"][0]["course"]["id"]
        batch = client.post("/api/batches", json={"selections": [{"course_id": cid, "pages": [3]}]}).json()["batch"]
        assert batch["status"] == "ready"
        ep = batch["items"][0]["episode_id"]
        yield client, f"/api/courses/{cid}", f"/api/batches/{batch['id']}", f"/api/episodes/{ep}"


def test_manual_import_refresh_and_stale_review(offline):
    client, course, batch, episode = offline
    imp = episode + "/import-subtitle"
    for invalid in ('[{"start":"bad","text":"字幕"}]', '{"events":[{"tStartMs":1,"segs":4}]}', "[00:72] 错误"):
        assert client.post(imp, data={"subtitle_text": invalid}).status_code == 400
    assert client.post(course + "/sync-card").status_code == 400
    result = client.post(imp, files={"file": ("字幕.txt", "[01:00] 依赖注入示例".encode("gbk"))})
    assert result.status_code == 200
    assert "依赖注入示例" in Path(result.json()["transcript_path"]).read_text(encoding="utf-8")
    b = client.get(batch).json()["batch"]
    assert b["status"] == "ready"
    item = b["items"][0]
    assert (item["status"], item["stage"], item["progress_pct"]) == ("awaiting_analysis", "awaiting_analysis", 95)
    index = client.get(batch + "/index").json()["buckets"]
    assert index["pending_analysis"][0]["page"] == 3
    assert not index["completed"] and not index["pending_review"]
    card = client.post(course + "/analyze", json={}).json()["card"]
    completed = client.get(batch).json()["batch"]
    assert completed["status"] == "completed"
    assert completed["items"][0]["stage_detail"] == card["analysis"]["detail"]
    approve = {"review_status": "approved", "expected_revision": card["revision"]}
    assert client.put(course + "/review", json=approve).status_code == 200
    assert client.put(course + "/review", json=approve).status_code == 400
    assert client.post("/api/exports", json={}).json()["export"]["count"] == 1
    assert client.post(imp, data={"subtitle_text": "[00:20] 替换后的字幕"}).status_code == 200
    assert client.get(batch).json()["batch"]["status"] == "completed"  # 不重开历史批次
    stale = client.get(course + "/card").json()["card"]
    assert stale["review_status"] == "pending" and stale["needs_reanalysis"]
    assert client.put(course + "/review", json={"review_status": "approved"}).status_code == 400
    assert client.post("/api/exports", json={}).json()["export"]["count"] == 0
    assert client.post("/api/rag/test-query", json={"question": "依赖注入示例"}).json()["abstained"]


def test_manual_audio_uses_settings_and_can_retry_after_failure(offline, monkeypatch):
    client, _, batch, episode = offline
    config = {"whisper_model_size": "base", "whisper_device": "cpu", "hf_endpoint": "https://test.invalid",
              "whisper_model_path": "C:/local-test", "llm_api_key": "private-value-000"}
    assert client.put("/api/settings", json=config).status_code == 200
    attempts = []

    def transcribe(self, path, **kwargs):
        attempts.append(kwargs)
        assert path.read_bytes() == b"audio"
        if len(attempts) == 1:
            raise RuntimeError("error: private-value-000")
        return TranscriptionResult([{"start": 2, "text": "恢复成功"}], "cpu", "int8", 1, 3, "zh")

    monkeypatch.setattr("app.main.SubprocessWhisperTranscriber.transcribe", transcribe)
    upload = episode + "/import-audio"
    assert client.post(upload, files={"file": ("empty.wav", b"")}).status_code == 400
    res = client.post(upload, files={"file": ("test.wav", b"audio")})
    assert res.status_code == 502 and "private-value-000" not in res.text
    assert client.get(batch).json()["batch"]["items"][0]["transcribe_status"] == "failed"
    assert client.post(episode + "/transcribe").json()["segments_count"] == 1
    assert attempts == [{"model_size": "base", "device": "cpu", "hf_endpoint": config["hf_endpoint"],
                         "model_path": config["whisper_model_path"]}] * 2
    assert client.get(batch).json()["batch"]["items"][0]["status"] == "awaiting_analysis"
    assert client.post(batch + "/run?sync=true").json()["batch"]["status"] == "completed"
    assert len(attempts) == 2


def test_manual_analysis_requires_all_selected_skills_at_current_versions(offline):
    client, course, batch, episode = offline
    cid = int(course.rsplit("/", 1)[1])
    selections = [{"course_id": cid, "pages": [3]}]
    collect = client.post("/api/batches", json={"selections": selections, "selected_skills": []}).json()["batch"]
    cancelled = client.post("/api/batches", json={"selections": selections}).json()["batch"]
    cancel_url = f"/api/batches/{cancelled['id']}"
    client.post(cancel_url + "/cancel")
    assert client.post(episode + "/import-subtitle", data={"subtitle_text": "[00:05] 人工字幕"}).status_code == 200
    assert client.get(f"/api/batches/{collect['id']}").json()["batch"]["status"] == "completed"
    assert not client.get(course + "/card").json()["card"]["skills"]
    assert client.post(course + "/analyze", json={"skill_keys": ["overview"]}).status_code == 200
    assert client.get(batch).json()["batch"]["status"] == "ready"
    assert client.put("/api/skills/overview", json={"prompt_template": "已调整的提示词"}).status_code == 200
    assert client.post(course + "/analyze", json={"skill_keys": ["quality"]}).status_code == 200
    assert client.get(batch).json()["batch"]["items"][0]["status"] == "awaiting_analysis"
    assert client.post(course + "/analyze", json={"skill_keys": ["overview"]}).status_code == 200
    assert client.get(batch).json()["batch"]["status"] == "completed"
    assert client.get(cancel_url).json()["batch"]["items"][0]["status"] == "cancelled"


def test_mixed_import_waits_for_explicit_start_and_analyzes_both_courses(offline, monkeypatch):
    from app.batch_runner import recover_interrupted_tasks
    from app.bilibili_adapter import SubtitleFetchResult

    client, course, _, episode = offline
    cid = int(course.rsplit("/", 1)[1])
    other = client.post("/api/courses/inbox", json={"raw_text": "BV1ApiTest02"}).json()["added_or_matched"][0]["course"]
    batch = client.post("/api/batches", json={
        "selections": [{"course_id": cid, "pages": [3]}, {"course_id": other["id"], "pages": [1]}],
        "selected_skills": ["content"],
    }).json()["batch"]
    url = f"/api/batches/{batch['id']}"
    fetched = []

    def fetch(self, bvid, page, **kwargs):
        fetched.append((bvid, page))
        return SubtitleFetchResult("available", "bilibili_ai", segments=[{"start": 5, "text": "站内字幕"}])

    client.put("/api/site-access", json={"platform_permission": True, "content_permission": True}).raise_for_status()
    monkeypatch.setattr("app.batch_runner.YtDlpBilibiliAdapter.fetch_episode_subtitles", fetch)
    assert client.post(episode + "/import-subtitle", data={"subtitle_text": "[00:05] 人工字幕"}).status_code == 200
    assert recover_interrupted_tasks(client.app.state.db, client.app.state.paths) == []
    assert not fetched and not client.get(course + "/card").json()["card"]["skills"]
    result = client.post(url + "/run?sync=true").json()["batch"]
    assert result["status"] == "completed"
    assert fetched == [(other["bvid"], 1)]
    assert result["items"][0]["reused_transcript"]
    for endpoint in (course, f"/api/courses/{other['id']}"):
        assert set(client.get(endpoint + "/card").json()["card"]["skills"]) == {"content"}


def test_batch_dispatch_sync_and_conflict(offline, monkeypatch):
    from threading import Event
    from app.bilibili_adapter import SubtitleFetchResult

    client, course, batch, episode = offline
    entered, release = Event(), Event()

    def fetch(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return SubtitleFetchResult("available", "bilibili_ai", segments=[{"start": 3, "text": "Git 示例"}])

    client.put("/api/site-access", json={"platform_permission": True, "content_permission": True}).raise_for_status()
    monkeypatch.setattr("app.batch_runner.YtDlpBilibiliAdapter.fetch_episode_subtitles", fetch)
    try:
        assert client.post(batch + "/run").json()["queued"]
        assert entered.wait(3)
        assert client.post(batch + "/run?sync=true").status_code == 409
        assert client.delete(course).status_code == 409
        assert client.post(episode + "/import-subtitle", data={"subtitle_text": "[00:12] x"}).status_code == 409
    finally:
        release.set()
    assert client.post(batch + "/cancel").status_code == 200
    assert client.post(batch + "/run?sync=true").json()["batch"]["status"] == "completed"
    assert client.post(batch + "/items/999/retry", json={}).status_code == 404
    assert client.get(course + "/card").json()["card"]["analyzed_pages"] == [3]


def test_invalid_api_options_and_export_conflict(offline):
    client, _, _, _ = offline
    for options in ({"request_delay_sec": -1}, {"whisper_device": "unknown"}, {"hf_endpoint": "bad"}):
        assert client.put("/api/settings", json=options).status_code == 422
    assert client.post("/api/rag/test-query", json={"question": "测试", "top_k": 0}).status_code == 422
    assert client.post("/api/exports", json={"batch_id": 404}).status_code == 400
