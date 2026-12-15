import io
import json
import re
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.core.transcriber import title_terms
from app.main import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path, auto_recover=False), base_url="http://127.0.0.1") as c:
        yield c


def add(client, bv, pages, mode="episode_notes"):
    cid = client.post("/api/courses/inbox", json={"raw_text": bv}).json()["added_or_matched"][0]["course"]["id"]
    return client.post("/api/batches", json={
        "selections": [{"course_id": cid, "pages": pages}], "selected_skills": [mode] if mode else []
    }).raise_for_status().json()["batch"]


def configure(client, model="test-model"):
    client.put("/api/settings", json={
        "provider_mode": "openai_compatible", "llm_model": model,
        "llm_base_url": "http://127.0.0.1:1/v1", "llm_api_key": "local-demo-value",
    }).raise_for_status()


def import_text(client, item, text):
    client.post(f"/api/episodes/{item['episode_id']}/import-subtitle",
                data={"subtitle_text": "[01:03] " + text}).raise_for_status()


def run(client, batch):
    return client.post(f"/api/batches/{batch['id']}/run?sync=true").raise_for_status().json()["batch"]


def result(client, item):
    return client.get(f"/api/episodes/{item['episode_id']}/result").raise_for_status().json()


def reply(sid=1):
    return json.dumps({"summary": "摘要", "points": [{"text": "重点", "segment_id": sid}]})


def test_batch_independent_failure_retry_cache_and_zip(client, monkeypatch):
    batch = add(client, "BV1ApiTest01", [2, 3])
    first, second = batch["items"]
    import_text(client, first, "FIRST local-demo-value")
    import_text(client, second, "SECOND")
    assert client.post("/api/batches/1/run").status_code == 409
    configure(client)
    calls = []

    def chat(settings, messages):
        calls.append(messages[-1]["content"])
        return reply(99 if len(calls) == 2 else 1)

    monkeypatch.setattr("app.services.episode_notes.chat_completion", chat)
    done = run(client, batch)
    assert [i["status"] for i in done["items"]] == ["done", "failed"]
    assert "FIRST" in calls[0] and "SECOND" not in calls[0] and "local-demo-value" not in calls[0]
    assert "SECOND" in calls[1] and "FIRST" not in calls[1]
    res_first = result(client, first)
    assert res_first["notes"]["points"][0]["start"] == 63
    assert res_first["note_source"]["key"] == "episode_brief_notes"
    assert result(client, second)["notes"] is None
    assert result(client, second)["segments"][0]["text"] == "SECOND"
    assert client.get("/api/model-calls").json()["calls"][0]["status"] == "failed"
    retry = client.post(f"/api/batches/1/items/{second['id']}/retry?sync=true", json={})
    assert retry.json()["batch"]["status"] == "completed"
    assert len(calls) == 3 and "SECOND" in calls[-1]
    assert run(client, batch)["status"] == "completed" and len(calls) == 3
    with zipfile.ZipFile(io.BytesIO(client.get("/api/batches/1/download").content)) as z:
        assert len(z.namelist()) == 5
        assert z.read("BV1ApiTest01_P003.txt").decode() == "[01:03] SECOND\n"
        md = z.read("BV1ApiTest01_P002.md").decode()
        assert "P2 P2" not in md
        assert "?p=2&t=63" in md and "核心概览" in md and "时间戳要点" in md and "摘要" in md and "精炼正文" not in md
    import_text(client, first, "替换文本")
    assert not result(client, first)["notes"] and result(client, second)["notes"]
    assert run(client, batch)["status"] == "completed"
    assert len(calls) == 4 and "替换文本" in calls[-1]


