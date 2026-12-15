from __future__ import annotations

import inspect
import io
import json
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from app.bilibili_adapter import (
    BilibiliAdapterError,
    BilibiliAdapterProtocol,
    YtDlpBilibiliAdapter,
)
from app.config import AppPaths, AppSettings, redact_secrets
from app.db import Database, utc_now_iso
from app.episode_notes import NOTES, NOTES_ONLY, summarize
from app.parsers import ParsedLink, _extract_page_from_url, parse_bilibili_input
from app.skills import run_course_skills
from app.transcriber import (
    SubprocessWhisperTranscriber,
    TranscriberProtocol,
    title_terms,
    load_transcript_file,
    save_transcript_file,
)


MAX_BATCH_EPISODES = 30
RISK_PAUSE_CODES = {"rate_limited", "captcha_blocked"}


class BatchValidationError(ValueError):
    """批次参数或容量校验错误。"""


@dataclass
class BatchSelectionItem:
    course_id: int
    pages: list[int]


def _cookie_source(settings: AppSettings) -> str | io.StringIO | None:
    if settings.bilibili_cookie_path:
        if not Path(settings.bilibili_cookie_path).is_file():
            raise BilibiliAdapterError("login_required", "找不到已配置的 Cookie 文件，请检查路径或切换为匿名使用。")
        return settings.bilibili_cookie_path
    if settings.bilibili_cookie_text.strip():
        return io.StringIO(settings.bilibili_cookie_text)
    return None


