"""课程、快捷处理、字幕导入与本地音频转写路由。"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.deps import WorkbenchRuntime, get_runtime
from app.core.bilibili_adapter import BilibiliAdapterError
from app.core.config import redact_secrets
from app.core.db import utc_now_iso
from app.core.parsers import InvalidBilibiliInputError
from app.core.transcriber import (
    SubprocessWhisperTranscriber,
    decode_subtitle_bytes,
    parse_subtitle_text,
    title_terms,
)
from app.services.batch_runner import (
    _course_row_to_dict,
    add_to_inbox,
    create_batch,
    delete_course_with_cleanup,
    get_batch_detail,
    refresh_batch_status,
    resolve_course_catalog,
    save_episode_transcript,
)
from app.services.episode_notes import NOTES, NOTES_ONLY, check_notes_config, read_result
from app.services.quick_start import parse_video_line, preview_links, select_links

router = APIRouter()


class InboxAddRequest(BaseModel):
    inputs: list[str] | None = None
    raw_text: str | None = None
    page_range: str = ""


class PreviewRequest(BaseModel):
    raw_text: str
    offline: bool = False
    page_range: str = ""


def _read_subtitle(file: UploadFile | None, subtitle_text: str | None) -> tuple[list, dict]:
    if file is not None:
        if subtitle_text and subtitle_text.strip():
            raise HTTPException(400, "请选择文件或粘贴文本其中一种。")
        try:
            raw = file.file.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise HTTPException(413, "单个字幕文件不能超过 8 MiB。")
            text = decode_subtitle_bytes(raw)
        except UnicodeError as exc:
            raise HTTPException(400, "字幕编码无法识别，请转为 UTF-8。") from exc
    elif subtitle_text:
        text = subtitle_text
    else:
        raise HTTPException(400, "请上传字幕文件或粘贴字幕文本。")
    filename = Path((file.filename or "").replace("\\", "/")).name if file else "pasted"
    segments = parse_subtitle_text(text, ext_hint=Path(filename).suffix)
    if not segments:
        raise HTTPException(400, "未能解析出有效的时间戳字幕片段。请使用 SRT、VTT 或 [00:10] 文本等格式。")
    return segments, {"source": "manual_import", "filename": filename}


@contextmanager
def _importing_episode(rt: WorkbenchRuntime, episode_id: int):
    with rt.db.session() as conn:
        row = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="分集不存在。")
    with rt.reserve_course(row["course_id"], "正在导入或转写"):
        yield dict(row)


def _finish_import(rt: WorkbenchRuntime, ep: dict, segments: list, metadata: dict) -> dict[str, Any]:
    now = utc_now_iso()
    manual = metadata["source"] == "manual_import"
    with rt.db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        tpath = save_episode_transcript(conn, rt.paths, ep, segments, metadata)
        changed = conn.execute(
            """
            SELECT bi.id, bi.batch_id, b.selected_skills_json
            FROM batch_items bi JOIN batches b ON b.id = bi.batch_id
            WHERE bi.episode_id = ? AND bi.status != 'cancelled'
                AND b.status NOT IN ('completed', 'cancelled')
            """,
            (ep["id"],),
        ).fetchall()
        for row in changed:
            pending = bool(json.loads(row["selected_skills_json"]))
            status = "awaiting_analysis" if pending else "done"
            detail = "已导入字幕" if manual else "已完成本地转写"
            if pending:
                detail += "，请启动批次生成简要笔记"
            conn.execute(
                """
                UPDATE batch_items SET status = ?, stage = ?, progress_pct = ?, stage_detail = ?,
                    force_transcribe = 0, reused_transcript = 0, error_code = '', error_msg = '', updated_at = ?
                WHERE id = ?
                """,
                (status, status, 95 if pending else 100, detail, now, row["id"]),
            )
    for row in changed:
        refresh_batch_status(rt.db, row["batch_id"])
    return {"episode_id": ep["id"], "segments_count": len(segments), "transcript_path": str(tpath)}


def _transcribe_local(rt: WorkbenchRuntime, ep: dict, audio: Path) -> dict[str, Any]:
    if not audio.is_file():
        raise HTTPException(status_code=400, detail="该分集尚未保存本地音频，请先采集或上传音频。")
    settings = rt.db.load_settings()
    with rt.db.session() as conn:
        conn.execute(
            "UPDATE episodes SET transcribe_status = 'transcribing', updated_at = ? WHERE id = ?",
            (utc_now_iso(), ep["id"]),
        )
    try:
        with rt.db.session() as conn:
            title = conn.execute("SELECT title FROM courses WHERE id=?", (ep["course_id"],)).fetchone()[0]
        terms = title_terms(ep["title"], title)
        result = SubprocessWhisperTranscriber().transcribe(
            audio,
            model_size=settings.whisper_model_size,
            device=settings.whisper_device,
            hf_endpoint=settings.hf_endpoint,
            model_path=settings.whisper_model_path,
            **({"terminology": terms} if terms else {}),
        )
        return _finish_import(
            rt,
            ep,
            result.segments,
            {
                "source": "faster_whisper",
                "device_used": result.device_used,
                "language": result.language,
                "elapsed_sec": result.elapsed_sec,
                "compute_type": result.compute_type,
            },
        )
    except (RuntimeError, ValueError, OSError) as exc:
        safe = redact_secrets(str(exc), [settings.llm_api_key, settings.bilibili_cookie_text])
        with rt.db.session() as conn:
            conn.execute(
                """
                UPDATE episodes SET transcribe_status = 'failed', last_error_code = 'transcribe_failed',
                    last_error_msg = ?, updated_at = ? WHERE id = ?
                """,
                (safe, utc_now_iso(), ep["id"]),
            )
        raise HTTPException(status_code=502, detail=f"音频转写失败，已保留音频。{safe}") from exc


@router.post("/api/courses/preview")
def api_preview(req: PreviewRequest) -> dict[str, Any]:
    return preview_links(req.raw_text, offline=req.offline, page_range=req.page_range).public()


@router.post("/api/courses/inbox")
def api_add_inbox(req: InboxAddRequest, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    items: list[str] = []
    if req.inputs:
        items.extend(x.strip() for x in req.inputs if x and x.strip())
    elif req.raw_text:
        items.extend(x.strip() for x in req.raw_text.splitlines() if x.strip())

    if not items:
        raise HTTPException(status_code=400, detail="请至少提供一条 B 站链接、BV 号或分享文本。")

    if req.page_range.strip():
        preview = preview_links("\n".join(items), page_range=req.page_range)
        if preview.errors:
            raise HTTPException(400, preview.errors[0])
        first = add_to_inbox(rt.db, preview.links[0][1])
        first["preselected_pages"] = [link.preselected_p for _, link in preview.links]
        total = first["course"]["total_episodes"]
        if total and first["preselected_pages"][-1] > total:
            raise HTTPException(400, f"已存目录只有 {total} 集，请检查分集或刷新目录。")
        return {"added_or_matched": [first], "errors": []}

    results = []
    errors = []
    for idx, line in enumerate(items):
        try:
            added = add_to_inbox(rt.db, parse_video_line(line))
            total = added["course"]["total_episodes"]
            if total and (added["preselected_p"] or 1) > total:
                raise InvalidBilibiliInputError(f"已存目录只有 {total} 集，请检查分集或刷新目录。")
            results.append(added)
        except InvalidBilibiliInputError as exc:
            errors.append({"index": idx, "input": line, "error": str(exc)})

    if not results and errors:
        raise HTTPException(status_code=400, detail=errors[0]["error"])

    return {"added_or_matched": results, "errors": errors}


@router.get("/api/courses")
def api_list_courses(rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    with rt.db.session() as conn:
        rows = conn.execute("SELECT * FROM courses ORDER BY id DESC").fetchall()
        courses = [_course_row_to_dict(conn, r) for r in rows]
    return {"courses": courses}


@router.delete("/api/courses/{course_id}")
def api_delete_course(
    course_id: int, delete_files: bool = False, rt: WorkbenchRuntime = Depends(get_runtime)
) -> dict[str, Any]:
    try:
        with rt.job_lock:
            rt.check_course_idle(course_id)
            return delete_course_with_cleanup(rt.db, rt.paths, course_id, delete_files=delete_files)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/courses/{course_id}/resolve")
def api_resolve_course(course_id: int, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    rt.require_site()
    settings = rt.db.load_settings()
    try:
        with rt.reserve_course(course_id, "正在展开目录"):
            course = resolve_course_catalog(rt.db, rt.paths, course_id, adapter=rt.site)
        return {"course": course}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BilibiliAdapterError as exc:
        safe_msg = redact_secrets(exc.message, [settings.bilibili_cookie_text, settings.llm_api_key])
        raise HTTPException(status_code=502, detail=f"[{exc.code}] {safe_msg}") from exc


@router.get("/api/episodes/{episode_id}/result")
def episode_result(episode_id: int, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    try:
        with rt.db.session() as conn:
            conn.execute("BEGIN")
            return read_result(conn, episode_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/api/episodes/{episode_id}/import-subtitle")
def api_import_subtitle(
    episode_id: int,
    file: UploadFile | None = File(default=None),
    subtitle_text: str | None = Form(default=None),
    rt: WorkbenchRuntime = Depends(get_runtime),
) -> dict[str, Any]:
    with _importing_episode(rt, episode_id) as ep:
        return _finish_import(rt, ep, *_read_subtitle(file, subtitle_text))


@router.post("/api/episodes/{episode_id}/import-audio")
def api_import_audio(
    episode_id: int,
    file: UploadFile = File(...),
    transcribe_now: bool = Form(default=True),
    rt: WorkbenchRuntime = Depends(get_runtime),
) -> dict[str, Any]:
    with _importing_episode(rt, episode_id) as ep:
        ext = Path(file.filename or "audio.mp3").suffix.lower() or ".mp3"
        if not re.fullmatch(r"\.[a-z0-9]{1,10}", ext):
            raise HTTPException(status_code=400, detail="音频文件扩展名不正确。")
        dest = rt.paths.audio_dir / f"{ep['bvid']}_p{ep['page']}_manual{ext}"
        with tempfile.NamedTemporaryFile(dir=rt.paths.audio_dir, delete=False) as tmp:
            temp_path = Path(tmp.name)
        try:
            with temp_path.open("wb") as fp:
                shutil.copyfileobj(file.file, fp)
                if fp.tell() == 0:
                    raise HTTPException(status_code=400, detail="上传的音频为空。")
            temp_path.replace(dest)
        finally:
            temp_path.unlink(missing_ok=True)
        with rt.db.session() as conn:
            conn.execute(
                """
                UPDATE episodes SET audio_path = ?, fetch_status = 'done', transcribe_status = 'pending',
                    last_error_code = '', last_error_msg = '', updated_at = ? WHERE id = ?
                """,
                (str(dest), utc_now_iso(), episode_id),
            )
        response = {"episode_id": episode_id, "audio_path": str(dest), "segments_count": 0}
        if transcribe_now:
            response.update(_transcribe_local(rt, ep, dest))
        return response


@router.post("/api/episodes/{episode_id}/transcribe")
def api_transcribe_episode(episode_id: int, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    with _importing_episode(rt, episode_id) as ep:
        return _transcribe_local(rt, ep, Path(ep["audio_path"]))


@router.post("/api/quick-start")
def quick_start(
    raw_text: str = Form(...),
    page_range: str = Form(""),
    offline: bool = Form(False),
    with_notes: bool = Form(False),
    model_revision: str = Form(""),
    auto_transcribe_if_no_sub: bool = Form(False),
    replace_episode_id: int | None = Form(None),
    file: UploadFile | None = File(None),
    subtitle_text: str | None = Form(None),
    rt: WorkbenchRuntime = Depends(get_runtime),
) -> Any:
    if not offline:
        rt.require_site()
    if not offline and (file is not None or subtitle_text):
        raise HTTPException(400, "导入字幕请切换到本地字幕。")
    subtitle = _read_subtitle(file, subtitle_text) if offline else None
    settings = rt.db.load_settings()
    try:
        if with_notes:
            check_notes_config(settings)
            if model_revision != settings.model_revision:
                raise HTTPException(409, "生效的模型已变化，请刷新并确认模型后重新开始。")
        links = preview_links(raw_text, offline=offline, page_range=page_range).resolve(
            settings.request_delay_sec, rt.site
        )
        with rt.job_lock:
            if with_notes and rt.db.load_settings().model_revision != model_revision:
                raise HTTPException(409, "模型设置已变化，请刷新后重新开始。")
            selections, name = select_links(rt.db, links)
            for cid in {s.course_id for s in selections}:
                rt.check_course_idle(cid)
            if offline:
                sel = selections[0]
                with rt.db.session() as conn:
                    old = conn.execute(
                        "SELECT id, transcript_path FROM episodes WHERE course_id=? AND page=?",
                        (sel.course_id, sel.pages[0]),
                    ).fetchone()
                if old and old["transcript_path"] and old["id"] != replace_episode_id:
                    return JSONResponse(
                        status_code=409,
                        content={
                            "replace_episode_id": old["id"],
                            "detail": f"{links[0].bvid} P{sel.pages[0]} 已有字幕。替换会影响引用该集的所有批次，笔记需重新生成。",
                        },
                    )
            mode = NOTES_ONLY if offline else NOTES
            batch = create_batch(
                rt.db,
                selections,
                selected_skills=[mode] if with_notes else [],
                name=name,
                auto_transcribe_if_no_sub=not offline and auto_transcribe_if_no_sub,
            )
            if subtitle:
                with rt.db.session() as conn:
                    ep = conn.execute(
                        "SELECT * FROM episodes WHERE id=?", (batch["items"][0]["episode_id"],)
                    ).fetchone()
                _finish_import(rt, dict(ep), *subtitle)
            if not offline or with_notes:
                rt.task_manager.submit_batch(batch["id"])
            active_id = rt.task_manager.get_active_batch_id()
            snap = get_batch_detail(rt.db, batch["id"])
            if snap["id"] == active_id and snap["status"] in {"completed", "partial", "paused_rate_limit", "ready"}:
                snap = {**snap, "status": "running"}
        return {"batch": snap}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
