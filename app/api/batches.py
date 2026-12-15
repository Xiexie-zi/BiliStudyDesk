"""批次任务队列与整批 ZIP 导出路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.deps import WorkbenchRuntime, get_runtime
from app.services.batch_runner import (
    BatchSelectionItem,
    BatchValidationError,
    create_batch,
    delete_batch_item_with_cleanup,
    delete_batch_with_cleanup,
    get_batch_detail,
    get_batches_detail,
)
from app.services.episode_notes import NOTES, NOTES_ONLY, bundle, check_notes_config

router = APIRouter()


class BatchSelectionPayload(BaseModel):
    course_id: int
    pages: list[int]


class CreateBatchRequest(BaseModel):
    name: str = ""
    selections: list[BatchSelectionPayload]
    selected_skills: list[str] = Field(default_factory=list)
    auto_transcribe_if_no_sub: bool = False


class RetryItemRequest(BaseModel):
    force_transcribe: bool = False


def _visible_batch(batch: dict[str, Any], active_id: int | None) -> dict[str, Any]:
    if batch["id"] == active_id and batch["status"] in {"completed", "partial", "paused_rate_limit", "ready"}:
        return {**batch, "status": "running"}
    return batch


def _batch_snapshot(rt: WorkbenchRuntime, batch_id: int) -> dict[str, Any]:
    return _visible_batch(get_batch_detail(rt.db, batch_id), rt.task_manager.get_active_batch_id())


def _dispatch(
    rt: WorkbenchRuntime, batch_id: int, sync: bool, model_revision: str | None = None, **kwargs: Any
) -> dict[str, Any]:
    try:
        with rt.db.session() as conn:
            courses = conn.execute(
                "SELECT DISTINCT course_id FROM batch_items WHERE batch_id = ?", (batch_id,)
            ).fetchall()
        with rt.job_lock:
            batch = get_batch_detail(rt.db, batch_id)
            if model_revision and batch["selected_skills"] and rt.db.load_settings().model_revision != model_revision:
                raise BatchValidationError("模型设置已变化，请核对当前模型再运行任务。")
            if batch["selected_skills"] in ([NOTES], [NOTES_ONLY]):
                settings = rt.db.load_settings()
                try:
                    check_notes_config(settings)
                except ValueError as exc:
                    raise BatchValidationError(str(exc)) from exc
            if any(r["course_id"] in rt.manual_jobs for r in courses):
                raise HTTPException(status_code=409, detail="课程正在导入或分析，请稍后再运行批次。")
            finished = rt.task_manager.submit_batch(batch_id, **kwargs)
        if sync:
            finished.wait()
            return {"batch": _batch_snapshot(rt, batch_id)}
        return {"batch": _batch_snapshot(rt, batch_id), "queued": True}
    except BatchValidationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/batches")
def api_create_batch(req: CreateBatchRequest, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    try:
        selections = [BatchSelectionItem(course_id=s.course_id, pages=s.pages) for s in req.selections]
        batch = create_batch(
            rt.db,
            selections,
            selected_skills=req.selected_skills,
            name=req.name,
            auto_transcribe_if_no_sub=req.auto_transcribe_if_no_sub,
        )
        return {"batch": batch}
    except BatchValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/batches")
def api_list_batches(rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    batches = get_batches_detail(rt.db)
    active_id = rt.task_manager.get_active_batch_id()
    return {"batches": [_visible_batch(b, active_id) for b in batches], "active_batch_id": active_id}


@router.get("/api/batches/{batch_id}")
def api_get_batch(batch_id: int, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    try:
        return {"batch": _batch_snapshot(rt, batch_id)}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/batches/{batch_id}/run")
def api_run_batch(
    batch_id: int, sync: bool = False, model_revision: str | None = None, rt: WorkbenchRuntime = Depends(get_runtime)
) -> dict[str, Any]:
    return _dispatch(rt, batch_id, sync, model_revision)


@router.post("/api/batches/{batch_id}/cancel")
def api_cancel_batch(batch_id: int, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    try:
        batch = rt.task_manager.cancel_batch(batch_id)
        return {"batch": batch}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/api/batches/{batch_id}")
def api_delete_batch(
    batch_id: int, delete_files: bool = False, rt: WorkbenchRuntime = Depends(get_runtime)
) -> dict[str, Any]:
    try:
        with rt.db.session() as conn:
            row = conn.execute("SELECT id FROM batches WHERE id = ?", (batch_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="批次不存在。")
        rt.task_manager.cancel_batch(batch_id)
        return delete_batch_with_cleanup(rt.db, rt.paths, batch_id, delete_files=delete_files)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/api/batches/{batch_id}/items/{item_id}")
def api_delete_batch_item(
    batch_id: int, item_id: int, delete_files: bool = False, rt: WorkbenchRuntime = Depends(get_runtime)
) -> dict[str, Any]:
    try:
        rt.task_manager.cancel_item(batch_id, item_id)
        return delete_batch_item_with_cleanup(rt.db, rt.paths, batch_id, item_id, delete_files=delete_files)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/batches/{batch_id}/resume")
def api_resume_batch(
    batch_id: int, sync: bool = False, model_revision: str | None = None, rt: WorkbenchRuntime = Depends(get_runtime)
) -> dict[str, Any]:
    return _dispatch(rt, batch_id, sync, model_revision, resume=True)


@router.post("/api/batches/{batch_id}/items/{item_id}/retry")
def api_retry_batch_item(
    batch_id: int,
    item_id: int,
    req: RetryItemRequest,
    sync: bool = False,
    model_revision: str | None = None,
    rt: WorkbenchRuntime = Depends(get_runtime),
) -> dict[str, Any]:
    return _dispatch(
        rt,
        batch_id,
        sync,
        model_revision,
        target_item_ids={item_id},
        force_transcribe_item_ids={item_id} if req.force_transcribe else set(),
    )


@router.get("/api/batches/{batch_id}/download")
def download_batch(batch_id: int, rt: WorkbenchRuntime = Depends(get_runtime)) -> Response:
    try:
        return Response(
            bundle(rt.db, batch_id),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="videos-{batch_id}.zip"',
                "Cache-Control": "no-store",
            },
        )
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
