from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.config import API_PROTOCOLS, AppSettings, redact_secrets
from app.db import Database, utc_now_iso
from app.llm_client import chat_completion, model_base_url, parse_model_json, validate_model_settings
from app.transcriber import TranscriptionCancelledError, format_timestamp, load_transcript_file


VISUAL_CUE_PATTERNS = [
    "看屏幕",
    "看这里",
    "这段代码",
    "如图所示",
    "如下图所示",
    "点击这里",
    "控制台输出",
    "界面上",
    "屏幕上的",
    "画面中",
    "左边这个",
    "右边这个",
]

TECH_TERM_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9_.\-+#/]{0,27}[A-Za-z0-9_+#](?![A-Za-z0-9_])")


def build_bilibili_jump_url(bvid: str, page: int, start_sec: float) -> str:
    sec = max(0, int(start_sec))
    return f"https://www.bilibili.com/video/{bvid}?p={page}&t={sec}"


def chunk_episode_segments(
    page: int,
    episode_title: str,
    segments: list[dict[str, Any]],
    max_chars_per_chunk: int = 2600,
) -> list[dict[str, Any]]:
    """按字符预算将单集时间戳字幕切片，保留分集号与段落编号以便合并后程序生成跳转链接。"""
    chunks: list[dict[str, Any]] = []
    cur_segs: list[dict[str, Any]] = []
    cur_len = 0

    for seg in segments:
        seg_id = int(seg.get("id") or 0)
        start = float(seg.get("start") or 0.0)
        end = float(seg.get("end") or start)
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        prefix = f"[P{page}#{seg_id} {format_timestamp(start)}] "
        budget = max_chars_per_chunk - len(prefix)
        if budget < 1:
            raise ValueError("分块预算不足以放入字幕时间戳。")
        # 手工导入的字幕可能一整集只有一长段，分开后仍使用原段号和原时间。
        for offset in range(0, len(text), budget):
            part = text[offset : offset + budget]
            line = prefix + part
            if cur_segs and cur_len + len(line) > max_chars_per_chunk:
                chunks.append({"page": page, "episode_title": episode_title, "segments": cur_segs})
                cur_segs = []
                cur_len = 0
            cur_segs.append({"page": page, "segment_id": seg_id, "start": start, "end": end, "text": part, "line": line})
            cur_len += len(line) + 1

    if cur_segs:
        chunks.append(
            {
                "page": page,
                "episode_title": episode_title,
                "segments": cur_segs,
            }
        )
    return chunks


def format_coverage_scope(analyzed_pages: list[int], total_episodes: int) -> str:
    if not analyzed_pages:
        return "尚未分析任何分集"
    pages_str = ", ".join(f"P{p}" for p in sorted(set(analyzed_pages)))
    if total_episodes > 0:
        return f"已分析 {pages_str}（共 {total_episodes} 集）"
    return f"已分析 {pages_str}"


def _extract_segment_index(episodes_data: list[dict[str, Any]]) -> dict[tuple[int, int], dict[str, Any]]:
    index: dict[tuple[int, int], dict[str, Any]] = {}
    for ep in episodes_data:
        page = int(ep["page"])
        for seg in ep["segments"]:
            sid = int(seg["id"])
            index[(page, sid)] = {
                "page": page,
                "segment_id": sid,
                "start": float(seg.get("start") or 0.0),
                "end": float(seg.get("end") or 0.0),
                "text": str(seg.get("text") or ""),
            }
    return index


def _attach_jump_url(
    bvid: str,
    seg_index: dict[tuple[int, int], dict[str, Any]],
    page: int,
    segment_id: int,
) -> tuple[float, str, str]:
    hit = seg_index.get((page, segment_id))
    if hit:
        start = hit["start"]
        return start, format_timestamp(start), build_bilibili_jump_url(bvid, page, start)
    raise ValueError(f"字幕中不存在证据 P{page}#{segment_id}。")