def add_to_inbox(db: Database, raw_text: str | ParsedLink) -> dict[str, Any]:
    """解析并存入待处理收件箱；重复链接返回已有记录。"""
    parsed = raw_text if isinstance(raw_text, ParsedLink) else parse_bilibili_input(raw_text)
    now = utc_now_iso()

    with db.session() as conn:
        # 多个请求同时粘贴同一条分享链接时，查询和写入必须处于同一事务。
        conn.execute("BEGIN IMMEDIATE")
        existing = None
        if parsed.bvid:
            existing = conn.execute(
                "SELECT * FROM courses WHERE bvid = ?", (parsed.bvid,)
            ).fetchone()
        if not existing:
            existing = conn.execute(
                "SELECT * FROM courses WHERE source_url = ?", (parsed.source_url,)
            ).fetchone()
        if existing:
            return {
                "duplicate": True,
                "course": _course_row_to_dict(conn, existing),
                "preselected_p": parsed.preselected_p,
            }

        cur = conn.execute(
            """
            INSERT INTO courses
            (bvid, source_url, raw_input, title, author, total_episodes, catalog_json, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, '', 0, '[]', 'inbox', ?, ?)
            """,
            (
                parsed.bvid,
                parsed.source_url,
                parsed.raw_input,
                parsed.title_hint or parsed.bvid or parsed.source_url,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM courses WHERE id = ?", (cur.lastrowid,)).fetchone()
        return {
            "duplicate": False,
            "course": _course_row_to_dict(conn, row),
            "preselected_p": parsed.preselected_p,
        }


def _course_row_to_dict(conn: Any, row: Any) -> dict[str, Any]:
    eps = conn.execute(
        "SELECT * FROM episodes WHERE course_id = ? ORDER BY page ASC",
        (row["id"],),
    ).fetchall()
    card = conn.execute(
        "SELECT review_status, coverage_scope, approved_version_id FROM course_cards WHERE course_id = ?",
        (row["id"],),
    ).fetchone()
    analyzed_count = sum(1 for e in eps if e["transcript_path"] and Path(e["transcript_path"]).is_file())
    return {
        "id": row["id"],
        "bvid": row["bvid"],
        "source_url": row["source_url"],
        "raw_input": row["raw_input"],
        "title": row["title"],
        "author": row["author"],
        "total_episodes": row["total_episodes"],
        "analyzed_count": analyzed_count,
        "catalog": json.loads(row["catalog_json"] or "[]"),
        "status": row["status"],
        "review_status": card["review_status"] if card else "pending",
        "coverage_scope": card["coverage_scope"] if card else "",
        "approved_version_id": card["approved_version_id"] if card else None,
        "episodes": [dict(e) for e in eps],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def resolve_course_catalog(
    db: Database,
    paths: AppPaths,
    course_id: int,
    adapter: BilibiliAdapterProtocol | None = None,
) -> dict[str, Any]:
    adapter = adapter or YtDlpBilibiliAdapter()
    if isinstance(adapter, YtDlpBilibiliAdapter):
        adapter.require_access()
    cookie_path = _cookie_source(db.load_settings())

    with db.session() as conn:
        course = conn.execute("SELECT * FROM courses WHERE id = ?", (course_id,)).fetchone()
        if not course:
            raise ValueError(f"课程不存在: {course_id}")
        target = course["bvid"] or course["source_url"]

    cat = adapter.resolve_catalog(target, cookie_path=cookie_path)
    now = utc_now_iso()
    catalog_list = [
        {"page": ep.page, "title": ep.title, "duration_sec": ep.duration_sec}
        for ep in cat.episodes
    ]

    orig_p = (
        _extract_page_from_url(course["source_url"])
        or cat.preselected_p
        or _extract_page_from_url(course["raw_input"])
    )
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        # 若短链解析出了与已有记录相同的 BV，先检查是否撞车
        dup = conn.execute(
            "SELECT id, source_url FROM courses WHERE bvid = ? AND id != ?",
            (cat.bvid, course_id),
        ).fetchone()
        if dup:
            # 仅合并空占位。带本地资料的记录不能级联删除。
            if conn.execute("SELECT 1 FROM episodes WHERE course_id = ?", (course_id,)).fetchone():
                raise ValueError("该短链对应的课程已存在，当前记录已有分集，请先核对本地资料。")
            conn.execute("DELETE FROM courses WHERE id = ?", (course_id,))
            course_id = int(dup["id"])
            orig_p = orig_p or _extract_page_from_url(dup["source_url"])

        resolved_source_url = f"{cat.source_url}?p={orig_p}" if orig_p else cat.source_url

        conn.execute(
            """
            UPDATE courses
            SET bvid = ?, source_url = ?, title = ?, author = ?,
                total_episodes = ?, catalog_json = ?, status = 'resolved', updated_at = ?
            WHERE id = ?
            """,
            (
                cat.bvid,
                resolved_source_url,
                cat.title,
                cat.author,
                len(cat.episodes),
                json.dumps(catalog_list, ensure_ascii=False),
                now,
                course_id,
            ),
        )
        for ep in cat.episodes:
            conn.execute(
                """
                INSERT INTO episodes
                (course_id, bvid, page, title, duration_sec, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(course_id, page) DO UPDATE SET
                    bvid = excluded.bvid,
                    title = excluded.title,
                    duration_sec = excluded.duration_sec,
                    updated_at = excluded.updated_at
                """,
                (course_id, cat.bvid, ep.page, ep.title, ep.duration_sec, now),
            )
        conn.execute(
            "UPDATE batch_items SET bvid = ?, updated_at = ? WHERE course_id = ? AND bvid != ?",
            (cat.bvid, now, course_id, cat.bvid),
        )
        updated = conn.execute("SELECT * FROM courses WHERE id = ?", (course_id,)).fetchone()
        return _course_row_to_dict(conn, updated)


def create_batch(
    db: Database,
    selections: list[BatchSelectionItem],
    selected_skills: list[str] | None = None,
    name: str = "",
    auto_transcribe_if_no_sub: bool = False,
) -> dict[str, Any]:
    """创建去重后的分析批次；强制校验最多 30 个分集。"""
    dedup_pairs: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for sel in selections:
        for p in sel.pages:
            if p < 1:
                raise BatchValidationError("分集编号必须从 1 开始。")
            if p > 999_999_999:
                raise BatchValidationError("分集编号过大，请检查所选分集。")
            key = (int(sel.course_id), int(p))
            if key not in seen:
                seen.add(key)
                dedup_pairs.append(key)

    if not dedup_pairs:
        raise BatchValidationError("请至少选择一个分集。")
    if len(dedup_pairs) > MAX_BATCH_EPISODES:
        raise BatchValidationError(
            f"单批最多允许 {MAX_BATCH_EPISODES} 个去重分集（当前选择了 {len(dedup_pairs)} 集）。"
        )

    skills = list(dict.fromkeys(selected_skills)) if selected_skills is not None else ["overview", "quality"]
    now = utc_now_iso()
    batch_name = name.strip() or datetime.now().strftime("批次 %Y-%m-%d %H:%M")

    with db.session() as conn:
        unknown = set(skills) - {r["key"] for r in conn.execute("SELECT key FROM skills")}
        if unknown and skills not in ([NOTES], [NOTES_ONLY]):
            raise BatchValidationError(f"未知的分析 Skill: {', '.join(sorted(unknown))}")
        cur = conn.execute(
            """
            INSERT INTO batches (name, status, remote_paused, pause_reason, selected_skills_json, auto_transcribe_if_no_sub, created_at, updated_at)
            VALUES (?, 'ready', 0, '', ?, ?, ?, ?)
            """,
            (batch_name, json.dumps(skills, ensure_ascii=False), 1 if auto_transcribe_if_no_sub else 0, now, now),
        )
        batch_id = int(cur.lastrowid)

        for course_id, page in dedup_pairs:
            course = conn.execute("SELECT * FROM courses WHERE id = ?", (course_id,)).fetchone()
            if not course:
                raise BatchValidationError(f"课程不存在: {course_id}")
            if course["total_episodes"] and page > course["total_episodes"]:
                raise BatchValidationError(f"课程 {course_id} 没有第 {page} 集。")
            ep = conn.execute(
                "SELECT * FROM episodes WHERE course_id = ? AND page = ?",
                (course_id, page),
            ).fetchone()
            if not ep:
                if not course["bvid"]:
                    raise BatchValidationError("请先解析短链，获取有效的 BV 号后再选集。")
                bvid = course["bvid"]
                ep_cur = conn.execute(
                    """
                    INSERT INTO episodes (course_id, bvid, page, title, duration_sec, updated_at)
                    VALUES (?, ?, ?, ?, 0, ?)
                    """,
                    (course_id, bvid, page, f"P{page}", now),
                )
                ep = conn.execute("SELECT * FROM episodes WHERE id = ?", (ep_cur.lastrowid,)).fetchone()

            if ep["bvid"].startswith("COURSE_"):
                raise BatchValidationError("请先解析短链，获取有效的 BV 号后再选集。")
            conn.execute(
                """
                INSERT INTO batch_items
                (batch_id, course_id, episode_id, bvid, page, status, updated_at)
                VALUES (?, ?, ?, ?, ?, 'ready', ?)
                """,
                (batch_id, course_id, ep["id"], ep["bvid"], page, now),
            )

    return get_batch_detail(db, batch_id)


def _read_batches(db: Database, batch_id: int | None = None) -> list[dict[str, Any]]:
    with db.session() as conn:
        # 批次和条目取同一份快照，列表轮询不随批次数量重复开连接。
        conn.execute("BEGIN")
        condition = "" if batch_id is None else " WHERE id = ?"
        args = () if batch_id is None else (batch_id,)
        batches = conn.execute("SELECT * FROM batches" + condition + " ORDER BY id DESC", args).fetchall()
        items = conn.execute(
            """
            SELECT bi.*, e.title AS episode_title, e.duration_sec, e.subtitle_status,
                   e.subtitle_source, e.subtitle_lang, e.audio_path, e.transcript_path,
                   e.fetch_status, e.transcribe_status, c.title AS course_title
            FROM batch_items bi
            JOIN episodes e ON bi.episode_id = e.id
            JOIN courses c ON bi.course_id = c.id
            """ + ("" if batch_id is None else " WHERE bi.batch_id = ?") + " ORDER BY bi.id",
            args,
        ).fetchall()
    by_batch: dict[int, list[dict[str, Any]]] = {}
    for item in items:
        by_batch.setdefault(item["batch_id"], []).append(dict(item))
    result = []
    for row in batches:
        batch = dict(row)
        batch["remote_paused"] = bool(batch["remote_paused"])
        batch["auto_transcribe_if_no_sub"] = bool(batch["auto_transcribe_if_no_sub"])
        batch["selected_skills"] = json.loads(batch.pop("selected_skills_json") or "[]")
        batch["items"] = by_batch.get(batch["id"], [])
        result.append(batch)
    return result


def get_batches_detail(db: Database) -> list[dict[str, Any]]:
    return _read_batches(db)


def get_batch_detail(db: Database, batch_id: int) -> dict[str, Any]:
    batches = _read_batches(db, batch_id)
    if not batches:
        raise ValueError(f"批次不存在: {batch_id}")
    return batches[0]


def _has_valid_transcript(ep_row: Any) -> bool:
    path = ep_row["transcript_path"]
    if not path:
        return False
    try:
        data = load_transcript_file(path)
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    if data.get("bvid", ep_row["bvid"]) != ep_row["bvid"] or data.get("page", ep_row["page"]) != ep_row["page"]:
        return False
    segments = data.get("segments")
    return bool(
        isinstance(segments, list)
        and segments
        and all(
            isinstance(seg, dict) and isinstance(seg.get("id"), int)
            and isinstance(seg.get("text"), str) and seg["text"].strip()
            for seg in segments
        )
    )


def _has_valid_audio(ep_row: Any) -> bool:
    path = ep_row["audio_path"]
    return bool(path and Path(path).is_file() and Path(path).stat().st_size)


def _call_with_supported_options(fn: Callable, *args: Any, **options: Any) -> Any:
    """兼容精简适配器。不能捕获执行时的 TypeError 再重跑下载或转写。"""
    params = inspect.signature(fn).parameters
    if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        options = {k: v for k, v in options.items() if k in params}
    return fn(*args, **options)


def _update_item_stage(
    db: Database, item_id: int, stage: str, progress_pct: int, stage_detail: str
) -> None:
    with db.session() as conn:
        conn.execute(
            """
            UPDATE batch_items SET stage = ?, progress_pct = ?, stage_detail = ?, updated_at = ?
            WHERE id = ? AND status = 'transcribing'
            """,
            (stage, max(0, min(100, int(progress_pct))), stage_detail, utc_now_iso(), item_id),
        )


def prepare_batch_job(
    db: Database,
    batch_id: int,
    target_item_ids: set[int] | None = None,
    force_transcribe_item_ids: set[int] | None = None,
    resume: bool = False,
    recovering: bool = False,
) -> tuple[set[int], set[int]]:
    """将执行范围和强制转写意图持久化，重启仅恢复尚未完成的工作。"""
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        batch = conn.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch:
            raise ValueError(f"批次不存在: {batch_id}")
        items = conn.execute("SELECT * FROM batch_items WHERE batch_id = ?", (batch_id,)).fetchall()
        ids = {r["id"] for r in items}
        force_ids = set(force_transcribe_item_ids or ())
        if recovering:
            targets = {r["id"] for r in items if r["status"] == "queued"}
            force_ids = {r["id"] for r in items if r["id"] in targets and r["force_transcribe"]}
        elif target_item_ids is not None:
            targets = set(target_item_ids)
            if not targets <= ids:
                raise ValueError("批次条目不存在。")
        else:
            if batch["remote_paused"] and not resume:
                raise BatchValidationError("站点采集已暂停，请使用恢复操作。")
            targets = {r["id"] for r in items if r["status"] != "done"} | force_ids
            if resume:
                force_ids.update(r["id"] for r in items if r["id"] in targets and r["force_transcribe"])
            # 对已完成批次显式再次执行时，仍检查字幕文件是否可用。
            if not targets and not resume:
                targets = ids
        if not force_ids <= targets or not targets <= ids:
            raise BatchValidationError("强制转写的分集不在本次执行范围内。")
        if not targets:
            raise BatchValidationError("没有可运行的分集。")
        now = utc_now_iso()
        conn.executemany(
            """
            UPDATE batch_items SET status = 'queued', stage = 'queued', progress_pct = 0,
                stage_detail = ?, error_code = '', error_msg = '', force_transcribe = ?,
                reused_transcript = 0, updated_at = ? WHERE id = ?
            """,
            [("等待恢复" if recovering or resume else "等待执行", int(i in force_ids), now, i)
             for i in targets],
        )
        conn.execute(
            """
            UPDATE batches SET status = 'queued',
                remote_paused = CASE WHEN ? THEN 0 ELSE remote_paused END,
                pause_reason = CASE WHEN ? OR NOT remote_paused THEN '' ELSE pause_reason END,
                updated_at = ? WHERE id = ?
            """,
            (resume, resume, now, batch_id),
        )
    return targets, force_ids


def refresh_batch_status(
    db: Database, batch_id: int, cancel_check: Callable[[], bool] | None = None
) -> None:
    """从当前条目汇总，单集重试、手工导入或移除分集不能抹掉其他分集的暂停或失败。"""
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if cancel_check and cancel_check():
            return
        items = conn.execute(
            "SELECT status, error_code, error_msg FROM batch_items WHERE batch_id = ? ORDER BY id",
            (batch_id,),
        ).fetchall()
        statuses = {r["status"] for r in items}
        paused = "paused_rate_limit" in statuses
        reason = ""
        if paused:
            reason = next(r["error_msg"] for r in items if r["status"] == "paused_rate_limit")
        if statuses & {"fetching", "downloading_audio", "transcribing", "analyzing"}:
            status = "running"
        elif "queued" in statuses:
            status = "queued"
        elif paused:
            status = "paused_rate_limit"
        elif statuses & {"ready", "awaiting_analysis"}:
            status = "ready"
        elif statuses == {"done"}:
            status = "completed"
        elif not statuses or statuses == {"cancelled"}:
            status = "cancelled"
            reason = "已取消" if statuses else "批次已清空"
        else:
            status = "partial"
            reason = next((r["error_msg"] for r in items if r["error_code"] in {"skill_failed", "worker_failed"}), "")
        conn.execute(
            "UPDATE batches SET status = ?, remote_paused = ?, pause_reason = ?, updated_at = ? WHERE id = ?",
            (status, int(paused), reason, utc_now_iso(), batch_id),
        )


def _finish_covered_items(conn: Any, course_id: int, card: dict, batch_id: int | None = None) -> set[int]:
    """课程分析可覆盖同课多集。仅结束有对应文本、选项都已完成的任务。"""
    pending = conn.execute(
        """
        SELECT bi.id, bi.page, bi.batch_id, b.selected_skills_json
        FROM batch_items bi JOIN batches b ON b.id = bi.batch_id
        WHERE bi.course_id = ? AND (? IS NULL OR b.id = ?) AND b.status NOT IN ('completed', 'cancelled')
            AND (bi.status = 'awaiting_analysis' OR (bi.status = 'failed' AND bi.error_code = 'skill_failed'))
        """,
        (course_id, batch_id, batch_id),
    ).fetchall()
    if not pending:
        return set()

    analysis = card["analysis"]
    versions = dict(conn.execute("SELECT key, version FROM skills"))
    # 允许在审阅页分次单跑，但不要将旧提示词或其他模型的历史结果算成本次完成。
    available = {
        key for key, run in card["skills"].items()
        if run["provider_used"] == analysis["provider"] and run["skill_version"] == versions.get(key)
    }
    pages = set(card["analyzed_pages"])
    covered = [
        row for row in pending
        if row["page"] in pages and set(json.loads(row["selected_skills_json"])) <= available
    ]
    now = utc_now_iso()
    conn.executemany(
        """
        UPDATE batch_items SET status = 'done', stage = 'done', progress_pct = 100, stage_detail = ?,
            error_code = '', error_msg = '', updated_at = ? WHERE id = ?
        """,
        [(analysis["detail"], now, row["id"]) for row in covered],
    )
    return {row["batch_id"] for row in covered}


def finish_pending_analysis(db: Database, course_id: int, card: dict) -> None:
    """手动分析后，同步已覆盖的待分析任务，不发起任何新请求。"""
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        batches = _finish_covered_items(conn, course_id, card)
    for batch_id in batches:
        refresh_batch_status(db, batch_id)


def _reset_episode_progress(conn: Any, batch_id: int, item_id: int | None = None) -> None:
    conn.execute(
        """
        UPDATE episodes
        SET fetch_status = CASE WHEN fetch_status = 'fetching' THEN 'pending' ELSE fetch_status END,
            transcribe_status = CASE WHEN transcribe_status = 'transcribing' THEN 'pending' ELSE transcribe_status END,
            updated_at = ?
        WHERE id IN (SELECT episode_id FROM batch_items WHERE batch_id = ?
            AND (? IS NULL OR id = ?) AND status IN ('fetching', 'downloading_audio', 'transcribing', 'cancelling'))
        """,
        (utc_now_iso(), batch_id, item_id, item_id),
    )


def mark_batch_cancelled(db: Database, batch_id: int, reason: str = "用户取消任务") -> dict[str, Any]:
    now = utc_now_iso()
    with db.session() as conn:
        row = conn.execute("SELECT id FROM batches WHERE id = ?", (batch_id,)).fetchone()
        if not row:
            return {"deleted": True, "id": batch_id, "status": "deleted"}
        _reset_episode_progress(conn, batch_id)
        conn.execute(
            """
            UPDATE batch_items
            SET status = 'cancelled', stage = 'cancelled', stage_detail = ?, error_code = 'cancelled',
                error_msg = ?, updated_at = ?
            WHERE batch_id = ? AND status IN ('ready', 'awaiting_analysis', 'queued', 'fetching', 'downloading_audio', 'transcribing', 'analyzing', 'cancelling')
            """,
            (reason, reason, now, batch_id),
        )
        conn.execute(
            "UPDATE batches SET status = 'cancelled', pause_reason = ?, updated_at = ? WHERE id = ?",
            (reason, now, batch_id),
        )
    return get_batch_detail(db, batch_id)


def mark_worker_failed(db: Database, batch_id: int, exc: Exception) -> None:
    """后台任务异常退出时保留可重试的失败原因，避免队列永久显示运行中。"""
    try:
        settings = db.load_settings()
        message = redact_secrets(str(exc), [settings.llm_api_key, settings.bilibili_cookie_text])
    except Exception:
        message = "读取本地配置失败，请检查设置。"
    message = message or type(exc).__name__
    with db.session() as conn:
        _reset_episode_progress(conn, batch_id)
        conn.execute(
            """
            UPDATE batch_items SET status = 'failed', stage = 'failed', progress_pct = 0,
                error_code = 'worker_failed', error_msg = ?, stage_detail = ?, updated_at = ?
            WHERE batch_id = ? AND status IN ('queued', 'fetching', 'downloading_audio', 'transcribing', 'analyzing')
            """,
            (message, message, utc_now_iso(), batch_id),
        )
    refresh_batch_status(db, batch_id)


def save_episode_transcript(
    conn: Any, paths: AppPaths, ep: Any, segments: list[dict[str, Any]], metadata: dict[str, Any]
) -> Path:
    """在同一次写事务中更新来源信息并撤销旧字幕对应的审核状态。"""
    is_local = metadata["source"] == "faster_whisper"
    is_import = metadata["source"] == "manual_import"
    if not segments:
        raise ValueError("未获得有效的时间戳字幕。")
    path = save_transcript_file(paths.transcripts_dir, ep["bvid"], ep["page"], segments, metadata=metadata)
    now = utc_now_iso()
    conn.execute(
        """
        UPDATE episodes SET subtitle_status = ?, subtitle_source = ?, subtitle_lang = ?,
            ignored_tracks_json = ?, transcript_path = ?, fetch_status = 'done',
            transcribe_status = ?, last_error_code = '', last_error_msg = '', updated_at = ?
        WHERE id = ?
        """,
        (
            "imported" if is_import else ("transcribed" if is_local else "available"), metadata["source"],
            "" if is_import else metadata.get("language") or metadata.get("lang") or ("zh" if is_local else ""),
            ep["ignored_tracks_json"] if is_local else json.dumps(metadata.get("ignored_tracks", []), ensure_ascii=False),
            str(path), "skipped_imported" if is_import else ("done" if is_local else "skipped_has_subtitle"),
            now, ep["id"],
        ),
    )
    conn.execute(
        "UPDATE course_cards SET review_status = 'pending', updated_at = ? WHERE course_id = ?",
        (now, ep["course_id"]),
    )
    return path


def run_batch(
    db: Database,
    paths: AppPaths,
    batch_id: int,
    adapter: BilibiliAdapterProtocol | None = None,
    transcriber: TranscriberProtocol | None = None,
    force_transcribe_item_ids: set[int] | None = None,
    target_item_ids: set[int] | None = None,
    sleep_between_requests: bool = False,
    cancel_check: Callable[[], bool] | None = None,
    progress_updater: Callable[[int, str, int, str], None] | None = None,
    item_cancel_check: Callable[[int], bool] | None = None,
    managed: bool = False,
) -> dict[str, Any]:
    """串行采集并分课程分析。调度器已持久化的作业由调度器区分停服和用户取消。"""
    adapter = adapter or YtDlpBilibiliAdapter()
    transcriber = transcriber or SubprocessWhisperTranscriber()

    def cancelled() -> bool:
        return bool(cancel_check and cancel_check())

    def cancel_result() -> dict[str, Any]:
        if managed:
            # 退役的线程不得再写回同一批次的新一轮执行状态。
            return {"id": batch_id, "status": "cancelled"}
        return mark_batch_cancelled(db, batch_id)

    if not managed:
        target_item_ids, force_transcribe_item_ids = prepare_batch_job(
            db, batch_id, target_item_ids, force_transcribe_item_ids
        )
    force_ids = force_transcribe_item_ids or set()
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if cancelled():
            conn.rollback()
            return cancel_result()
        batch = conn.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch:
            raise ValueError(f"批次不存在: {batch_id}")
        selected_skills = json.loads(batch["selected_skills_json"])
        auto_transcribe = bool(batch["auto_transcribe_if_no_sub"])
        conn.execute(
            "UPDATE batches SET status = 'running', updated_at = ? WHERE id = ?",
            (utc_now_iso(), batch_id),
        )
        items = conn.execute(
            "SELECT * FROM batch_items WHERE batch_id = ? ORDER BY id", (batch_id,)
        ).fetchall()

    per_episode = selected_skills in ([NOTES], [NOTES_ONLY])
    settings = db.load_settings()
    secrets = [settings.llm_api_key, settings.bilibili_cookie_text]
    remote_calls = 0
    cookie_path = None
    pending_analysis: dict[int, list[int]] = {}

    def record_failure(
        item: Any, code: str, message: str, transcribing: bool, ignored_tracks: list[str] | None = None
    ) -> None:
        message = redact_secrets(message or code, secrets)
        status = {
            "rate_limited": "paused_rate_limit", "captcha_blocked": "paused_rate_limit",
            "login_required": "needs_login", "anon_empty": "no_subtitle",
        }.get(code, "failed")
        now = utc_now_iso()
        with db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if cancelled() or (item_cancel_check and item_cancel_check(item["id"])):
                return
            if code in RISK_PAUSE_CODES:
                # 发生风控时立即落盘暂停后续远程请求，避免本地转写过程中重启又继续请求站点。
                conn.execute(
                    "UPDATE batches SET remote_paused = 1, pause_reason = ?, updated_at = ? WHERE id = ?",
                    (message, now, batch_id),
                )
                remaining = conn.execute(
                    """
                    SELECT e.*, bi.id AS item_id, bi.force_transcribe FROM batch_items bi
                    JOIN episodes e ON e.id = bi.episode_id
                    WHERE bi.batch_id = ? AND bi.status = 'queued'
                    """, (batch_id,),
                ).fetchall()
                for row in remaining:
                    if (auto_transcribe or row["force_transcribe"]) and _has_valid_audio(row):
                        continue
                    if not row["force_transcribe"] and _has_valid_transcript(row):
                        continue
                    conn.execute(
                        """
                        UPDATE batch_items SET status = 'paused_rate_limit', stage = 'paused',
                            progress_pct = 0, stage_detail = '站点风控已暂停', error_code = ?,
                            error_msg = ?, updated_at = ? WHERE id = ?
                        """, (code, message, now, row["item_id"]),
                    )
            conn.execute(
                """
                UPDATE episodes
                SET fetch_status = CASE WHEN ? THEN fetch_status ELSE ? END,
                    transcribe_status = CASE WHEN ? THEN 'failed' ELSE transcribe_status END,
                    subtitle_status = CASE WHEN transcript_path = '' AND NOT ? THEN ? ELSE subtitle_status END,
                    ignored_tracks_json = COALESCE(?, ignored_tracks_json),
                    last_error_code = ?, last_error_msg = ?, updated_at = ? WHERE id = ?
                """,
                (transcribing, status, transcribing, transcribing, code,
                 json.dumps(ignored_tracks, ensure_ascii=False) if ignored_tracks is not None else None,
                 code, message, now, item["episode_id"]),
            )
            conn.execute(
                """
                UPDATE batch_items SET status = ?, stage = ?, progress_pct = 0, stage_detail = ?,
                    error_code = ?, error_msg = ?, updated_at = ? WHERE id = ?
                """, (status, status, message, code, message, now, item["id"]),
            )

    def process_item(item: Any, ep: Any) -> None:
        nonlocal remote_calls, cookie_path
        item_id = item["id"]
        force = item_id in force_ids
        bvid, page, course_title = ep["bvid"], ep["page"], ep["course_title"]
        transcribing = False
        ignored_tracks = None

        def stopped() -> bool:
            return cancelled() or bool(item_cancel_check and item_cancel_check(item_id))

        def on_progress(stage: str, pct: int, detail: str) -> None:
            if stopped():
                return
            detail = redact_secrets(detail, secrets)
            if progress_updater:
                progress_updater(item_id, stage, pct, detail)
            else:
                _update_item_stage(db, item_id, stage, pct, detail)

        def finish(detail: str, segments: list[dict] | None = None, metadata: dict | None = None) -> None:
            with db.session() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if stopped() or not conn.execute("SELECT 1 FROM batch_items WHERE id = ?", (item_id,)).fetchone():
                    return
                if metadata is not None and segments is not None:
                    save_episode_transcript(conn, paths, ep, segments, metadata)
                status = "analyzing" if selected_skills else "done"
                conn.execute(
                    """
                    UPDATE batch_items SET status = ?, stage = ?, progress_pct = ?, stage_detail = ?,
                        reused_transcript = ?, force_transcribe = 0, error_code = '', error_msg = '', updated_at = ?
                    WHERE id = ?
                    """,
                    (status, status, 95 if selected_skills else 100,
                     detail + ("，等待课程分析" if selected_skills else ""), int(metadata is None), utc_now_iso(), item_id),
                )
            if selected_skills:
                group = item["episode_id"] if per_episode else item["course_id"]
                pending_analysis.setdefault(group, []).append(item_id)

        try:
            if stopped():
                return
            if ep["total_episodes"] and page > ep["total_episodes"]:
                raise ValueError(f"P{page} 已不在视频目录中，请重新选集。")
            if selected_skills == [NOTES_ONLY] and (force or not _has_valid_transcript(ep)):
                raise ValueError("未找到有效的已有字幕，请先生成字幕。")
            if not force and _has_valid_transcript(ep):
                finish("复用已有字幕")
                return
            cached_audio = _has_valid_audio(ep)
            # 站点暂停时只继续已授权的本地工作。正常重试即使有音频也先查字幕。
            local_only = cached_audio and (force or (ep["remote_paused"] and auto_transcribe))
            if not local_only:
                if isinstance(adapter, YtDlpBilibiliAdapter):
                    adapter.require_access()
                if bvid.startswith("COURSE_"):
                    raise BilibiliAdapterError("invalid_url", "请先解析短链，再发起站点请求。")
                if sleep_between_requests and remote_calls:
                    deadline = time.monotonic() + settings.request_delay_sec
                    while (remaining := deadline - time.monotonic()) > 0:
                        if stopped():
                            return
                        time.sleep(min(0.1, remaining))
                if stopped():
                    return
                if not remote_calls:
                    cookie_path = _cookie_source(settings)
                remote_calls += 1
                with db.session() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if stopped():
                        return
                    conn.execute(
                        """
                        UPDATE batch_items SET status = 'fetching', stage = 'fetching', progress_pct = 10,
                            stage_detail = '检查 B 站字幕中', updated_at = ? WHERE id = ?
                        """, (utc_now_iso(), item_id),
                    )
                    conn.execute(
                        "UPDATE episodes SET fetch_status = 'fetching', updated_at = ? WHERE id = ?",
                        (utc_now_iso(), ep["id"]),
                    )

                if not force:
                    sub = adapter.fetch_episode_subtitles(bvid, page, cookie_path=cookie_path)
                    ignored_tracks = sub.ignored_tracks
                    if stopped():
                        return
                    # 快捷处理未展开目录。复用已请求的单集元数据，只填占位，不改已保存字幕的来源。
                    if sub.video_title and ep["title"] == f"P{page}" and not ep["transcript_path"]:
                        title = redact_secrets(sub.video_title[:300], secrets)
                        with db.session() as conn:
                            conn.execute("BEGIN IMMEDIATE")
                            if stopped():
                                return
                            conn.execute(
                                "UPDATE episodes SET title=?, duration_sec=MAX(duration_sec, ?), updated_at=? WHERE id=?",
                                (title, sub.duration_sec, utc_now_iso(), ep["id"]),
                            )
                        ep = {**dict(ep), "title": title}
                    if sub.status == "available" and sub.segments:
                        finish("已获取站内字幕", sub.segments, {
                            "source": sub.source, "lang": sub.lang, "ignored_tracks": sub.ignored_tracks,
                        })
                        return
                    # 仅在平台已列出公开音轨、用户明确开启转写时处理字幕登录提示。
                    public_audio = auto_transcribe and sub.status == "login_required" and (cached_audio or sub.audio_available)
                    if not public_audio and sub.status not in {"anon_empty", "available"}:
                        raise BilibiliAdapterError(sub.status, sub.error_message or sub.status)
                    if not auto_transcribe:
                        raise BilibiliAdapterError(
                            "anon_empty", "未检测到可用字幕（匿名访问可能被隐藏），可补充登录重试或点击「直接转写」"
                        )
                    if not cached_audio and not sub.audio_available:
                        raise BilibiliAdapterError("no_audio", sub.error_message or "未找到可用字幕或独立音轨")

            if not cached_audio:
                if isinstance(adapter, YtDlpBilibiliAdapter):
                    adapter.require_access()
                with db.session() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if stopped():
                        return
                    conn.execute(
                        """
                        UPDATE batch_items SET status = 'downloading_audio', stage = 'downloading_audio',
                            progress_pct = 20, stage_detail = '下载音频中...', updated_at = ? WHERE id = ?
                        """, (utc_now_iso(), item_id),
                    )
                dl = _call_with_supported_options(
                    adapter.download_episode_audio, bvid, page, paths.audio_dir,
                    cookie_path=cookie_path, cancel_check=stopped,
                )
                if stopped():
                    return
                if not dl.success:
                    raise BilibiliAdapterError(dl.error_code or "audio_download_failed", dl.error_message)
                if not _has_valid_audio({"audio_path": dl.audio_path}):
                    raise BilibiliAdapterError("audio_missing", "下载未生成有效的音频文件。")
                with db.session() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if stopped():
                        return
                    conn.execute(
                        """
                        UPDATE episodes SET audio_path = ?, fetch_status = 'done',
                            ignored_tracks_json = ?, duration_sec = CASE WHEN duration_sec = 0 THEN ? ELSE duration_sec END,
                            updated_at = ? WHERE id = ?
                        """,
                        (dl.audio_path, ep["ignored_tracks_json"] if force else json.dumps(ignored_tracks, ensure_ascii=False),
                         dl.duration_sec, utc_now_iso(), ep["id"]),
                    )
                    ep = conn.execute("SELECT * FROM episodes WHERE id = ?", (ep["id"],)).fetchone()

            transcribing = True
            with db.session() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if stopped():
                    return
                conn.execute(
                    "UPDATE episodes SET transcribe_status = 'transcribing', updated_at = ? WHERE id = ?",
                    (utc_now_iso(), ep["id"]),
                )
                conn.execute(
                    """
                    UPDATE batch_items SET status = 'transcribing', stage = 'loading_model', progress_pct = 5,
                        stage_detail = '准备加载 Whisper 模型...', updated_at = ? WHERE id = ?
                    """, (utc_now_iso(), item_id),
                )
            result = _call_with_supported_options(
                transcriber.transcribe, Path(ep["audio_path"]), model_size=settings.whisper_model_size,
                device=settings.whisper_device, hf_endpoint=settings.hf_endpoint,
                model_path=settings.whisper_model_path, progress_callback=on_progress, cancel_check=stopped,
                terminology=title_terms(ep["title"], course_title),
            )
            finish("本地转写完成", result.segments, {
                "source": "faster_whisper", "device_used": result.device_used, "compute_type": result.compute_type,
                "elapsed_sec": result.elapsed_sec, "language": result.language, "fallback_reason": result.fallback_reason,
            })
        except BilibiliAdapterError as exc:
            record_failure(item, exc.code, exc.message, transcribing, ignored_tracks)
        except Exception as exc:
            code = "transcribe_failed" if transcribing else "fetch_failed"
            record_failure(item, code, str(exc), transcribing, ignored_tracks)

    for item in items:
        if cancelled():
            return cancel_result()
        if target_item_ids is not None and item["id"] not in target_item_ids:
            continue
        with db.session() as conn:
            ep = conn.execute(
                """
                SELECT e.*, c.title AS course_title, c.total_episodes, b.remote_paused FROM episodes e
                JOIN courses c ON c.id=e.course_id JOIN batch_items bi ON e.id = bi.episode_id
                JOIN batches b ON b.id = bi.batch_id
                WHERE bi.id = ? AND bi.status = 'queued'
                """, (item["id"],),
            ).fetchone()
        if ep:
            process_item(item, ep)

    for group, item_ids in pending_analysis.items():
        if cancelled():
            return cancel_result()

        def analysis_cancelled() -> bool:
            return cancelled() or bool(item_cancel_check and all(item_cancel_check(i) for i in item_ids))

        def report_analysis(detail: str) -> None:
            with db.session() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if analysis_cancelled():
                    return
                message = redact_secrets(detail, secrets)
                now = utc_now_iso()
                conn.executemany(
                    "UPDATE batch_items SET stage_detail = ?, updated_at = ? WHERE id = ? AND status = 'analyzing'",
                    [(message, now, i) for i in item_ids],
                )

        if analysis_cancelled():
            continue
        error = ""
        try:
            if per_episode:
                detail = summarize(db, group, settings, analysis_cancelled, report_analysis)
            else:
                card = run_course_skills(
                    db, group, skill_keys=selected_skills, preserve_human_on_recalc=True,
                    cancel_check=analysis_cancelled, reuse_existing=True, settings=settings,
                    progress_callback=report_analysis,
                )
                detail = card["analysis"]["detail"]
        except Exception as exc:
            error = redact_secrets(str(exc) or type(exc).__name__, secrets)
            detail = error
        with db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if analysis_cancelled():
                continue
            if not error and not per_episode:
                # 重试任一集的分析后，同课程其余已覆盖的分析失败项也已完成。
                _finish_covered_items(conn, group, card, batch_id)
            status = "failed" if error else "done"
            conn.executemany(
                """
                UPDATE batch_items SET status = ?, stage = ?, progress_pct = ?, stage_detail = ?,
                    error_code = ?, error_msg = ?, updated_at = ? WHERE id = ? AND status = 'analyzing'
                """,
                [(status, status, 0 if error else 100, detail,
                  "skill_failed" if error else "", error, utc_now_iso(), i) for i in item_ids],
            )
    if cancelled():
        return cancel_result()
    refresh_batch_status(db, batch_id, cancel_check=cancelled)
    return get_batch_detail(db, batch_id)


def retry_batch_item(
    db: Database,
    paths: AppPaths,
    batch_id: int,
    item_id: int,
    force_transcribe: bool = False,
    adapter: BilibiliAdapterProtocol | None = None,
    transcriber: TranscriberProtocol | None = None,
    sleep_between_requests: bool = False,
) -> dict[str, Any]:
    return run_batch(
        db, paths, batch_id, adapter=adapter, transcriber=transcriber,
        force_transcribe_item_ids={item_id} if force_transcribe else set(),
        target_item_ids={item_id}, sleep_between_requests=sleep_between_requests,
    )


def _safe_unlink(file_path: str, root: Path) -> bool:
    if not file_path:
        return False
    path = Path(file_path)
    try:
        if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            return False
        path.unlink()
        return True
    except OSError:
        return False


def _cleanup_episode_files(conn: Any, paths: AppPaths, episodes: list[Any]) -> int:
    removed = 0
    for ep in episodes:
        if conn.execute("SELECT 1 FROM batch_items WHERE episode_id = ?", (ep["id"],)).fetchone():
            continue  # 仍有其他批次使用同一集的缓存。
        audio_gone = _safe_unlink(ep["audio_path"], paths.audio_dir)
        trans_gone = _safe_unlink(ep["transcript_path"], paths.transcripts_dir)
        removed += int(audio_gone) + int(trans_gone)
        if not audio_gone and not trans_gone:
            continue
        now = utc_now_iso()
        conn.execute(
            """
            UPDATE episodes SET audio_path = CASE WHEN ? THEN '' ELSE audio_path END,
                transcript_path = CASE WHEN ? THEN '' ELSE transcript_path END,
                subtitle_status = CASE WHEN ? THEN 'unknown' ELSE subtitle_status END,
                subtitle_source = CASE WHEN ? THEN 'none' ELSE subtitle_source END,
                transcribe_status = CASE WHEN ? THEN 'pending' ELSE transcribe_status END,
                fetch_status = CASE WHEN ? THEN 'pending' ELSE fetch_status END,
                updated_at = ? WHERE id = ?
            """,
            (audio_gone, trans_gone, trans_gone, trans_gone, trans_gone,
             trans_gone and (audio_gone or not ep["audio_path"]), now, ep["id"]),
        )
        if trans_gone:
            conn.execute(
                "UPDATE course_cards SET review_status = 'pending', updated_at = ? WHERE course_id = ?",
                (now, ep["course_id"]),
            )
    return removed


def delete_course_with_cleanup(
    db: Database, paths: AppPaths, course_id: int, delete_files: bool = False
) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        affected = conn.execute(
            "SELECT DISTINCT batch_id FROM batch_items WHERE course_id = ?", (course_id,)
        ).fetchall()
        eps = conn.execute("SELECT * FROM episodes WHERE course_id = ?", (course_id,)).fetchall()
        if not conn.execute("DELETE FROM courses WHERE id = ?", (course_id,)).rowcount:
            raise ValueError(f"课程不存在: {course_id}")
        removed_files = _cleanup_episode_files(conn, paths, eps) if delete_files else 0
    for row in affected:
        refresh_batch_status(db, row["batch_id"])
    return {"deleted": True, "course_id": course_id, "removed_files": removed_files}


def delete_batch_with_cleanup(
    db: Database, paths: AppPaths, batch_id: int, delete_files: bool = False
) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        eps = conn.execute(
            """
            SELECT e.* FROM batch_items bi JOIN episodes e ON bi.episode_id = e.id
            WHERE bi.batch_id = ?
            """, (batch_id,),
        ).fetchall()
        if not conn.execute("DELETE FROM batches WHERE id = ?", (batch_id,)).rowcount:
            raise ValueError(f"批次不存在: {batch_id}")
        removed_files = _cleanup_episode_files(conn, paths, eps) if delete_files else 0
    return {"deleted": True, "batch_id": batch_id, "removed_files": removed_files}


def delete_batch_item_with_cleanup(
    db: Database, paths: AppPaths, batch_id: int, item_id: int, delete_files: bool = False
) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ep = conn.execute(
            """
            SELECT e.* FROM batch_items bi JOIN episodes e ON bi.episode_id = e.id
            WHERE bi.id = ? AND bi.batch_id = ?
            """, (item_id, batch_id),
        ).fetchone()
        if not ep:
            raise ValueError("批次条目不存在。")
        _reset_episode_progress(conn, batch_id, item_id)
        conn.execute("DELETE FROM batch_items WHERE id = ?", (item_id,))
        removed_files = _cleanup_episode_files(conn, paths, [ep]) if delete_files else 0
    refresh_batch_status(db, batch_id)
    return {"deleted": True, "batch_id": batch_id, "item_id": item_id, "removed_files": removed_files}


def recover_interrupted_tasks(
    db: Database,
    paths: AppPaths,
    adapter: BilibiliAdapterProtocol | None = None,
    transcriber: TranscriberProtocol | None = None,
    enqueue_fn: Callable[[int], Any] | None = None,
) -> list[int]:
    """仅恢复已启动且尚未完成的条目，不重试已失败、已暂停或已取消的工作。"""
    now = utc_now_iso()
    with db.session() as conn:
        interrupted = conn.execute(
            """
            SELECT id, status FROM batches
            WHERE status IN ('running', 'queued', 'cancelling') OR
                (status NOT IN ('cancelled', 'ready') AND EXISTS (
                    SELECT 1 FROM batch_items WHERE batch_id = batches.id
                    AND status IN ('fetching', 'downloading_audio', 'transcribing', 'analyzing', 'cancelling')
                ))
            ORDER BY id
            """
        ).fetchall()
    affected_batches = []
    for row in interrupted:
        bid = int(row["id"])
        if row["status"] == "cancelling":
            mark_batch_cancelled(db, bid)
            continue
        with db.session() as conn:
            _reset_episode_progress(conn, bid)
            conn.execute(
                """
                UPDATE batch_items SET status = 'queued', stage = 'queued', stage_detail = '等待恢复续跑',
                    progress_pct = 0, updated_at = ?
                WHERE batch_id = ? AND status IN ('fetching', 'downloading_audio', 'transcribing', 'analyzing')
                """, (now, bid),
            )
            conn.execute(
                """
                UPDATE batch_items SET status = 'cancelled', stage = 'cancelled', updated_at = ?
                WHERE batch_id = ? AND status = 'cancelling'
                """, (now, bid),
            )
            pending = conn.execute(
                "SELECT 1 FROM batch_items WHERE batch_id = ? AND status = 'queued'", (bid,),
            ).fetchone()
        if not pending:
            refresh_batch_status(db, bid)
            continue
        affected_batches.append(bid)
        if enqueue_fn is not None:
            enqueue_fn(bid)
        else:
            targets, force = prepare_batch_job(db, bid, recovering=True)
            run_batch(
                db, paths, bid, adapter=adapter, transcriber=transcriber,
                target_item_ids=targets, force_transcribe_item_ids=force, managed=True,
            )
    return affected_batches
