from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yt_dlp

from app.core.bilibili_adapter import (
    BilibiliAdapterError,
    YtDlpBilibiliAdapter,
    classify_ytdlp_error,
    filter_and_select_subtitle_track,
    is_danmaku_track,
)
from app.core.config import redact_secrets


def permitted_adapter():
    adapter = YtDlpBilibiliAdapter()
    adapter.set_access(platform_permission=True, content_permission=True)
    return adapter


def test_danmaku_tracks_never_selected_as_subtitles() -> None:
    info = {
        "subtitles": {
            "danmaku": [{"ext": "xml", "url": "https://comment.bilibili.com/123.xml"}],
            "danmaku-top": [{"ext": "ass", "name": "danmaku"}],
        },
        "automatic_captions": {},
    }
    lang, track, source, ignored = filter_and_select_subtitle_track(info)
    assert track is None
    assert lang is None
    assert source == "none"
    assert "danmaku" in ignored
    assert is_danmaku_track("danmaku") is True
    assert is_danmaku_track("zh-CN", {"ext": "xml", "url": "https://x/a.xml"}) is True


def test_human_subtitle_preferred_over_ai_and_danmaku() -> None:
    info = {
        "subtitles": {
            "danmaku": [{"ext": "xml", "url": "https://comment.bilibili.com/1.xml"}],
            "zh-CN": [{"ext": "json3", "url": "https://i0.hdslb.com/human.json3"}],
        },
        "automatic_captions": {
            "ai-zh": [{"ext": "json3", "url": "https://i0.hdslb.com/ai.json3"}],
        },
    }
    lang, track, source, ignored = filter_and_select_subtitle_track(info)
    assert lang == "zh-CN"
    assert source == "bilibili_human"
    assert track is not None
    assert "danmaku" in ignored


def test_ai_subtitle_classified_correctly() -> None:
    info = {
        "subtitles": {},
        "automatic_captions": {
            "ai-zh": [{"ext": "bcc", "url": "https://i0.hdslb.com/ai.bcc"}],
        },
    }
    lang, track, source, _ = filter_and_select_subtitle_track(info)
    assert lang == "ai-zh"
    assert source == "bilibili_ai"
    assert track is not None


def test_error_classification_and_secret_redaction() -> None:
    code1, msg1 = classify_ytdlp_error("HTTP Error 412: Precondition Failed Cookie: SESSDATA=secret123; bili_jct=abc")
    assert code1 == "rate_limited"
    assert "secret123" not in msg1

    code2, _ = classify_ytdlp_error("Geetest captcha human verification required (-352)")
    assert code2 == "captcha_blocked"

    code3, msg3 = classify_ytdlp_error("Login required with sk-1234567890abcdef", ["sk-1234567890abcdef"])
    assert code3 == "login_required"
    assert "sk-1234567890abcdef" not in msg3

    assert "my_cookie_token" not in redact_secrets("Cookie: SESSDATA=my_cookie_token", ["my_cookie_token"])


BVID = "BV1xx411c7mD"
VIDEO_URL = f"https://www.bilibili.com/video/{BVID}"


def test_redirect_page_kept_separate_from_flat_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get(url, **kwargs):
        assert url == "https://b23.tv/mock"
        assert not kwargs["follow_redirects"]
        assert "cookies" not in kwargs
        return httpx.Response(302, headers={"Location": VIDEO_URL + "?p=3&source=ignored"})

    def extract(self, url, download):
        assert url == VIDEO_URL
        assert not download
        return {
            "id": BVID, "title": "多 P 课",
            "entries": [
                {"url": VIDEO_URL + "?p=1"},
                {"url": VIDEO_URL + "?p=3", "title": "第三集", "duration": 61},
                {"url": VIDEO_URL + "?p=3"},
            ],
        }

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", extract)
    cat = permitted_adapter().resolve_catalog("https://b23.tv/mock")
    assert cat.preselected_p == 3
    assert cat.source_url == VIDEO_URL
    assert [(ep.page, ep.title, ep.duration_sec) for ep in cat.episodes] == [(1, "P1", 0), (3, "第三集", 61)]


def test_unsupported_redirect_is_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    target = f"https://other.example/video/{BVID}"
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: httpx.Response(302, headers={"location": target}))
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", lambda *a, **kw: pytest.fail("unexpected extraction"))
    with pytest.raises(BilibiliAdapterError) as error:
        permitted_adapter().resolve_catalog("https://b23.tv/mock")
    assert error.value.code == "invalid_url"


def test_real_flat_extractor_keeps_page_metadata_without_extra_requests(monkeypatch) -> None:
    from yt_dlp.extractor.bilibili import BiliBiliIE

    pages = [
        {"page": 1, "part": "安装", "duration": 33, "cid": 11},
        {"page": 2, "part": "使用", "duration": 54, "cid": 22},
    ]
    initial = {"videoData": {"bvid": BVID, "title": "课程", "pages": pages}, "upData": {"name": "讲师"}}
    requests = []

    def webpage(self, url, *args, **kwargs):
        requests.append(url)
        return "window.__INITIAL_STATE__=" + json.dumps(initial) + ";", SimpleNamespace(url=url)

    def pagelist(self, url, *args, **kwargs):
        requests.append(url)
        return {"data": pages}

    monkeypatch.setattr(BiliBiliIE, "_download_webpage_handle", webpage)
    monkeypatch.setattr(BiliBiliIE, "_download_json", pagelist)
    monkeypatch.setattr(yt_dlp.YoutubeDL, "urlopen", lambda *a, **kw: pytest.fail("unexpected network"))
    cat = permitted_adapter().resolve_catalog(VIDEO_URL + "?p=2")
    assert cat.preselected_p == 2 and cat.author == "讲师"
    assert [(ep.title, ep.duration_sec) for ep in cat.episodes] == [("安装", 33), ("使用", 54)]
    assert requests == [VIDEO_URL, "https://api.bilibili.com/x/player/pagelist"]