def test_long_transcript_and_failed_recalculation(client, monkeypatch):
    configure(client)
    batch = add(client, "BV1ApiTest01", [8])
    item = batch["items"][0]
    import_text(client, item, "甲" * 3000 + "\n[02:00] " + "乙" * 3000)
    calls = []

    def chat(settings, messages):
        text = messages[1]["content"]
        calls.append(text)
        match = re.search(r"P8#(\d+)", text)
        return reply(int(match[1])) if match else '{"summary":"全片摘要"}'

    monkeypatch.setattr("app.services.episode_notes.chat_completion", chat)
    assert run(client, batch)["status"] == "completed"
    assert len(calls) == 3
    saved = result(client, item)
    assert saved["notes"]["summary"] == "全片摘要"
    assert [p["start"] for p in saved["notes"]["points"]] == [63, 120]
    configure(client, "different-model")
    monkeypatch.setattr("app.services.episode_notes.chat_completion", lambda *args: '{"summary":"没有证据"}')
    assert run(client, batch)["status"] == "partial"
    assert result(client, item) == saved


def test_saved_text_only_never_fetches_or_sends_other_episodes(client, monkeypatch):
    old = add(client, "BV1ApiTest01", [1, 2], mode=None)
    import_text(client, old["items"][0], "ONE")
    import_text(client, old["items"][1], "TWO")
    configure(client)
    batch = add(client, "BV1ApiTest01", [2, 3], "saved_text_notes")
    calls = []

    def chat(settings, messages):
        calls.append(messages[1]["content"])
        return reply()

    monkeypatch.setattr("app.services.episode_notes.chat_completion", chat)
    monkeypatch.setattr("app.services.batch_runner.YtDlpBilibiliAdapter.fetch_episode_subtitles",
                        lambda *a, **kw: pytest.fail("不应联网"))
    done = run(client, batch)
    assert [i["status"] for i in done["items"]] == ["done", "failed"]
    assert len(calls) == 1 and "TWO" in calls[0] and "ONE" not in calls[0]
    assert "未找到有效" in done["items"][1]["error_msg"]


def test_title_terms():
    assert title_terms("P2", "初识Python", "python编程", "BV1ApiTest01") == "Python"


def test_optional_schema_and_locator(client, monkeypatch):
    configure(client)
    assert client.put("/api/settings", json={"llm_structured": True}).json()["settings"]["llm_structured"]
    batch = add(client, "BV1ApiTest01", [2])
    item = batch["items"][0]
    import_text(client, item, "欢迎回来\n[02:15] 学习快速排序算法的实现")
    answers = [
        {"summary": "排序", "points": []},
        {"summary": "排序", "points": [{"segment_id": 1, "text": "快速排序算法"}]},
    ]

    def post(settings, path, body):
        fmt = body["response_format"]
        assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"]
        props = fmt["json_schema"]["schema"]["properties"]
        assert list(props) == ["summary", "points"]
        assert props["points"]["items"]["properties"]["segment_id"]["enum"] == [1, 2]
        answer = answers.pop(0)
        return {"choices": [{"message": {"content": json.dumps(answer)}}]}

    monkeypatch.setattr("app.core.llm_client._request_json", post)
    assert "缺少可回看的要点" in run(client, batch)["items"][0]["error_msg"]
    assert result(client, item)["notes"] is None
    assert run(client, batch)["status"] == "completed"
    point = result(client, item)["notes"]["points"][0]
    assert point["model_segment_id"] == 1 and point["segment_id"] == 2 and point["start"] == 135


