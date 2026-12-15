"""快捷处理只负责校验输入和选择分集，执行、重试与缓存仍走原有队列。"""
from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass, replace
from typing import Any

from app.core.bilibili_adapter import BilibiliAdapterError, YtDlpBilibiliAdapter
from app.core.db import Database
from app.core.parsers import BVID_RE, URL_RE, InvalidBilibiliInputError, ParsedLink, parse_bilibili_input
from app.services.batch_runner import MAX_BATCH_EPISODES, BatchSelectionItem, BatchValidationError, add_to_inbox


@dataclass
class LinkPreview:
    links: list[tuple[int, ParsedLink]]
    errors: list[str]
    duplicates: int
    can_set_pages: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "items": [
                {"line": line, "bvid": link.bvid, "page": link.preselected_p or (1 if link.bvid else None),
                 "title": link.title_hint, "short": bool(link.short_url)}
                for line, link in self.links
            ],
            "errors": self.errors,
            "duplicates": self.duplicates,
            "can_set_pages": self.can_set_pages,
        }

    def resolve(self, delay: float, adapter: YtDlpBilibiliAdapter) -> list[ParsedLink]:
        if self.errors:
            raise BatchValidationError(self.errors[0])
        if not self.links:
            raise BatchValidationError("请先粘贴视频链接或 BV 号。")
        seen: set[tuple[str, int]] = set()
        result = []
        requested = False
        for line, link in self.links:
            if link.short_url:
                if requested:
                    time.sleep(delay)
                requested = True
                try:
                    link = adapter.resolve_short_link(link)
                except BilibiliAdapterError as exc:
                    hint = "请稍后重试" if exc.code in {"rate_limited", "captcha_blocked"} else "可改用完整视频链接或 BV 号"
                    raise BatchValidationError(f"第 {line} 行短链展开失败，{hint}。") from None
            target = (link.canonical_key(), link.preselected_p or 1)
            if target not in seen:
                seen.add(target)
                result.append(link)
        return result


def parse_page_range(text: str) -> list[int]:
    """只按用户输入的范围展开，不请求目录。先检查跨度，避免超大范围占用内存。"""
    value = unicodedata.normalize("NFKC", text).strip()
    value = re.sub(r"\s*[-~至到–—]\s*", "-", value)
    pages = set()
    for token in re.split(r"[,、;\s]+", value):
        match = re.fullmatch(r"[pP]?([0-9]{1,9})(?:-[pP]?([0-9]{1,9}))?", token)
        if not match:
            raise InvalidBilibiliInputError("请填写分集数字或范围，例如 2-5, 8。")
        first = int(match[1])
        last = int(match[2] or match[1])
        if not 1 <= first <= last:
            raise InvalidBilibiliInputError("分集从 1 开始，范围请从小到大填写。")
        if last - first >= MAX_BATCH_EPISODES:
            raise InvalidBilibiliInputError(f"一次最多处理 {MAX_BATCH_EPISODES} 集，请缩小范围。")
        pages.update(range(first, last + 1))
        if len(pages) > MAX_BATCH_EPISODES:
            raise InvalidBilibiliInputError(f"一次最多处理 {MAX_BATCH_EPISODES} 集，请拆分后提交。")
    return sorted(pages)


def parse_video_line(raw: str) -> ParsedLink:
    urls = URL_RE.findall(raw)
    if len(urls) > 1 or (not urls and len(BVID_RE.findall(raw)) > 1):
        raise InvalidBilibiliInputError("请把每个视频分到单独一行。")
    link = parse_bilibili_input(raw)
    if link.preselected_p is None and re.search(r"[?&]p=", raw.split("#", 1)[0], re.I):
        raise InvalidBilibiliInputError("分集参数 p 必须为正整数。")
    return link


def preview_links(raw_text: str, *, offline: bool = False, page_range: str = "") -> LinkPreview:
    """解析时不联网、不写库，行号与用户粘贴的原文保持一致。"""
    preview = LinkPreview([], [], 0)
    seen = set()
    for line, raw in enumerate(raw_text.splitlines(), 1):
        raw = raw.strip()
        if not raw:
            continue
        try:
            link = parse_video_line(raw)
            if offline and link.short_url:
                raise InvalidBilibiliInputError("离线导入请使用 BV 号或完整链接。")
        except InvalidBilibiliInputError as exc:
            preview.errors.append(f"第 {line} 行 · {exc}")
            continue
        key = (link.canonical_key(), link.preselected_p or 1)
        if key in seen:
            preview.duplicates += 1
            continue
        seen.add(key)
        preview.links.append((line, link))
    if offline and len(seen) > 1:
        preview.errors.append("每次导入一集字幕，请只保留一个分集。")
    elif len(seen) > MAX_BATCH_EPISODES:
        preview.errors.append(f"一次最多处理 {MAX_BATCH_EPISODES} 集，请拆分后提交。")
    preview.can_set_pages = (not offline and not preview.errors and len(preview.links) == 1
                             and bool(preview.links[0][1].bvid))
    if page_range.strip():
        if not preview.can_set_pages:
            preview.errors.append("指定分集仅适用于一个 BV 号或完整视频链接。")
            return preview
        line, link = preview.links[0]
        try:
            pages = parse_page_range(page_range)
        except InvalidBilibiliInputError as exc:
            preview.errors.append(str(exc))
            preview.links.clear()
            return preview
        preview.links = [
            (line, replace(link, preselected_p=p, source_url=f"https://www.bilibili.com/video/{link.bvid}?p={p}"))
            for p in pages
        ]
    return preview


def select_links(db: Database, links: list[ParsedLink]) -> tuple[list[BatchSelectionItem], str]:
    selections = []
    courses = {}
    for link in links:
        if link.bvid not in courses:
            courses[link.bvid] = add_to_inbox(db, link)["course"]
        course = courses[link.bvid]
        page = link.preselected_p or 1
        if course["total_episodes"] and page > course["total_episodes"]:
            raise BatchValidationError(f"{link.bvid} 的已存目录只有 {course['total_episodes']} 集，请检查 P{page} 或刷新目录。")
        selections.append(BatchSelectionItem(course["id"], [page]))
    title = next(iter(courses.values()))["title"]
    label = f"{title} · P{selections[0].pages[0]}" if len(links) == 1 else f"{title} 等 {len(links)} 集"
    return selections, label