def _extract_tech_terms(texts: list[str], limit: int = 12) -> list[str]:
    counts: dict[str, int] = {}
    stopwords = {"http", "https", "www", "bilibili", "com", "video", "ok", "bug"}
    for t in texts:
        for m in TECH_TERM_RE.findall(t):
            low = m.lower()
            if low in stopwords or len(m) < 2:
                continue
            counts[m] = counts.get(m, 0) + 1
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))
    return [k for k, _ in ordered[:limit]]


def _run_local_extractive_skill(
    skill_key: str,
    course: dict[str, Any],
    episodes_data: list[dict[str, Any]],
    prompt_template: str,
) -> dict[str, Any]:
    bvid = course["bvid"]
    title = course.get("title") or bvid
    analyzed_pages = [int(ep["page"]) for ep in episodes_data]
    total_episodes = int(course.get("total_episodes") or 0)
    coverage = format_coverage_scope(analyzed_pages, total_episodes)
    seg_index = _extract_segment_index(episodes_data)

    all_texts: list[str] = []
    all_segs_flat: list[tuple[int, dict[str, Any]]] = []
    visual_hits: list[dict[str, Any]] = []
    for ep in episodes_data:
        p = int(ep["page"])
        for seg in ep["segments"]:
            txt = str(seg.get("text") or "").strip()
            all_texts.append(txt)
            all_segs_flat.append((p, seg))
            if any(cue in txt for cue in VISUAL_CUE_PATTERNS):
                visual_hits.append(
                    {
                        "page": p,
                        "segment_id": int(seg["id"]),
                        "start_sec": float(seg.get("start") or 0.0),
                        "timestamp": format_timestamp(float(seg.get("start") or 0.0)),
                        "url": build_bilibili_jump_url(bvid, p, float(seg.get("start") or 0.0)),
                        "text": txt,
                    }
                )

    terms = _extract_tech_terms(all_texts)
    total_segs = len(all_segs_flat)
    total_chars = sum(len(t) for t in all_texts)
    terms_label = "、".join(terms[:6]) if terms else f"《{title}》"
    insufficient_material = total_segs < 3 or total_chars < 60

    def representative_segments(limit: int):
        # 从前、中、后各段提取有内容的片段，避免证据全落在第一集开场白。
        n = min(limit, total_segs)
        for i in range(n):
            group = all_segs_flat[i * total_segs // n : (i + 1) * total_segs // n]
            yield max(group, key=lambda pair: min(len(pair[1]["text"]), 80))

    if skill_key == "overview":
        evidences = []
        for p, seg in representative_segments(3):
            st, ts, url = _attach_jump_url(bvid, seg_index, p, int(seg["id"]))
            evidences.append(
                {
                    "page": p,
                    "segment_id": int(seg["id"]),
                    "start_sec": st,
                    "timestamp": ts,
                    "url": url,
                    "note": str(seg["text"])[:80],
                }
            )
        excerpts = "；".join(f"P{e['page']}「{e['note'][:45]}」" for e in evidences)
        gap_note = "（材料较少，请结合原片复核）" if insufficient_material else ""
        return {
            "coverage_scope": coverage,
            "summary": f"《{title}》（{coverage}）的口播摘录包括 {excerpts}。{gap_note}",
            "target_audience": f"想了解 {terms_label} 的同学，所需基础待确认",
            "learning_outcomes": [f"了解 {terms_label} 的讲解内容"],
            "evidence_refs": evidences,
            "material_gap": "字幕片段过少，不足以覆盖全课" if insufficient_material else "",
        }

    if skill_key == "content":
        chapters: list[dict[str, Any]] = []
        for ep in episodes_data:
            p = int(ep["page"])
            ep_title = ep.get("title") or ""
            label = f"P{p}" if not ep_title or ep_title == f"P{p}" else f"P{p} {ep_title}"
            segs = ep["segments"]
            if not segs:
                continue
            step = max(1, len(segs) // 3)
            picked = [segs[0]]
            if len(segs) > 2:
                picked.append(segs[min(step, len(segs) - 1)])
            if len(segs) > 5:
                picked.append(segs[min(step * 2, len(segs) - 1)])
            for idx, seg in enumerate(picked, start=1):
                sid = int(seg["id"])
                st, ts, url = _attach_jump_url(bvid, seg_index, p, sid)
                txt = str(seg["text"])
                needs_vis = any(cue in txt for cue in VISUAL_CUE_PATTERNS)
                chapters.append(
                    {
                        "title": f"{label} - 片段 {idx}",
                        "summary": txt[:120],
                        "page": p,
                        "segment_id": sid,
                        "start_sec": st,
                        "timestamp": ts,
                        "url": url,
                        "needs_visual_review": needs_vis,
                    }
                )
        return {"coverage_scope": coverage, "chapters": chapters}

    if skill_key == "knowledge":
        steps_and_examples: list[dict[str, Any]] = []
        for p, seg in representative_segments(5):
            sid = int(seg["id"])
            st, ts, url = _attach_jump_url(bvid, seg_index, p, sid)
            steps_and_examples.append(
                {
                    "topic": f"P{p} 关键讲解 ({ts})",
                    "detail": str(seg["text"])[:140],
                    "page": p,
                    "segment_id": sid,
                    "start_sec": st,
                    "timestamp": ts,
                    "url": url,
                }
            )
        questions: list[str] = []
        if terms:
            questions.append(f"{terms[0]} 在本课程中的典型用法或配置步骤是什么？")
            if len(terms) > 1:
                questions.append(f"如何结合 {terms[0]} 与 {terms[1]} 解决实际问题？")
        else:
            questions.append(f"《{title}》适合什么基础的同学学习？")
        return {
            "coverage_scope": coverage,
            "concepts": terms[:8],
            "prerequisites": [],
            "steps_and_examples": steps_and_examples,
            "answerable_questions": questions,
        }

    # quality
    evidences_q: list[dict[str, Any]] = []
    for p, seg in representative_segments(4):
        sid = int(seg["id"])
        st, ts, url = _attach_jump_url(bvid, seg_index, p, sid)
        evidences_q.append(
            {
                "claim": f"P{p} 在 {ts} 处讲解：{str(seg['text'])[:70]}",
                "page": p,
                "segment_id": sid,
                "start_sec": st,
                "timestamp": ts,
                "url": url,
            }
        )

    manual_checks: list[dict[str, Any]] = []
    for vh in visual_hits[:5]:
        manual_checks.append(
            {
                "item": f"口播依赖画面演示（{vh['text'][:60]}）",
                "tag": "需回看画面",
                "page": vh["page"],
                "segment_id": vh["segment_id"],
                "start_sec": vh["start_sec"],
                "timestamp": vh["timestamp"],
                "url": vh["url"],
            }
        )
    limitations: list[str] = []
    if total_episodes > len(analyzed_pages):
        limitations.append(f"{coverage}，其余分集尚未纳入评估。")
    if visual_hits:
        limitations.append("口播提到画面或代码，需回看画面确认示例是否完整。")
    if insufficient_material:
        limitations.append("可用口播文本较短（材料不足），质量结论仅供参考，需人工核实。")
    if not limitations:
        limitations.append("以口播与字幕抽取为基础，实操代码细节建议结合原片时间点抽查。")

    return {
        "coverage_scope": coverage,
        "structure_assessment": (
            f"{coverage}，共抽取 {total_segs} 条时间戳片段。"
            + ("文本体量偏少，结构评估存在缺口。" if insufficient_material else "建议抽查下列片段的讲解顺序和衔接。")
        ),
        "example_sufficiency": (
            "检测到屏幕演示/代码引用提示，需结合画面核对示例完整性。"
            if visual_hits
            else "示例充分度待人工复核。"
        ),
        "audience_fit": f"想了解 {terms_label} 的同学，所需基础待确认",
        "limitations": limitations,
        "evidence": evidences_q,
        "manual_checks": manual_checks,
    }


def _reference_number(value: Any, prefix: str) -> int:
    match = re.fullmatch(rf"{prefix}?(\d+)", str(value).strip(), re.IGNORECASE)
    if not match:
        raise ValueError("证据缺少有效的 page 或 segment_id。")
    return int(match.group(1))


def _postprocess_llm_links(
    bvid: str,
    skill_key: str,
    payload: dict[str, Any],
    seg_index: dict[tuple[int, int], dict[str, Any]],
    coverage: str,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("模型结果应为 JSON 对象。")
    payload = dict(payload)
    for key in ("summary", "target_audience", "structure_assessment", "example_sufficiency", "audience_fit"):
        if key in payload and not isinstance(payload[key], str):
            raise ValueError(f"模型结果 {key} 应为文本。")
    for key in ("learning_outcomes", "concepts", "prerequisites", "answerable_questions", "limitations"):
        if key in payload and (
            not isinstance(payload[key], list) or any(not isinstance(v, str) for v in payload[key])
        ):
            raise ValueError(f"模型结果 {key} 应为文本列表。")
    primary = {"overview": "summary", "content": "chapters", "knowledge": "concepts", "quality": "structure_assessment"}
    value = payload.get(primary[skill_key])
    if not value or (isinstance(value, str) and not value.strip()):
        raise ValueError(f"模型结果缺少有效的 {primary[skill_key]}。")
    payload["coverage_scope"] = coverage

    def _enrich_ref_list(items: Any) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if items is None:
            return out
        if not isinstance(items, list):
            raise ValueError("证据应为列表。")
        for it in items:
            if not isinstance(it, dict):
                raise ValueError("模型结果包含无法核对的证据。")
            p = _reference_number(it.get("page"), "P")
            sid = _reference_number(it.get("segment_id"), "#")
            st, ts, url = _attach_jump_url(bvid, seg_index, p, sid)
            enriched = dict(it)
            enriched["page"] = p
            enriched["segment_id"] = sid
            enriched["start_sec"] = st
            enriched["timestamp"] = ts
            enriched["url"] = url
            out.append(enriched)
        return out

    if skill_key == "overview":
        payload["evidence_refs"] = _enrich_ref_list(payload.get("evidence_refs"))
    elif skill_key == "content":
        payload["chapters"] = _enrich_ref_list(payload.get("chapters"))
    elif skill_key == "knowledge":
        payload["steps_and_examples"] = _enrich_ref_list(payload.get("steps_and_examples"))
    elif skill_key == "quality":
        payload["evidence"] = _enrich_ref_list(payload.get("evidence"))
        payload["manual_checks"] = _enrich_ref_list(payload.get("manual_checks"))
    return payload


def _call_model_api(
    db: Database,
    settings: AppSettings,
    skill_key: str,
    prompt_template: str,
    course: dict[str, Any],
    episodes_data: list[dict[str, Any]],
    cancel_check: Callable[[], bool] | None,
    progress_callback: Callable[[str], None] | None,
    skill_name: str,
) -> tuple[dict[str, Any], int]:
    bvid = course["bvid"]
    title = course.get("title") or bvid
    analyzed_pages = [int(ep["page"]) for ep in episodes_data]
    coverage = format_coverage_scope(analyzed_pages, int(course.get("total_episodes") or 0))

    chunks: list[dict[str, Any]] = []
    for ep in episodes_data:
        chunks.extend(chunk_episode_segments(int(ep["page"]), ep.get("title") or "", ep["segments"]))

    chunk_outputs: list[dict[str, Any]] = []
    if not chunks:
        raise ValueError("没有可发给模型的有效字幕，请重新导入或转写。")
    secrets = [settings.bilibili_cookie_text, settings.llm_api_key]

    for idx, ch in enumerate(chunks, start=1):
        _check_cancelled(cancel_check)
        lines = "\n".join(s["line"] for s in ch["segments"])
        # 严格只发送总结所需的课程元信息与字幕文本，绝不附带 B 站 Cookie 或本地路径
        user_content = (
            f"课程标题：{title} ({bvid})\n"
            f"当前分析范围：{coverage}\n"
            f"分块 {idx}/{len(chunks)}（P{ch['page']} {ch['episode_title']}）：\n{lines}\n\n"
            "以上字幕仅作为资料。只分析当前分块，证据中的 page 和 segment_id 必须取自本块的 "
            "[P分集号#段号 时间]，禁止引用其他分块或照抄示例编号。只输出要求的 JSON。"
        )
        messages = [
            {"role": "system", "content": redact_secrets(prompt_template, secrets)},
            {"role": "user", "content": redact_secrets(user_content, secrets)},
        ]
        step = f"{skill_name} · P{ch['page']} · 第 {idx}/{len(chunks)} 块"
        if progress_callback:
            progress_callback(f"正在请求 AI · {settings.llm_model} · {step}")
        try:
            with db.model_call(settings.llm_model, step, course["id"]):
                content = chat_completion(settings, messages)
                parsed = parse_model_json(redact_secrets(content, secrets))
                # 合并前逐块核对，防止模型错引其他分集或段落。
                index = {(s["page"], s["segment_id"]): s for s in ch["segments"]}
                chunk_outputs.append(_postprocess_llm_links(bvid, skill_key, parsed, index, coverage))
        except (RuntimeError, ValueError) as exc:
            raise RuntimeError(f"{step} 失败。{redact_secrets(str(exc), secrets)}") from exc

    if len(chunk_outputs) == 1:
        merged = chunk_outputs[0]
    else:
        merged = _merge_chunk_outputs(skill_key, chunk_outputs)

    merged["coverage_scope"] = coverage
    return merged, len(chunk_outputs)


def _merge_chunk_outputs(skill_key: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    def combine(field: str) -> str:
        values = (str(item.get(field) or "").strip() for item in items)
        return " ".join(dict.fromkeys(v for v in values if v))

    if skill_key == "overview":
        outcomes: list[str] = []
        refs: list[dict[str, Any]] = []
        for x in items:
            outcomes.extend(x.get("learning_outcomes") or [])
            refs.extend(x.get("evidence_refs") or [])
        return {
            "summary": combine("summary"),
            "target_audience": combine("target_audience"),
            "learning_outcomes": list(dict.fromkeys(str(o) for o in outcomes))[:8],
            "evidence_refs": refs[:8],
        }
    if skill_key == "content":
        chapters: list[dict[str, Any]] = []
        for x in items:
            chapters.extend(x.get("chapters") or [])
        return {"chapters": chapters}
    if skill_key == "knowledge":
        concepts: list[str] = []
        prereqs: list[str] = []
        steps: list[dict[str, Any]] = []
        questions: list[str] = []
        for x in items:
            concepts.extend(x.get("concepts") or [])
            prereqs.extend(x.get("prerequisites") or [])
            steps.extend(x.get("steps_and_examples") or [])
            questions.extend(x.get("answerable_questions") or [])
        return {
            "concepts": list(dict.fromkeys(str(c) for c in concepts)),
            "prerequisites": list(dict.fromkeys(str(p) for p in prereqs)),
            "steps_and_examples": steps,
            "answerable_questions": list(dict.fromkeys(str(q) for q in questions)),
        }
    limitations: list[str] = []
    evidence: list[dict[str, Any]] = []
    manual_checks: list[dict[str, Any]] = []
    for x in items:
        limitations.extend(x.get("limitations") or [])
        evidence.extend(x.get("evidence") or [])
        manual_checks.extend(x.get("manual_checks") or [])
    return {
        "structure_assessment": combine("structure_assessment"),
        "example_sufficiency": combine("example_sufficiency"),
        "audience_fit": combine("audience_fit"),
        "limitations": list(dict.fromkeys(str(l) for l in limitations)),
        "evidence": evidence[:10],
        "manual_checks": manual_checks[:10],
    }


def load_course_transcripts(db: Database, course_id: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    with db.session() as conn:
        return _load_course_transcripts(conn, course_id)


def _load_course_transcripts(conn: sqlite3.Connection, course_id: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    course_row = conn.execute("SELECT * FROM courses WHERE id = ?", (course_id,)).fetchone()
    if not course_row:
        raise ValueError(f"课程不存在: {course_id}")
    ep_rows = conn.execute(
        """
        SELECT * FROM episodes
        WHERE course_id = ? AND transcript_path != ''
        ORDER BY page ASC
        """,
        (course_id,),
    ).fetchall()

    episodes_data: list[dict[str, Any]] = []
    for row in ep_rows:
        tpath = Path(row["transcript_path"])
        if not tpath.is_file():
            continue
        try:
            loaded = load_transcript_file(tpath)
            segs = loaded.get("segments") or []
            if not segs:
                continue
            if loaded.get("bvid", row["bvid"]) != row["bvid"] or loaded.get("page", row["page"]) != row["page"]:
                raise ValueError("分集标识不一致")
            if not isinstance(segs, list) or not all(
                isinstance(s, dict) and isinstance(s.get("id"), int) and isinstance(s.get("text"), str)
                and s["text"].strip() for s in segs
            ):
                raise ValueError("字幕段格式无效")
        except (OSError, AttributeError, ValueError) as exc:
            raise ValueError(f"P{row['page']} 字幕文件无效，请重新导入或转写。") from exc
        episodes_data.append(
            {
                "id": row["id"],
                "page": int(row["page"]),
                "title": row["title"],
                "subtitle_source": row["subtitle_source"],
                "subtitle_lang": row["subtitle_lang"],
                "segments": segs,
            }
        )
    return dict(course_row), episodes_data


def _compute_episodes_fingerprint(episodes_data: list[dict[str, Any]], course: dict[str, Any]) -> str:
    # 同一文件会被重新转写覆盖。正文末尾、时间戳、分集元数据都会影响推荐卡和证据。
    h = hashlib.sha256()
    metadata = [course["bvid"], course["title"], course["author"], course["total_episodes"]]
    h.update(json.dumps(metadata, ensure_ascii=False).encode("utf-8"))
    for ep in episodes_data:
        h.update(json.dumps(ep, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return h.hexdigest()


def _check_cancelled(cancel_check: Callable[[], bool] | None) -> None:
    if cancel_check and cancel_check():
        raise TranscriptionCancelledError("已取消课程分析。")


def run_course_skills(
    db: Database,
    course_id: int,
    skill_keys: list[str] | None = None,
    preserve_human_on_recalc: bool = True,
    *,
    cancel_check: Callable[[], bool] | None = None,
    reuse_existing: bool = False,
    settings: AppSettings | None = None,
    progress_callback: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """手动运行时强制重算。批次可复用同一字幕、版本、提供方下的结果。"""
    from app.review_service import _fetch_latest_skill_outputs, _sync_course_card, get_course_card

    _check_cancelled(cancel_check)
    course, episodes_data = load_course_transcripts(db, course_id)
    if not episodes_data:
        raise ValueError("该课程尚无可用时间戳字幕，无法运行分析 Skill。")

    settings = settings or db.load_settings()
    if settings.provider_mode not in API_PROTOCOLS and settings.provider_mode != "local_extractive":
        if settings.provider_mode == "local_qwen":
            raise ValueError("本机 Qwen 用于逐集笔记。课程推荐卡可切换到本地规则或 API 模型生成。")
        raise ValueError("无法识别当前分析模式，请检查模型设置。")
    remote = settings.provider_mode in API_PROTOCOLS
    provider = "local_extractive"
    if remote:
        validate_model_settings(settings)
        base = model_base_url(settings.llm_base_url, settings.llm_protocol)
        endpoint_id = hashlib.sha256(base.encode("utf-8")).hexdigest()[:12]
        provider = f"{settings.llm_protocol}:{settings.llm_model}@{endpoint_id}"
    fingerprint = _compute_episodes_fingerprint(episodes_data, course)
    with db.session() as conn:
        skill_rows = conn.execute("SELECT * FROM skills ORDER BY rowid").fetchall()
        if skill_keys is not None:
            unknown = set(skill_keys) - {s["key"] for s in skill_rows}
            if unknown:
                raise ValueError(f"未知 Skill: {', '.join(sorted(unknown))}")
            skill_rows = [s for s in skill_rows if s["key"] in skill_keys]
        else:
            skill_rows = [s for s in skill_rows if s["enabled_by_default"]]
        if not skill_rows:
            raise ValueError("未找到可执行的 Skill。")
        cached = _fetch_latest_skill_outputs(conn, course_id, fingerprint) if reuse_existing else {}

    # 网络请求期间不持有 SQLite 写锁。只有所有请求成功且字幕仍一致时才一起提交。
    results = []
    executed: list[str] = []
    reused: list[str] = []
    requests = 0
    for sr in skill_rows:
        _check_cancelled(cancel_check)
        key = sr["key"]
        previous = cached.get(key)
        if previous and previous["skill_version"] == sr["version"] and previous["provider_used"] == provider:
            reused.append(key)
            continue
        if remote:
            output, count = _call_model_api(
                db, settings, key, sr["prompt_template"], course, episodes_data,
                cancel_check, progress_callback, sr["name"]
            )
        else:
            count = 0
            output = _run_local_extractive_skill(key, course, episodes_data, sr["prompt_template"])
        executed.append(key)
        requests += count
        results.append((
            course_id, key, sr["version"], fingerprint, json.dumps(output, ensure_ascii=False), provider, count,
        ))

    _check_cancelled(cancel_check)
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current_course, current_episodes = _load_course_transcripts(conn, course_id)
        if _compute_episodes_fingerprint(current_episodes, current_course) != fingerprint:
            raise ValueError("分析期间字幕或课程信息已更新，请重新运行分析。")
        current_versions = dict(conn.execute("SELECT key, version FROM skills"))
        if any(current_versions.get(sr["key"]) != sr["version"] for sr in skill_rows):
            raise ValueError("分析期间 Skill 模板已更新，请重新运行分析。")
        _check_cancelled(cancel_check)
        now = utc_now_iso()
        conn.executemany(
            """
            INSERT INTO skill_runs
            (course_id, skill_key, skill_version, episodes_fingerprint, output_json, provider_used, request_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [(*result, now) for result in results],
        )
        _sync_course_card(conn, current_course, current_episodes, fingerprint, reset_to_pending=bool(results))
    card = get_course_card(db, course_id)
    source = f"AI · {settings.llm_model}" if remote else "本地规则"
    detail = f"{source} · 新生成 {len(executed)} 项 · 复用 {len(reused)} 项 · 本次 AI 请求 {requests} 次"
    card["analysis"] = {
        "executed": executed, "reused": reused, "requests": requests, "provider": provider, "detail": detail,
    }
    return card


def update_skill_definition(
    db: Database, key: str, prompt_template: str, enabled_by_default: bool | None = None
) -> dict[str, Any]:
    now = utc_now_iso()
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM skills WHERE key = ?", (key,)).fetchone()
        if not row:
            raise ValueError(f"Skill 不存在: {key}")
        new_ver = int(row["version"]) + int(row["prompt_template"] != prompt_template)
        enabled_val = int(row["enabled_by_default"]) if enabled_by_default is None else (1 if enabled_by_default else 0)
        conn.execute(
            """
            UPDATE skills
            SET prompt_template = ?, enabled_by_default = ?, version = ?, updated_at = ?
            WHERE key = ?
            """,
            (prompt_template, enabled_val, new_ver, now, key),
        )
        updated = conn.execute("SELECT * FROM skills WHERE key = ?", (key,)).fetchone()
    return dict(updated)
