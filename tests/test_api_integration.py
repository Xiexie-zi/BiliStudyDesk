from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.transcriber import TranscriptionResult
from app.main import create_app


def test_end_to_end_api_flow(tmp_path: Path, monkeypatch) -> None:
    app = create_app(root_dir=tmp_path, auto_recover=False)
    client = TestClient(app, base_url="http://127.0.0.1")

    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"
    assert h.json()["skills_workbench"] is True

    home = client.get("/")
    assert home.status_code == 200
    assert "BiliStudyDesk" in home.text
    assert "Skill 分析" in home.text
    assert "审阅推荐卡" not in home.text
    assert "隔离测试资料库" not in home.text

    # 旧版遗留路由应已彻底下线
    assert client.post("/api/exports", json={}).status_code == 404
    assert client.post("/api/rag/test-query", json={"question": "test"}).status_code == 404

    # 设置含 API Key 与 HF 镜像，读回必须脱敏
    s_put = client.put(
        "/api/settings",
        json={
            "llm_api_key": "sk-test-token-1234567890",
            "provider_mode": "openai_compatible",
            "llm_base_url": "https://api.example.invalid/v1",
            "llm_model": "demo-model",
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
    add1 = client.post(
        "/api/courses/inbox",
        json={"raw_text": "【Test API 课】 https://www.bilibili.com/video/BV1ApiTest01?p=1\nBV1ApiTest01"},
    )
    assert add1.status_code == 200
    items = add1.json()["added_or_matched"]
    assert items[0]["duplicate"] is False
    assert items[1]["duplicate"] is True
    cid = items[0]["course"]["id"]

    # 创建仅字幕批次并导入字幕
    batch_res = client.post(
        "/api/batches",
        json={"selections": [{"course_id": cid, "pages": [1]}], "selected_skills": []},
    )
    assert batch_res.status_code == 200
    ep_id = batch_res.json()["batch"]["items"][0]["episode_id"]

    sub_res = client.post(
        f"/api/episodes/{ep_id}/import-subtitle",
        data={"subtitle_text": "[00:05] 本集介绍 FastAPI TestClient 接口集成测试。\n[00:25] 演示 SQLite 事务。\n[00:45] 总结注意事项。"},
    )
    assert sub_res.status_code == 200
    assert sub_res.json()["segments_count"] == 3

    # 使用仓库内置 Skill 跑通用 Markdown 分析（无 JSON 强校验报错）
    monkeypatch.setattr(
        "app.services.skill_runner.chat_completion",
        lambda *a, **kw: "# 课程质量评估报告\n\n- [P1 00:05] FastAPI 接口测试讲解清楚。\n",
    )
    run_sk = client.post(f"/api/courses/{cid}/run-skill", json={"skill_key": "course-quality-evaluator"})
    assert run_sk.status_code == 200
    report = run_sk.json()["report"]
    assert "课程质量评估报告" in report["output_markdown"]
    assert client.get(f"/api/courses/{cid}/skill-reports").json()["reports"][0]["id"] == report["id"]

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


def test_manual_import_finishes_subtitle_only_batch(offline):
    client, course, batch, episode = offline
    imp = episode + "/import-subtitle"
    for invalid in ('[{"start":"bad","text":"字幕"}]', '{"events":[{"tStartMs":1,"segs":4}]}', "[00:72] 错误"):
        assert client.post(imp, data={"subtitle_text": invalid}).status_code == 400
    result = client.post(imp, files={"file": ("字幕.txt", "[01:00] 依赖注入示例".encode("gbk"))})
    assert result.status_code == 200
    assert "依赖注入示例" in Path(result.json()["transcript_path"]).read_text(encoding="utf-8")
    b = client.get(batch).json()["batch"]
    assert b["status"] == "completed"
    item = b["items"][0]
    assert (item["status"], item["stage"], item["progress_pct"]) == ("done", "done", 100)
    assert client.post(imp, data={"subtitle_text": "[00:20] 替换后的字幕"}).status_code == 200
    assert client.get(batch).json()["batch"]["status"] == "completed"
    assert client.get(course + "/skill-reports").json()["reports"] == []


def test_manual_audio_uses_settings_and_can_retry_after_failure(offline, monkeypatch):
    client, _, batch, episode = offline
    config = {
        "whisper_model_size": "base",
        "whisper_device": "cpu",
        "hf_endpoint": "https://test.invalid",
        "whisper_model_path": "C:/local-test",
        "llm_api_key": "private-value-000",
    }
    assert client.put("/api/settings", json=config).status_code == 200
    attempts = []

    def transcribe(self, path, **kwargs):
        attempts.append(kwargs)
        assert path.read_bytes() == b"audio"
        if len(attempts) == 1:
            raise RuntimeError("error: private-value-000")
        return TranscriptionResult([{"start": 2, "text": "恢复成功"}], "cpu", "int8", 1, 3, "zh")

    monkeypatch.setattr("app.api.courses.SubprocessWhisperTranscriber.transcribe", transcribe)
    upload = episode + "/import-audio"
    assert client.post(upload, files={"file": ("empty.wav", b"")}).status_code == 400
    res = client.post(upload, files={"file": ("test.wav", b"audio")})
    assert res.status_code == 502 and "private-value-000" not in res.text
    assert client.get(batch).json()["batch"]["items"][0]["transcribe_status"] == "failed"
    assert client.post(episode + "/transcribe").json()["segments_count"] == 1
    assert attempts == [
        {
            "model_size": "base",
            "device": "cpu",
            "hf_endpoint": config["hf_endpoint"],
            "model_path": config["whisper_model_path"],
        }
    ] * 2
    assert client.get(batch).json()["batch"]["status"] == "completed"


def test_mixed_import_waits_for_explicit_start_for_notes_batch(offline, monkeypatch):
    from app.core.bilibili_adapter import SubtitleFetchResult
    from app.services.batch_runner import recover_interrupted_tasks

    client, course, _, episode = offline
    cid = int(course.rsplit("/", 1)[1])
    other = client.post("/api/courses/inbox", json={"raw_text": "BV1ApiTest02"}).json()["added_or_matched"][0]["course"]
    client.put(
        "/api/settings",
        json={"provider_mode": "openai_compatible", "llm_base_url": "https://api.example.invalid/v1", "llm_model": "demo", "llm_api_key": "k-123456"},
    ).raise_for_status()
    batch = client.post(
        "/api/batches",
        json={"selections": [{"course_id": cid, "pages": [3]}, {"course_id": other["id"], "pages": [1]}], "selected_skills": ["episode_notes"]},
    ).json()["batch"]
    url = f"/api/batches/{batch['id']}"
    fetched = []

    def fetch(self, bvid, page, **kwargs):
        fetched.append((bvid, page))
        return SubtitleFetchResult("available", "bilibili_ai", segments=[{"start": 5, "text": "站内字幕"}])

    client.put("/api/site-access", json={"platform_permission": True, "content_permission": True}).raise_for_status()
    monkeypatch.setattr("app.services.batch_runner.YtDlpBilibiliAdapter.fetch_episode_subtitles", fetch)
    monkeypatch.setattr(
        "app.services.episode_notes.chat_completion",
        lambda *a, **kw: '{"summary":"简要概览","points":[{"text":"关键知识点","segment_id":1}]}',
    )
    assert client.post(episode + "/import-subtitle", data={"subtitle_text": "[00:05] 人工字幕"}).status_code == 200
    assert recover_interrupted_tasks(client.app.state.db, client.app.state.paths) == []
    assert not fetched
    result = client.post(url + "/run?sync=true").json()["batch"]
    assert result["status"] == "completed"
    assert fetched == [(other["bvid"], 1)]
    assert result["items"][0]["reused_transcript"]


def test_batch_dispatch_sync_and_conflict(offline, monkeypatch):
    from threading import Event

    from app.core.bilibili_adapter import SubtitleFetchResult

    client, course, batch, episode = offline
    entered, release = Event(), Event()

    def fetch(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return SubtitleFetchResult("available", "bilibili_ai", segments=[{"start": 3, "text": "Git 示例"}])

    client.put("/api/site-access", json={"platform_permission": True, "content_permission": True}).raise_for_status()
    monkeypatch.setattr("app.services.batch_runner.YtDlpBilibiliAdapter.fetch_episode_subtitles", fetch)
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


def test_invalid_api_options_and_rejected_legacy_batch_skill(offline):
    client, course, _, _ = offline
    cid = int(course.rsplit("/", 1)[1])
    for options in ({"request_delay_sec": -1}, {"whisper_device": "unknown"}, {"hf_endpoint": "bad"}):
        assert client.put("/api/settings", json=options).status_code == 422
    assert client.post("/api/batches", json={"selections": [{"course_id": cid, "pages": [3]}], "selected_skills": ["quality"]}).status_code == 400
