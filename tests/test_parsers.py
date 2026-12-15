from __future__ import annotations

import pytest

from app.core.parsers import InvalidBilibiliInputError, parse_bilibili_input


def test_parse_bare_bvid() -> None:
    res = parse_bilibili_input("BV1xx411c7mD")
    assert res.bvid == "BV1xx411c7mD"
    assert res.source_url == "https://www.bilibili.com/video/BV1xx411c7mD"
    assert res.preselected_p is None
    assert res.canonical_key() == "bvid:BV1xx411c7mD"


def test_parse_full_url_with_page() -> None:
    res = parse_bilibili_input("https://www.bilibili.com/video/BV1ab4y1c7xy?p=3&spm_id_from=333.999")
    assert res.bvid == "BV1ab4y1c7xy"
    assert res.preselected_p == 3
    assert res.source_url == "https://www.bilibili.com/video/BV1ab4y1c7xy?p=3"


def test_parse_b23_short_url() -> None:
    res = parse_bilibili_input("https://b23.tv/abc123XYZ")
    assert res.short_url == "https://b23.tv/abc123XYZ"
    assert res.source_url == "https://b23.tv/abc123XYZ"
    assert parse_bilibili_input("b23.tv/abc123XYZ。").input_kind == "short_url"
    assert parse_bilibili_input("www.bilibili.com/video/BV1xx411c7mD?p=5").preselected_p == 5


def test_parse_share_text_with_title() -> None:
    res = parse_bilibili_input("【FastAPI 零基础到上线】 https://b23.tv/xyz987")
    assert res.title_hint == "FastAPI 零基础到上线"
    assert res.short_url == "https://b23.tv/xyz987"
    assert res.input_kind == "share_text"


@pytest.mark.parametrize("bad", ["", "   ", "https://example.com/watch?v=123", "不是视频链接"])
def test_invalid_inputs_rejected(bad: str) -> None:
    with pytest.raises(InvalidBilibiliInputError):
        parse_bilibili_input(bad)


@pytest.mark.parametrize("bad", [
    "https://b23.tv.example.org/abc",
    "https://b23.tv@other.example/abc",
    "https://fakebilibili.com/video/BV1xx411c7mD",
    "https://other.example/video/BV1xx411c7mD",
    "https://www.bilibili.com/?redirect=BV1xx411c7mD",
    "https://b23.tv/",
    "https://[broken",
])
def test_only_video_links_on_supported_domains_are_accepted(bad: str) -> None:
    with pytest.raises(InvalidBilibiliInputError):
        parse_bilibili_input(bad)


def test_video_url_takes_precedence_over_title_and_other_urls() -> None:
    link = parse_bilibili_input("【对比 BV1xx411c7mD 】 https://m.bilibili.com/video/BV1ab4y1c7xy/?p=3。")
    assert link.bvid == "BV1ab4y1c7xy"
    assert link.preselected_p == 3
    short = parse_bilibili_input("【对比 BV1xx411c7mD 】 http://b23.tv/abc/?spm=xyz&p=2#clip。")
    assert short.bvid is None
    assert short.source_url == "https://b23.tv/abc?p=2"


def test_page_comes_only_from_valid_query_parameter() -> None:
    assert parse_bilibili_input("分享BV1xx411c7mD给同学").bvid == "BV1xx411c7mD"
    assert parse_bilibili_input("BV1xx411c7mD?p=4").preselected_p == 4
    url = "https://www.bilibili.com/video/BV1xx411c7mD"
    for query in ("?p=2abc", "?p=0", "#?p=2", "?p=" + "9" * 5000):
        assert parse_bilibili_input(url + query).preselected_p is None


def test_inbox_copy_omits_tracking_and_session_values() -> None:
    res = parse_bilibili_input("【示例】 https://b23.tv/demo?auth_key=test_token&p=3 SESSDATA=another_token")
    assert res.short_url == "https://b23.tv/demo?p=3"
    assert "test_token" not in res.raw_input and "another_token" not in res.raw_input