@pytest.mark.parametrize(("warning", "expected"), [
    ("Subtitles are only available when logged in. Use --cookies.", "login_required"),
    ("Unable to download JSON metadata: HTTP Error 412", "rate_limited"),
    ("Geetest verification required", "captcha_blocked"),
    ("", "anon_empty"),
])
def test_extractor_warning_not_misreported_as_no_subtitle(monkeypatch, warning, expected) -> None:
    def extract(self, url, download):
        assert url == VIDEO_URL + "?p=2"
        assert not download and self.params["noplaylist"]
        if warning:
            self.report_warning(warning)
        return {"duration": 50, "formats": [{"acodec": "none"}], "subtitles": {"danmaku": [{"ext": "xml"}]}}

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", extract)
    result = permitted_adapter().fetch_episode_subtitles(BVID, 2)
    assert result.status == expected
    assert not result.audio_available


@pytest.mark.parametrize("text", [
    "Cookie: SESSDATA=fixture==; bili_jct=fake",
    "# Netscape HTTP Cookie File\n#HttpOnly_.bilibili.com\tTRUE\t/\tTRUE\t0\tSESSDATA\tfixture==\n"
    ".example.org\tTRUE\t/\tTRUE\t0\tignored\tdummy",
])
def test_cookie_header_and_netscape_are_read_only(tmp_path: Path, monkeypatch, text: str) -> None:
    cookie = tmp_path / "input.txt"
    cookie.write_text(text, encoding="utf-8")

    def extract(self, url, download):
        assert "SESSDATA=fixture==" in self.cookiejar.get_cookie_header(url)
        assert not self.cookiejar.get_cookie_header("https://example.org/")
        return {"title": "test", "id": BVID}

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", extract)
    adapter = permitted_adapter()
    adapter.resolve_catalog(BVID, cookie_path=str(cookie))
    assert cookie.read_text(encoding="utf-8") == text
    pasted = io.StringIO(text)
    for _ in range(2):
        adapter.resolve_catalog(BVID, cookie_path=pasted)
    assert pasted.getvalue() == text


def test_error_does_not_include_signed_url_or_match_digits_in_bvid() -> None:
    code, msg = classify_ytdlp_error("BV1ab412c7xy: HTTP Error 404 at https://subtitle.example/?auth_key=private")
    assert code == "invalid_url" and "private" not in msg


@pytest.mark.parametrize(("status", "expected"), [
    (401, "login_required"), (403, "access_restricted"), (412, "rate_limited"), (429, "rate_limited"),
])
def test_remote_subtitle_errors_stop_fallback_without_forwarding_credentials(monkeypatch, status, expected) -> None:
    signed = "https://i0.hdslb.com/subtitle.json?auth_key=private"
    track = {"url": signed, "http_headers": {"Cookie": "dummy", "Authorization": "dummy"}}
    info = {"subtitles": {"zh-CN": [track], "ai-zh": [{"data": "[00:05] 不应回退"}]}}

    def get(url, headers, **kwargs):
        assert "Cookie" not in headers and "Authorization" not in headers
        return httpx.Response(status, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", lambda *a, **kw: info)
    res = permitted_adapter().fetch_episode_subtitles(BVID, 1)
    assert res.status == expected and "private" not in res.error_message
    assert not res.segments


def test_malformed_or_empty_subtitles_fall_back_to_next_real_track(monkeypatch) -> None:
    info = {
        "formats": [{"acodec": "aac"}],
        "subtitles": {
            "zh-CN": [
                {"url": "https://example.org/bad.xml?token=ignored"},
                {"ext": "bcc", "data": '{"body":[{"from":"bad","content":"abc"}]}'},
                {"ext": "srt", "data": ""},
            ],
            "ai-zh": [{"ext": "srt", "data": "1\n00:00:02,000 --> 00:00:05,000\n回退成功"}],
        },
    }
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: pytest.fail("unexpected request"))
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", lambda *a, **kw: info)
    result = permitted_adapter().fetch_episode_subtitles(BVID, 1)
    assert result.status == "available" and result.audio_available
    assert result.source == "bilibili_ai" and result.segments[0]["text"] == "回退成功"
    assert result.ignored_tracks == ["zh-CN:danmaku"]


def test_partial_files_are_not_downloaded_audio(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / f"{BVID}_p1.m4a.part").write_bytes(b"partial")
    (tmp_path / f"{BVID}_p1.mp3").touch()
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", lambda *a, **kw: {"duration": 120})
    adapter = permitted_adapter()
    result = adapter.download_episode_audio(BVID, 1, tmp_path)
    assert not result.success and result.error_code == "audio_missing"
    cancelled = adapter.download_episode_audio(BVID, 1, tmp_path, cancel_check=lambda: True)
    assert cancelled.error_code == "cancelled"


def test_no_video_fallback_for_audio(monkeypatch):
    info = {"formats": [{"vcodec": "h264", "acodec": "aac"}]}
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", lambda *a, **kw: info)
    result = permitted_adapter().fetch_episode_subtitles(BVID, 1)
    assert not result.audio_available
