from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any


HEADER_META_RE = re.compile(r"^>\s*来源课程：(.+?)\s*\|\s*原视频：(https?://\S+)")
TERM_RE = re.compile(r"[a-z0-9_.\-+#]+|[\u4e00-\u9fff]+", re.IGNORECASE)
JUMP_LINK_RE = re.compile(r"https?://www\.bilibili\.com/video/BV[0-9A-Za-z]{10}(?:\?p=\d+&t=\d+)?")


def tokenize_mixed(text: str) -> list[str]:
    """中英文混合分词：英文/数字整词 + 汉字二元组与单字，用于离线 BM25 测试检索。"""
    tokens: list[str] = []
    for match in TERM_RE.findall((text or "").lower()):
        if re.fullmatch(r"[\u4e00-\u9fff]+", match):
            if len(match) == 1:
                tokens.append(match)
            else:
                for i in range(len(match) - 1):
                    tokens.append(match[i : i + 2])
                if len(match) <= 4:
                    tokens.append(match)
        else:
            tokens.append(match)
    return tokens


@dataclass
class MarkdownChunk:
    bvid: str
    course_title: str
    source_url: str
    section: str
    text: str
    frequencies: Counter[str]
    token_count: int


class IsolatedTestRag:
    """
    隔离测试资料库：只读加载导出的 Markdown 推荐卡，按 ## 标题切分，
    验证课程是否能被学习者自然语言问题检索命中，且对未覆盖问题不强行推荐。
    """

    def __init__(self) -> None:
        self.chunks: list[MarkdownChunk] = []
        self.chapter_terms: dict[str, dict[str, set[str]]] = {}
        self.df: dict[str, int] = {}
        self.avg_dl: float = 1.0

    def ingest_directory(self, cards_dir: Path | str) -> int:
        root = Path(cards_dir)
        files = sorted(root.glob("*.md"))
        self.chunks = []
        self.chapter_terms = {}
        # 旧版本导出可能留下已经退回待审的课程，导出包只读取本次清单确认过的内容。
        manifest = root.parent / "manifest.json"
        expected = None
        if root.name == "cards" and manifest.is_file():
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                expected = {item["bvid"]: item["sha256"] for item in data["items"]}
            except (KeyError, TypeError, ValueError):
                expected = {}
        for f in files:
            if not f.is_file() or f.is_symlink() or (expected is not None and f.stem not in expected):
                continue
            try:
                text = f.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if expected is not None and hashlib.sha256(text.encode("utf-8")).hexdigest().upper() != expected[f.stem]:
                continue
            self._ingest_file(f, text)
        self._build_index()
        return len(self.chunks)

    def _ingest_file(self, md_path: Path, text: str) -> None:
        lines = text.splitlines()
        doc_title = md_path.stem
        doc_url = ""
        for ln in lines[:12]:
            if ln.startswith("# "):
                doc_title = ln[2:].strip()
            elif "原视频链接" in ln and "http" in ln:
                m = re.search(r"(https?://\S+)", ln)
                if m:
                    doc_url = m.group(1)

        sections = re.split(r"(?m)^##\s+", text)
        for sec in sections[1:]:
            sec_lines = sec.splitlines()
            sec_name = sec_lines[0].strip() if sec_lines else "正文"
            sec_body = "\n".join(sec_lines[1:]).strip()
            course_title = doc_title
            source_url = doc_url
            for ln in sec_lines[1:5]:
                hm = HEADER_META_RE.match(ln.strip())
                if hm:
                    course_title = hm.group(1).strip()
                    source_url = hm.group(2).strip()
                    break
            for line in sec_lines[1:]:
                for link in JUMP_LINK_RE.findall(line):
                    if link.startswith(f"https://www.bilibili.com/video/{md_path.stem}?p="):
                        terms = self.chapter_terms.setdefault(md_path.stem, {}).setdefault(link, set())
                        terms.update(tokenize_mixed(line.replace(link, "")))
            full_text = f"{course_title}\n{sec_name}\n{sec_body}"
            tokens = tokenize_mixed(full_text)
            self.chunks.append(
                MarkdownChunk(
                    bvid=md_path.stem,
                    course_title=course_title,
                    source_url=source_url,
                    section=sec_name,
                    text=sec_body,
                    frequencies=Counter(tokens),
                    token_count=len(tokens),
                )
            )

    def _build_index(self) -> None:
        self.df = {}
        if not self.chunks:
            self.avg_dl = 1.0
            return
        total_len = 0
        for ch in self.chunks:
            total_len += ch.token_count
            for tok in ch.frequencies:
                self.df[tok] = self.df.get(tok, 0) + 1
        self.avg_dl = max(1.0, total_len / len(self.chunks))

    def query(self, question: str, top_k: int = 3, min_score: float = 1.2) -> dict[str, Any]:
        if top_k < 1:
            raise ValueError("top_k 必须大于 0。")
        q_tokens = tokenize_mixed(question)
        if not q_tokens or not self.chunks:
            return {"question": question, "abstained": True, "reason": "资料库为空或问题无有效关键词。", "hits": []}

        q_unique = sorted(set(q_tokens))
        n_docs = len(self.chunks)
        k1 = 1.5
        b = 0.75

        scored: list[tuple[float, int, MarkdownChunk]] = []
        for ch in self.chunks:
            tf_map = ch.frequencies
            dl = ch.token_count
            score = 0.0
            matched = 0
            for qt in q_unique:
                tf = tf_map.get(qt, 0)
                if tf == 0:
                    continue
                matched += 1
                df = self.df.get(qt, 0)
                idf = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
                denom = tf + k1 * (1 - b + b * dl / self.avg_dl)
                score += idf * (tf * (k1 + 1)) / max(1e-6, denom)
            if matched > 0:
                scored.append((score, matched, ch))

        scored.sort(key=lambda x: (-x[0], -x[1]))
        if not scored:
            return {"question": question, "abstained": True, "reason": "未命中任何已认可课程卡。", "hits": []}

        # 按课程去重，保留每个课程得分最高的切片
        best_by_bvid: dict[str, tuple[float, int, MarkdownChunk]] = {}
        for sc, matched, ch in scored:
            if ch.bvid not in best_by_bvid:
                best_by_bvid[ch.bvid] = (sc, matched, ch)

        top_items = list(best_by_bvid.values())[:top_k]
        best_score, best_matched, _ = top_items[0]
        coverage_ratio = best_matched / max(1, len(q_unique))

        if best_score < min_score or (best_matched < 2 and coverage_ratio < 0.35):
            return {
                "question": question,
                "abstained": True,
                "reason": "已审核资料库未充分覆盖该问题，不强行推荐。",
                "best_score": round(best_score, 3),
                "hits": [],
            }

        hits = []
        for sc, matched, ch in top_items:
            if sc < min_score * 0.6 or (matched < 2 and matched / len(q_unique) < 0.35):
                continue
            # 最佳命中可能是问答段落，另按章节与问题的重合词数排序原片链接。
            chapters = self.chapter_terms.get(ch.bvid, {})
            links = sorted(chapters, key=lambda url: -len(chapters[url].intersection(q_unique)))
            hits.append(
                {
                    "bvid": ch.bvid,
                    "title": ch.course_title,
                    "url": ch.source_url,
                    "section": ch.section,
                    "jump_links": links or ([ch.source_url] if ch.source_url else []),
                    "score": round(sc, 3),
                    "matched_terms": matched,
                    "reason": f"命中《{ch.course_title}》的「{ch.section}」章节",
                    "excerpt": ch.text[:220],
                }
            )

        if not hits:
            return {
                "question": question,
                "abstained": True,
                "reason": "已审核资料库未充分覆盖该问题，不强行推荐。",
                "hits": [],
            }

        return {
            "question": question,
            "abstained": False,
            "hits": hits,
        }