def test_30_episodes_multiple_videos_without_subtitle_login(client, monkeypatch):
    from app.core.bilibili_adapter import AudioDownloadResult, SubtitleFetchResult
    from app.core.transcriber import TranscriptionResult

    configure(client)
    courses = client.post("/api/courses/inbox", json={"raw_text": "BV1ApiTest01\nBV1ApiTest02"}).json()
    selections = [{"course_id": item["course"]["id"], "pages": list(range(1, 16))}
                  for item in courses["added_or_matched"]]
    batch = client.post("/api/batches", json={
        "selections": selections, "selected_skills": ["episode_notes"], "auto_transcribe_if_no_sub": True,
    }).json()["batch"]
    client.put("/api/settings", json={"request_delay_sec": 0}).raise_for_status()
    downloaded = []

    def fetch(self, bvid, page, **kwargs):
        if page == 1:
            return SubtitleFetchResult(status="login_required", source="none", audio_available=True)
        return SubtitleFetchResult(status="available", source="human",
                                   segments=[{"start": 5, "end": 6, "text": f"{bvid} 第 {page} 集"}])

    def download(self, bvid, page, output_dir, **kwargs):
        path = output_dir / f"{bvid}_{page}.mp3"
        path.write_bytes(b"fixture")
        downloaded.append(path)
        return AudioDownloadResult(success=True, audio_path=str(path))

    def transcribe(self, path, **kwargs):
        return TranscriptionResult(segments=[{"start": 5, "end": 6, "text": path.stem}],
                                   device_used="cpu", compute_type="int8", elapsed_sec=1,
                                   audio_duration_sec=10, language="zh")

    calls = []
    def chat(settings, messages):
        calls.append(messages[-1]["content"])
        return reply()

    client.put("/api/site-access", json={"platform_permission": True, "content_permission": True}).raise_for_status()
    monkeypatch.setattr("app.services.batch_runner.YtDlpBilibiliAdapter.fetch_episode_subtitles", fetch)
    monkeypatch.setattr("app.services.batch_runner.YtDlpBilibiliAdapter.download_episode_audio", download)
    monkeypatch.setattr("app.services.batch_runner.SubprocessWhisperTranscriber.transcribe", transcribe)
    monkeypatch.setattr("app.services.episode_notes.chat_completion", chat)
    done = run(client, batch)
    assert [i["error_msg"] for i in done["items"] if i["status"] != "done"] == []
    assert len(downloaded) == 2 and len(set(calls)) == 30
    with zipfile.ZipFile(io.BytesIO(client.get("/api/batches/1/download").content)) as z:
        assert len(z.namelist()) == 61 and z.testzip() is None


def test_local_notes_without_key_and_without_http(client, monkeypatch):
    from app.core import local_notes

    monkeypatch.setattr(local_notes, "check_runtime", lambda: None)
    monkeypatch.setattr("app.services.episode_notes.chat_completion", lambda *a, **k: pytest.fail("不可发送字幕"))
    calls = []

    def local(messages, schema, stopped):
        assert not stopped()
        assert "本机测试" in messages[1]["content"]
        assert schema["properties"]["points"]["minItems"] == 1
        assert list(schema["properties"]) == ["summary", "points"]
        assert "具体要点" not in messages[0]["content"]
        calls.append(messages)
        return reply().replace('"text": "', '"text": "P1#1 ')

    monkeypatch.setattr(local_notes, "generate", local)
    settings = client.put("/api/settings", json={"provider_mode": "local_qwen"}).json()["settings"]
    assert not settings["has_llm_api_key"]
    batch = add(client, "BV1ApiTest01", [1])
    import_text(client, batch["items"][0], "本机测试")
    assert run(client, batch)["status"] == "completed"
    assert run(client, batch)["status"] == "completed"
    assert len(calls) == 1 and result(client, batch["items"][0])["model"] == local_notes.NAME
    assert result(client, batch["items"][0])["notes"]["points"][0]["text"] == "重点"


def test_placeholder_is_not_a_valid_note(client, monkeypatch):
    configure(client)
    batch = add(client, "BV1ApiTest01", [1])
    import_text(client, batch["items"][0], "队列是先进先出的数据结构")
    answer = json.loads(reply())
    answer["points"][0]["text"] = "P1#1 具体要点。"
    monkeypatch.setattr("app.services.episode_notes.chat_completion", lambda *args: json.dumps(answer))
    item = run(client, batch)["items"][0]
    assert item["status"] == "failed" and "占位" in item["error_msg"]
    assert result(client, item)["notes"] is None


def test_concise_summary_preserves_full_sentences():
    from app.services.episode_notes import concise_summary
    short = "编程语言用于和计算机交流。"
    assert concise_summary(short) == short
    assert concise_summary(short + "冗长的细节" * 30 + "。") == short
