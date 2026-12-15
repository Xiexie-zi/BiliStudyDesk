from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from typing import Any

from app.db import Database, utc_now_iso
from app.skills import _compute_episodes_fingerprint, _load_course_transcripts, format_coverage_scope


VALID_REVIEW_STATUSES = {"pending", "approved", "hold", "rejected"}
TEXT_FIELDS = {"summary", "target_audience", "recommendation_reason"}
LIST_FIELDS = {"prerequisites", "answerable_questions", "concepts", "limitations"}


def _fetch_latest_skill_outputs(
    conn: sqlite3.Connection, course_id: int, fingerprint: str | None
) -> dict[str, dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT sr.*
        FROM skill_runs sr
        INNER JOIN (
            SELECT skill_key, MAX(id) AS max_id
            FROM skill_runs
            WHERE course_id = ?
            GROUP BY skill_key
        ) latest ON sr.id = latest.max_id
        WHERE ? IS NULL OR sr.episodes_fingerprint = ?
        """,
        (course_id, fingerprint, fingerprint),
    ).fetchall()
    return {
        row["skill_key"]: {
            "run_id": row["id"],
            "skill_version": int(row["skill_version"]),
            "provider_used": row["provider_used"],
            "request_count": row["request_count"],
            "created_at": row["created_at"],
            "output": json.loads(row["output_json"]),
        }
        for row in rows
    }


def sync_course_card_from_skills(
    db: Database, course_id: int, reset_to_pending: bool = True
) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        course, episodes = _load_course_transcripts(conn, course_id)
        _sync_course_card(conn, course, episodes, _compute_episodes_fingerprint(episodes, course), reset_to_pending)
    return get_course_card(db, course_id)


def _sync_course_card(
    conn: sqlite3.Connection,
    course: dict[str, Any],
    episodes: list[dict[str, Any]],
    fingerprint: str,
    reset_to_pending: bool,
) -> None:
    """只合并基于同一份字幕的分析。人工修改和已审历史始终单独存放。"""
    course_id = course["id"]
    latest_skills = _fetch_latest_skill_outputs(conn, course_id, fingerprint)
    if not episodes or not latest_skills:
        raise ValueError("当前字幕尚未分析，请先运行分析 Skill。")
    analyzed_pages = [ep["page"] for ep in episodes]
    coverage = format_coverage_scope(analyzed_pages, int(course["total_episodes"] or 0))

    overview_out = latest_skills.get("overview", {}).get("output", {})
    content_out = latest_skills.get("content", {}).get("output", {})
    knowledge_out = latest_skills.get("knowledge", {}).get("output", {})
    quality_out = latest_skills.get("quality", {}).get("output", {})
    generated = {
        "title": course["title"] or course["bvid"],
        "author": course["author"],
        "bvid": course["bvid"],
        "source_url": f"https://www.bilibili.com/video/{course['bvid']}" if course["bvid"] else course["source_url"],
        "coverage_scope": coverage,
        "analyzed_episodes": [
            {key: ep[key] for key in ("page", "title", "subtitle_source", "subtitle_lang")} for ep in episodes
        ],
        "episodes_fingerprint": fingerprint,
        "summary": overview_out.get("summary", ""),
        "target_audience": overview_out.get("target_audience") or quality_out.get("audience_fit", ""),
        "learning_outcomes": overview_out.get("learning_outcomes", []),
        "evidence_refs": overview_out.get("evidence_refs", []),
        "prerequisites": knowledge_out.get("prerequisites", []),
        "concepts": knowledge_out.get("concepts", []),
        "answerable_questions": knowledge_out.get("answerable_questions", []),
        "recommended_chapters": content_out.get("chapters", []),
        "steps_and_examples": knowledge_out.get("steps_and_examples", []),
        "quality_assessment": {
            "structure_assessment": quality_out.get("structure_assessment", ""),
            "example_sufficiency": quality_out.get("example_sufficiency", ""),
            "audience_fit": quality_out.get("audience_fit", ""),
            "evidence": quality_out.get("evidence", []),
            "manual_checks": quality_out.get("manual_checks", []),
        },
        "limitations": quality_out.get("limitations", []),
        "skill_versions": {k: v["skill_version"] for k, v in latest_skills.items()},
        "skill_run_ids": {k: v["run_id"] for k, v in latest_skills.items()},
    }
    existing = conn.execute(
        "SELECT generated_json FROM course_cards WHERE course_id = ?", (course_id,)
    ).fetchone()
    if existing and not reset_to_pending and json.loads(existing["generated_json"]) == generated:
        return

    conn.execute(
        """
        INSERT INTO course_cards
            (course_id, coverage_scope, analyzed_pages_json, generated_json, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(course_id) DO UPDATE SET
            coverage_scope = excluded.coverage_scope,
            analyzed_pages_json = excluded.analyzed_pages_json,
            generated_json = excluded.generated_json,
            review_status = 'pending',
            updated_at = excluded.updated_at
        """,
        (course_id, coverage, json.dumps(analyzed_pages), json.dumps(generated, ensure_ascii=False), utc_now_iso()),
    )


def _revision(card: sqlite3.Row) -> str:
    # updated_at 的精度为秒，无法区分同一秒内的重算或多标签页修改。
    serialized = json.dumps(dict(card), sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


def get_course_card(db: Database, course_id: int, *, check_source: bool = False) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute("BEGIN")
        course = conn.execute("SELECT * FROM courses WHERE id = ?", (course_id,)).fetchone()
        if not course:
            raise ValueError(f"课程不存在: {course_id}")
        card = conn.execute(
            "SELECT * FROM course_cards WHERE course_id = ?", (course_id,)
        ).fetchone()
        versions = conn.execute(
            """
            SELECT id, version_no, coverage_scope, analyzed_pages_json, approved_at
            FROM review_versions
            WHERE course_id = ?
            ORDER BY version_no DESC
            """,
            (course_id,),
        ).fetchall()
        generated = json.loads(card["generated_json"] or "{}") if card else {}
        skills = _fetch_latest_skill_outputs(conn, course_id, generated.get("episodes_fingerprint")) if card else {}
        needs_reanalysis = False
        if card and check_source:
            try:
                metadata, episodes = _load_course_transcripts(conn, course_id)
                needs_reanalysis = not episodes or generated.get("episodes_fingerprint") != _compute_episodes_fingerprint(
                    episodes, metadata
                )
            except ValueError:
                needs_reanalysis = True

    if not card:
        return {
            "course_id": course_id,
            "bvid": course["bvid"],
            "title": course["title"],
            "author": course["author"],
            "coverage_scope": "尚未分析",
            "analyzed_pages": [],
            "revision": None,
            "merged_preview": {},
            "generated": {},
            "human": {},
            "internal_notes": "",
            "review_status": "pending",
            "approved_version_id": None,
            "versions": [],
            "skills": {},
        }

    human = json.loads(card["human_json"] or "{}")
    merged = _merge_generated_and_human(generated, human)

    return {
        "course_id": course_id,
        "bvid": course["bvid"],
        "title": course["title"],
        "author": course["author"],
        "coverage_scope": card["coverage_scope"],
        "analyzed_pages": json.loads(card["analyzed_pages_json"] or "[]"),
        "generated": generated,
        "revision": _revision(card),
        "needs_reanalysis": needs_reanalysis if check_source else None,
        "human": human,
        "merged_preview": merged,
        "internal_notes": card["internal_notes"],
        "review_status": card["review_status"],
        "approved_version_id": card["approved_version_id"],
        "updated_at": card["updated_at"],
        "versions": [
            {
                "id": v["id"],
                "version_no": v["version_no"],
                "coverage_scope": v["coverage_scope"],
                "analyzed_pages": json.loads(v["analyzed_pages_json"] or "[]"),
                "approved_at": v["approved_at"],
            }
            for v in versions
        ],
        "skills": skills,
    }


def _merge_generated_and_human(generated: dict[str, Any], human: dict[str, Any]) -> dict[str, Any]:
    merged = dict(generated)
    for field in TEXT_FIELDS | LIST_FIELDS | {"recommended_chapters"}:
        if field in human and human[field] is not None:
            merged[field] = human[field]
    return merged


def _apply_human_edits(existing: dict[str, Any], edits: dict[str, Any]) -> None:
    for key, value in edits.items():
        if key not in TEXT_FIELDS | LIST_FIELDS | {"recommended_chapters"}:
            raise ValueError(f"不支持修改字段: {key}")
        if value is None:
            # null 恢复使用自动生成结果，空字符串或空列表表示人工明确清空。
            existing.pop(key, None)
            continue
        if key in TEXT_FIELDS and not isinstance(value, str):
            raise ValueError(f"{key} 应为文本。")
        if key in LIST_FIELDS and (not isinstance(value, list) or any(not isinstance(v, str) for v in value)):
            raise ValueError(f"{key} 应为文本列表。")
        if key == "recommended_chapters" and (
            not isinstance(value, list) or any(not isinstance(v, (str, dict)) for v in value)
        ):
            raise ValueError("推荐章节应为列表。")
        existing[key] = value


def update_human_review(
    db: Database,
    course_id: int,
    human_fields: dict[str, Any],
    internal_notes: str | None = None,
    review_status: str = "pending",
    expected_revision: str | None = None,
) -> dict[str, Any]:
    if review_status not in VALID_REVIEW_STATUSES:
        raise ValueError(f"无效审核状态: {review_status}")

    now = utc_now_iso()
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        card = conn.execute(
            "SELECT * FROM course_cards WHERE course_id = ?", (course_id,)
        ).fetchone()
        if not card:
            raise ValueError("课程尚未生成推荐卡草稿，请先执行分析。")
        if expected_revision is not None and expected_revision != _revision(card):
            raise ValueError("推荐卡已更新，请重新加载并核对后再提交。")

        existing_human = json.loads(card["human_json"] or "{}")
        _apply_human_edits(existing_human, human_fields)
        notes_val = card["internal_notes"] if internal_notes is None else internal_notes
        generated = json.loads(card["generated_json"] or "{}")
        approved_version_id = card["approved_version_id"]

        if review_status == "approved":
            course, episodes = _load_course_transcripts(conn, course_id)
            if not episodes or generated.get("episodes_fingerprint") != _compute_episodes_fingerprint(episodes, course):
                raise ValueError("字幕或课程信息已变更，或旧版草稿缺少校验信息，请重新分析后再认可。")
            max_row = conn.execute(
                "SELECT COALESCE(MAX(version_no), 0) AS max_ver FROM review_versions WHERE course_id = ?",
                (course_id,),
            ).fetchone()
            next_ver = int(max_row["max_ver"]) + 1
            merged_snapshot = _merge_generated_and_human(generated, existing_human)
            merged_snapshot["approved_at"] = now
            merged_snapshot["approved_date"] = datetime.fromisoformat(now).astimezone().date().isoformat()
            merged_snapshot["version_no"] = next_ver
            cur = conn.execute(
                """
                INSERT INTO review_versions
                (course_id, version_no, coverage_scope, analyzed_pages_json, snapshot_json, approved_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    course_id,
                    next_ver,
                    card["coverage_scope"],
                    card["analyzed_pages_json"],
                    json.dumps(merged_snapshot, ensure_ascii=False),
                    now,
                ),
            )
            approved_version_id = int(cur.lastrowid)

        conn.execute(
            """
            UPDATE course_cards
            SET human_json = ?, internal_notes = ?, review_status = ?, approved_version_id = ?, updated_at = ?
            WHERE course_id = ?
            """,
            (
                json.dumps(existing_human, ensure_ascii=False),
                notes_val,
                review_status,
                approved_version_id,
                now,
                course_id,
            ),
        )

    return get_course_card(db, course_id, check_source=review_status != "approved")
