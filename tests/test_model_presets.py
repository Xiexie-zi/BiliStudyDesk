import hashlib
import json
import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import API_PROTOCOLS
from app.main import create_app


CATALOG = json.loads((Path(__file__).parents[1] / "app/static/providers.json").read_text("utf-8"))
DOMESTIC = {
    "kimi": "api.moonshot.cn/v1", "qwen": "dashscope.aliyuncs.com/compatible-mode/v1",
    "mimo": "api.xiaomimimo.com/v1", "minimax": "api.minimax.cn/v1",
    "deepseek": "api.deepseek.com", "glm": "open.bigmodel.cn/api/paas/v4",
    "doubao": "ark.cn-beijing.volces.com/api/v3", "siliconflow": "api.siliconflow.cn/v1",
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    def deny(*a, **kw):
        pytest.fail("不允许真实模型请求")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", deny)
    with TestClient(create_app(tmp_path, auto_recover=False), base_url="http://127.0.0.1") as c:
        yield c


def preset(name):
    item = next(it for it in CATALOG if it["id"] == name)
    return {"provider_mode": item["protocol"], "llm_base_url": item["url"], "llm_model": item["models"][0],
            "llm_api_key": name + "-test-key"}


def test_ui_catalog_uses_supported_protocols_and_unique_targets(client):
    data = client.get("/static/providers.json").json()
    assert {it["protocol"] for it in data} == API_PROTOCOLS
    assert len({it["id"] for it in data}) == len(data)
    assert len({(it["protocol"], it["url"]) for it in data}) == len(data)
    assert all(it["docs"].startswith("https://") and it["label"] for it in data)


def test_frontend_asset_versions_match_the_served_scripts(client):
    html = client.get("/")
    assert html.headers["Cache-Control"] == "no-store"
    assert client.get("/api/settings").headers["Cache-Control"] == "no-store"
    assert client.get("/static/providers.json").headers["Cache-Control"] == "no-cache"
    paths = re.findall(r'(?:href|src)="(/static/[^"]+)"', html.text)
    assert any("models.js" in path for path in paths)
    for path in paths:
        asset = client.get(path).raise_for_status()
        assert path.endswith("?v=" + hashlib.sha256(asset.content).hexdigest()[:12])


@pytest.mark.parametrize("name", DOMESTIC)
def test_domestic_presets_chat_and_headers(client, monkeypatch, name):
    cfg = preset(name)

    def request(url, **kwargs):
        assert url == "https://" + DOMESTIC[name] + "/chat/completions"
        assert kwargs["headers"]["Authorization"] == "Bearer " + cfg["llm_api_key"]
        assert kwargs["json"]["model"] == cfg["llm_model"]
        return httpx.Response(200, json={"choices": [{"message": {"content": '<think>...</think>\n{"ok":true}'}}]})

    monkeypatch.setattr(httpx, "post", request)
    assert client.post("/api/settings/test-model", json=cfg).json()["model"] == cfg["llm_model"]


def test_opt_in_profiles_switch_keys_keep_session_and_avoid_leaks(client, monkeypatch):
    route = "/api/settings/profiles"
    cookie = "SESSDATA=demo-cookie-value"
    first, second = preset("kimi"), preset("qwen")
    assert client.put("/api/settings", json=first).is_success
    assert not client.get(route).json()["profiles"]
    assert client.post(route, json={"model_revision": "stale"}).status_code == 409
    ids = []
    for settings in [first, second, second]:
        saved = client.put("/api/settings", json=settings).json()["settings"]
        response = client.post(route, json={"model_revision": saved["model_revision"]})
        assert settings["llm_api_key"] not in response.text
        profiles = response.json()["profiles"]
        ids.append(next(row["id"] for row in profiles if row["llm_model"] == settings["llm_model"]))
    assert ids[1] == ids[2] and len(profiles) == 2
    assert client.put("/api/settings", json={"bilibili_cookie_text": cookie, "whisper_device": "cpu"}).is_success
    active = client.post(f"{route}/{ids[0]}/activate", json={"llm_base_url": "https://other.invalid"})
    assert cookie not in active.text and first["llm_api_key"] not in active.text
    s = active.json()["settings"]
    assert s["has_bilibili_cookie"] and s["whisper_device"] == "cpu" and s["llm_base_url"] == first["llm_base_url"]

    def probe(url, **kwargs):
        assert url == first["llm_base_url"] + "/chat/completions"
        assert kwargs["headers"]["Authorization"] == "Bearer " + first["llm_api_key"]
        assert cookie not in str(kwargs)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok":true}'}}]})

    monkeypatch.setattr(httpx, "post", probe)
    assert client.post("/api/settings/test-model", json={}).is_success
    assert len(client.delete(f"{route}/{ids[0]}").json()["profiles"]) == 1
    assert client.post(f"{route}/{ids[0]}/activate").status_code == 404
    assert client.get("/api/settings").json()["settings"] == s


def test_upgrade_keeps_legacy_api_settings_and_transcript(tmp_path):
    # 临时库模拟旧版没有收藏表、密钥版本和协议记忆字段的安装。
    app = create_app(tmp_path, auto_recover=False)
    with TestClient(app, base_url="http://127.0.0.1") as old:
        old.put("/api/settings", json=preset("qwen")).raise_for_status()
        task = old.post("/api/quick-start", data={
            "raw_text": "BV1ApiTest01?p=5", "offline": True, "subtitle_text": "[00:08] 旧版字幕",
        }).raise_for_status().json()["batch"]
        result_path = "/api/episodes/{episode_id}/result".format(**task["items"][0])
        original = old.get(result_path).raise_for_status().json()
    with app.state.db.session() as conn:
        conn.execute("DROP TABLE model_profiles")
        conn.execute("DELETE FROM settings WHERE key IN ('llm_last_protocol', 'llm_key_revision')")
    upgraded = create_app(tmp_path, auto_recover=False)
    with TestClient(upgraded, base_url="http://127.0.0.1") as client:
        settings = client.get("/api/settings").json()["settings"]
        assert settings["llm_protocol"] == "openai_compatible" and settings["has_llm_api_key"]
        assert upgraded.state.db.load_settings().llm_api_key == preset("qwen")["llm_api_key"]
        assert client.get(result_path).raise_for_status().json() == original
        assert not client.get("/api/settings/profiles").json()["profiles"]
        with upgraded.state.db.session() as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not conn.execute("PRAGMA foreign_key_check").fetchall()
