from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

from app.core.config import redact_secrets


BVID_RE = re.compile(r"(?<![0-9A-Za-z])(BV[0-9A-Za-z]{10})(?![0-9A-Za-z])")
URL_RE = re.compile(r"https?://[^\s<>\"'\]）】。，、！？；]+", re.IGNORECASE)
BRACKET_TITLE_RE = re.compile(r"【([^】]{1,160})】")


class InvalidBilibiliInputError(ValueError):
    """无法识别为有效的 B 站视频输入。"""


@dataclass(frozen=True)
class ParsedLink:
    raw_input: str
    bvid: str | None
    short_url: str | None
    source_url: str
    preselected_p: int | None
    title_hint: str
    input_kind: str  # "bvid" | "full_url" | "short_url" | "share_text"

    def canonical_key(self) -> str:
        if self.bvid:
            return f"bvid:{self.bvid}"
        if self.short_url:
            return f"url:{self.short_url.rstrip('/')}"
        return f"url:{self.source_url.rstrip('/')}"


def _extract_page_from_url(url: str) -> int | None:
    try:
        qs = parse_qs(urlparse(url).query)
        page = (qs.get("p") or qs.get("P") or [""])[-1]
        if re.fullmatch(r"[0-9]{1,9}", page) and int(page) > 0:
            return int(page)
    except ValueError:
        pass
    return None


def _clean_title_hint(raw: str, url: str | None, bvid: str | None) -> str:
    m = BRACKET_TITLE_RE.search(raw)
    if m:
        return m.group(1).strip()
    text = raw
    if url:
        text = text.replace(url, " ")
    if bvid:
        text = text.replace(bvid, " ")
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[\s\-|｜:：]+$", "", text.strip())
    text = re.sub(r"^[\s\-|｜:：]+", "", text)
    # 常见 B 站分享文案前缀清理
    text = re.sub(r"^(分享视频|快来看看这个视频|推荐给你)\s*", "", text)
    return text.strip()[:160] if re.search(r"\w", text) else ""


def parse_bilibili_input(raw_text: str) -> ParsedLink:
    """解析裸 BV 号、完整链接、b23.tv 短链及带标题的分享文本。"""
    raw = (raw_text or "").strip()
    if not raw:
        raise InvalidBilibiliInputError("输入为空，请提供 BV 号、B 站链接或分享文本。")
    if re.match(r"^(?:b23\.tv|(?:[a-z0-9-]+\.)*bilibili\.com)/", raw, re.I):
        raw = "https://" + raw

    urls = URL_RE.findall(raw)
    # 链接内的 BV 号和页码必须来自同一条视频链接，不能取标题或其他域名里的 BV 号。
    bvid_match = None if urls else BVID_RE.search(raw)
    bvid = bvid_match.group(1) if bvid_match else None

    chosen_url: str | None = None
    short_url: str | None = None
    preselected_p: int | None = None

    for u in urls:
        try:
            parsed = urlparse(u.rstrip(".,;!)"))
        except ValueError:
            continue
        host = parsed.netloc.lower()
        if host == "b23.tv" and re.fullmatch(r"/[A-Za-z0-9_-]+/?", parsed.path):
            chosen_url = u
            preselected_p = _extract_page_from_url(parsed.geturl())
            short_url = "https://b23.tv" + parsed.path.rstrip("/")
            if preselected_p:
                short_url += f"?p={preselected_p}"
            break
        if re.fullmatch(r"(?:[a-z0-9-]+\.)*bilibili\.com", host):
            match = re.fullmatch(r"/video/(BV[0-9A-Za-z]{10})/?", parsed.path)
            if not match:
                continue
            chosen_url = u
            bvid = match.group(1)
            preselected_p = _extract_page_from_url(parsed.geturl())
            break

    if urls and not chosen_url:
        raise InvalidBilibiliInputError("链接不是受支持的 B 站地址（bilibili.com 或 b23.tv）。")

    if not bvid and not short_url:
        raise InvalidBilibiliInputError("未在输入中找到有效的 BV 号或 b23.tv 短链。")

    title_hint = _clean_title_hint(raw, chosen_url, bvid)

    if chosen_url and short_url:
        source_url = short_url
        input_kind = "share_text" if title_hint else "short_url"
    elif chosen_url and bvid:
        source_url = f"https://www.bilibili.com/video/{bvid}"
        if preselected_p is not None:
            source_url = f"{source_url}?p={preselected_p}"
        input_kind = "share_text" if (title_hint and raw != chosen_url) else "full_url"
    else:
        assert bvid is not None
        source_url = f"https://www.bilibili.com/video/{bvid}"
        if raw.startswith(f"{bvid}?"):
            preselected_p = _extract_page_from_url(raw)
            if preselected_p:
                source_url += f"?p={preselected_p}"
            title_hint = ""
        input_kind = "share_text" if (title_hint and raw != bvid) else "bvid"

    # 收件箱会持久化原始文案。保留文案与预选页，去除分享跟踪和可能的签名参数。
    if chosen_url:
        raw = raw.replace(chosen_url, source_url)
    elif raw.startswith(f"{bvid}?"):
        raw = source_url
    return ParsedLink(
        raw_input=redact_secrets(raw),
        bvid=bvid,
        short_url=short_url,
        source_url=source_url,
        preselected_p=preselected_p,
        title_hint=redact_secrets(title_hint),
        input_kind=input_kind,
    )
