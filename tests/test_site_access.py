"""The web app must work offline and never infer permission from a saved session."""

import io
import zipfile

import httpx
import pytest
import yt_dlp
from fastapi.testclient import TestClient

from app.core.bilibili_adapter import YtDlpBilibiliAdapter
from app.main import create_app

BASE = "http://127.0.0.1"
VIDEO = "BV1TestQueue"
CONSENT = {"platform_permission": True, "content_permission": True}


@pytest.fixture
def client(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected outbound request")

    monkeypatch.setattr(httpx, "get", unexpected)
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", unexpected)
    with TestClient(create_app(tmp_path), base_url=BASE) as c:
        yield c


def test_requires_both_permissions_and_resets_on_restart(client, tmp_path):
    assert client.get("/api/health").json()["site_enabled"] is False
    client.put("/api/settings", json={"bilibili_cookie_text": "synthetic"}).raise_for_status()
    for key in CONSENT:
        res = client.put("/api/site-access", json={**CONSENT, key: False})
        assert not res.json()["site_enabled"]
        assert client.put("/api/site-access", json={**CONSENT, key: "true"}).status_code == 422
    for value in (VIDEO, "https://b23.tv/demo"):
        assert client.post("/api/quick-start", data={"raw_text": value}).status_code == 403
    assert not client.get("/api/courses").json()["courses"]
    assert client.put("/api/site-access", json=CONSENT).json()["site_enabled"]
    with TestClient(create_app(tmp_path), base_url=BASE) as fresh:
        assert not fresh.get("/api/health").json()["site_enabled"]
        assert fresh.post("/api/quick-start", data={"raw_text": VIDEO}).status_code == 403


def test_disabled_catalog_queue_and_retry_never_contact_site(client):
    result = client.post("/api/courses/inbox", json={"raw_text": VIDEO}).json()
    cid = result["added_or_matched"][0]["course"]["id"]
    assert client.post(f"/api/courses/{cid}/resolve").status_code == 403
    batch = client.post("/api/batches", json={
        "selections": [{"course_id": cid, "pages": [1]}], "selected_skills": [],
        "auto_transcribe_if_no_sub": True,
    }).json()["batch"]
    path = f"/api/batches/{batch['id']}"
    item = batch["items"][0]["id"]
    for action in ("run", "resume", f"items/{item}/retry"):
        res = client.post(f"{path}/{action}?sync=true", json={"force_transcribe": True})
        assert res.raise_for_status().json()["batch"]["items"][0]["error_code"] == "site_disabled"


def test_revoke_between_subtitle_and_audio(client, monkeypatch):
    def fake(self, url, download):
        assert not download
        client.put("/api/site-access", json={**CONSENT, "platform_permission": False}).raise_for_status()
        return {"id": VIDEO, "formats": [{"acodec": "aac"}]}

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", fake)
    client.put("/api/site-access", json=CONSENT).raise_for_status()
    course = client.post("/api/courses/inbox", json={"raw_text": VIDEO}).json()["added_or_matched"][0]
    batch = client.post("/api/batches", json={
        "selections": [{"course_id": course["course"]["id"], "pages": [1]}],
        "selected_skills": [], "auto_transcribe_if_no_sub": True,
    }).json()["batch"]
    res = client.post(f"/api/batches/{batch['id']}/run?sync=true").json()["batch"]
    assert res["items"][0]["error_code"] == "site_disabled"


def test_offline_import_and_download_need_no_permission(client):
    data = {"raw_text": VIDEO, "offline": True, "subtitle_text": "[00:03] 先入先出"}
    batch = client.post("/api/quick-start", data=data).raise_for_status().json()["batch"]
    archive = client.get(f"/api/batches/{batch['id']}/download").raise_for_status()
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        assert set(z.namelist()) == {"目录.txt", VIDEO + "_P001.txt"}
        assert "先入先出" in z.read(VIDEO + "_P001.txt").decode()
    assert not client.get("/api/health").json()["site_enabled"]


def test_workbench_rejects_other_origins_and_hostnames(client):
    assert client.get("/", headers={"host": "untrusted.invalid"}).status_code == 400
    assert client.put("/api/site-access", json=CONSENT, headers={"origin": "null"}).status_code == 403
    page = client.get("/")
    assert "script-src 'self';" in page.headers["content-security-policy"]
    assert "onclick=" not in page.text
    assert page.headers["x-frame-options"] == "DENY"
    assert not client.get("/api/health").json()["site_enabled"]


def test_adapter_alone_is_disabled(client, tmp_path):
    adapter = YtDlpBilibiliAdapter()
    assert adapter.fetch_episode_subtitles(VIDEO, 1).error_code == "site_disabled"
    assert adapter.download_episode_audio(VIDEO, 1, tmp_path).error_code == "site_disabled"


def test_recovery_never_inherits_previous_session(client, tmp_path):
    from app.services.batch_runner import recover_interrupted_tasks

    client.put("/api/site-access", json=CONSENT).raise_for_status()
    course = client.post("/api/courses/inbox", json={"raw_text": VIDEO}).json()["added_or_matched"][0]
    bid = client.post("/api/batches", json={
        "selections": [{"course_id": course["course"]["id"], "pages": [2]}], "selected_skills": [],
    }).json()["batch"]["id"]
    with client.app.state.db.session() as conn:
        conn.execute("UPDATE batches SET status='running' WHERE id=?", (bid,))
        conn.execute("UPDATE batch_items SET status='fetching' WHERE batch_id=?", (bid,))
    restarted = create_app(tmp_path, auto_recover=False)
    state = restarted.state
    assert recover_interrupted_tasks(state.db, state.paths) == [bid]
    item = client.get(f"/api/batches/{bid}").json()["batch"]["items"][0]
    assert item["error_code"] == "site_disabled"


def test_authorized_ai_subtitle_avoids_audio_and_whisper(client, monkeypatch):
    calls = []

    def subtitle_only(self, url, download):
        calls.append((url, download))
        return {"id": VIDEO, "subtitles": {"ai-zh": [{"data": "[00:03] 先入先出"}]}}

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", subtitle_only)
    client.put("/api/site-access", json=CONSENT).raise_for_status()
    course = client.post("/api/courses/inbox", json={"raw_text": VIDEO}).json()["added_or_matched"][0]
    bid = client.post("/api/batches", json={
        "selections": [{"course_id": course["course"]["id"], "pages": [2]}],
        "selected_skills": [], "auto_transcribe_if_no_sub": True,
    }).json()["batch"]["id"]
    item = client.post(f"/api/batches/{bid}/run?sync=true").json()["batch"]["items"][0]
    assert calls == [(f"https://www.bilibili.com/video/{VIDEO}?p=2", False)]
    assert item["subtitle_source"] == "bilibili_ai" and item["transcribe_status"] == "skipped_has_subtitle"
    assert not item["audio_path"]
