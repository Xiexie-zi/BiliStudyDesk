from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import threading
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictBool, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import local_notes
from app.batch_runner import (
    BatchSelectionItem,
    BatchValidationError,
    add_to_inbox,
    create_batch,
    delete_batch_item_with_cleanup,
    delete_batch_with_cleanup,
    delete_course_with_cleanup,
    finish_pending_analysis,
    get_batch_detail,
    get_batches_detail,
    recover_interrupted_tasks,
    resolve_course_catalog,
    run_batch,
    refresh_batch_status,
    save_episode_transcript,
)
from app.bilibili_adapter import BilibiliAdapterError, YtDlpBilibiliAdapter, resolve_ffmpeg_executable
from app.config import API_PROTOCOLS, ApiProtocol, AppPaths, AppSettings, redact_secrets
from app.db import Database, utc_now_iso
from app.episode_notes import NOTES, NOTES_ONLY, bundle, check_notes_config, read_result
from app.exporter import build_batch_index_data, export_approved_courses
from app.llm_client import list_models, test_model_connection, validate_model_name, validate_model_settings
from app.model_protocols import endpoint_identity
from app.parsers import InvalidBilibiliInputError
from app.quick_start import parse_video_line, preview_links, select_links
from app.rag_verifier import IsolatedTestRag
from app.review_service import get_course_card, sync_course_card_from_skills, update_human_review
from app.skills import run_course_skills, update_skill_definition
from app.task_manager import BatchTaskManager
from app.transcriber import (
    SubprocessWhisperTranscriber,
    decode_subtitle_bytes,
    parse_subtitle_text,
    title_terms,
)


STATIC_DIR = Path(__file__).resolve().parent / "static"


class InboxAddRequest(BaseModel):
    inputs: list[str] | None = None
    raw_text: str | None = None
    page_range: str = ""


class SiteAccessRequest(BaseModel):
    platform_permission: StrictBool
    content_permission: StrictBool


class PreviewRequest(BaseModel):
    raw_text: str
    offline: bool = False
    page_range: str = ""


class PinModelRequest(BaseModel):
    model_revision: str


class BatchSelectionPayload(BaseModel):
    course_id: int
    pages: list[int]


class CreateBatchRequest(BaseModel):
    name: str = ""
    selections: list[BatchSelectionPayload]
    selected_skills: list[str] = Field(default_factory=lambda: ["overview", "quality"])
    auto_transcribe_if_no_sub: bool = False


class RetryItemRequest(BaseModel):
    force_transcribe: bool = False


class UpdateSkillRequest(BaseModel):
    prompt_template: str
    enabled_by_default: bool | None = None


class AnalyzeCourseRequest(BaseModel):
    skill_keys: list[str] | None = None
    model_revision: str | None = None


class ReviewUpdateRequest(BaseModel):
    human_fields: dict[str, Any] = Field(default_factory=dict)
    internal_notes: str | None = None
    review_status: str = "pending"
    expected_revision: str | None = None


class ExportRequest(BaseModel):
    course_ids: list[int] | None = None
    batch_id: int | None = None
    output_dir: str | None = None


class RagQueryRequest(BaseModel):
    question: str
    cards_dir: str | None = None
    top_k: int = Field(default=3, ge=1)


class ModelSettingsRequest(BaseModel):
    provider_mode: ApiProtocol | Literal["local_extractive", "local_qwen"] | None = None
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None
    llm_structured: bool | None = None

    @field_validator("llm_base_url", "llm_model", "llm_api_key")
    @classmethod
    def trim_model_fields(cls, value: str | None) -> str | None:
        return value.strip() if value else value


class SettingsUpdateRequest(ModelSettingsRequest):
    bilibili_cookie_path: str | None = None
    bilibili_cookie_text: str | None = None
    whisper_model_size: str | None = None
    whisper_device: Literal["auto", "cuda", "cpu"] | None = None
    hf_endpoint: str | None = None
    whisper_model_path: str | None = None
    request_delay_sec: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @field_validator("hf_endpoint", "llm_base_url")
    @classmethod
    def validate_endpoint(cls, value: str | None) -> str | None:
        if not value:
            return value
        try:
            url = urlsplit(value.strip())
            valid = (url.scheme in {"http", "https"} and url.hostname and url.port != 0
                     and url.username is None and not url.query and not url.fragment)
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("请填写不含登录信息或查询参数的 HTTP(S) 服务地址。")
        return value.strip().rstrip("/")


def create_app(root_dir: Path | str | None = None, auto_recover: bool = True) -> FastAPI:
    paths = AppPaths.from_root(root_dir)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    site = YtDlpBilibiliAdapter()
    task_manager = BatchTaskManager(db, paths, runner_fn=partial(run_batch, adapter=site))

    def require_site() -> None:
        try:
            site.require_access()
        except BilibiliAdapterError as exc:
            raise HTTPException(403, exc.message) from None

    manual_jobs: dict[int, str] = {}
    job_lock = threading.Lock()

    def check_course_idle(course_id: int) -> None:
        with db.session() as conn:
            bids = conn.execute(
                "SELECT DISTINCT batch_id FROM batch_items WHERE course_id = ?", (course_id,)
            ).fetchall()
        if course_id in manual_jobs or any(task_manager.is_batch_busy(row["batch_id"]) for row in bids):
            raise HTTPException(status_code=409, detail="该课程正在导入、分析或执行批次，请勿重复提交。")

    @contextmanager
    def reserve_course(course_id: int, detail: str):
        with job_lock:
            check_course_idle(course_id)
            manual_jobs[course_id] = detail
        try:
            yield
        finally:
            with job_lock:
                manual_jobs.pop(course_id, None)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        with db.session() as conn:
            conn.execute("UPDATE model_calls SET status = 'interrupted' WHERE status = 'running'")
        task_manager.start()
        if auto_recover:
            recover_interrupted_tasks(db, paths, enqueue_fn=task_manager.submit_recovered_batch)
        try:
            yield
        finally:
            site.set_access(platform_permission=False, content_permission=False)
            task_manager.stop()

    app = FastAPI(
        title="视频字幕与 AI 笔记",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None, redoc_url=None,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"], www_redirect=False)
    app.state.paths = paths
    app.state.db = db
    app.state.task_manager = task_manager

    @app.middleware("http")
    async def local_workbench_requests(request: Request, call_next):
        # 网页也能向本机提交普通表单。防止其他站点代用户启动处理或更改配置。
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            site = request.headers.get("sec-fetch-site")
            expected = f"{request.url.scheme}://{request.headers.get('host', '')}"
            if site in {"same-site", "cross-site"} or (origin and origin.lower() != expected.lower()):
                return JSONResponse(status_code=403, content={"detail": "请从工作台页面提交此操作。"})
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path == "/":
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'"
            )
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        else:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        if request.url.path.startswith("/api/settings"):
            # FastAPI 默认返回出错字段的 input，地址和其他误填字段中可能包含密钥。
            return JSONResponse(status_code=422, content={
                "detail": [{"loc": err["loc"], "msg": err["msg"]} for err in exc.errors()]
            })
        return await request_validation_exception_handler(request, exc)

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def serve_index() -> HTMLResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.is_file():
            raise HTTPException(status_code=404, detail="前端页面未找到。")
        # 升级后，同一端口的旧浏览器缓存可能混用新页面和旧脚本。
        html = index_path.read_text(encoding="utf-8")
        for asset in STATIC_DIR.iterdir():
            ref = f'"/static/{asset.name}"'
            if ref in html and asset.suffix in {".js", ".css", ".svg"}:
                version = hashlib.sha256(asset.read_bytes()).hexdigest()[:12]
                html = html.replace(ref, f'"/static/{asset.name}?v={version}"')
        return HTMLResponse(html)

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "model_diagnostics": True,
            "site_enabled": site.enabled,
            "episode_notes": True,
            "multi_protocol": True,
            "local_qwen_available": local_notes.available(),
            "db_path": str(paths.db_path),
            "ffmpeg": resolve_ffmpeg_executable() or "",
        }

    @app.put("/api/site-access")
    def update_site_access(req: SiteAccessRequest) -> dict[str, bool]:
        site.set_access(platform_permission=req.platform_permission, content_permission=req.content_permission)
        return {"site_enabled": site.enabled}

    # --- 收件箱与课程 ---
    @app.post("/api/courses/preview")
    def api_preview(req: PreviewRequest) -> dict[str, Any]:
        return preview_links(req.raw_text, offline=req.offline, page_range=req.page_range).public()

    @app.post("/api/courses/inbox")
    def api_add_inbox(req: InboxAddRequest) -> dict[str, Any]:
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
            # 同一视频只返回一份目录，避免长课的分集列表随选择数量重复传输。
            first = add_to_inbox(db, preview.links[0][1])
            first["preselected_pages"] = [link.preselected_p for _, link in preview.links]
            total = first["course"]["total_episodes"]
            if total and first["preselected_pages"][-1] > total:
                raise HTTPException(400, f"已存目录只有 {total} 集，请检查分集或刷新目录。")
            return {"added_or_matched": [first], "errors": []}

        results = []
        errors = []
        for idx, line in enumerate(items):
            try:
                added = add_to_inbox(db, parse_video_line(line))
                total = added["course"]["total_episodes"]
                if total and (added["preselected_p"] or 1) > total:
                    raise InvalidBilibiliInputError(f"已存目录只有 {total} 集，请检查分集或刷新目录。")
                results.append(added)
            except InvalidBilibiliInputError as exc:
                errors.append({"index": idx, "input": line, "error": str(exc)})

        if not results and errors:
            raise HTTPException(status_code=400, detail=errors[0]["error"])

        return {"added_or_matched": results, "errors": errors}

    @app.get("/api/courses")
    def api_list_courses() -> dict[str, Any]:
        from app.batch_runner import _course_row_to_dict

        with db.session() as conn:
            rows = conn.execute("SELECT * FROM courses ORDER BY id DESC").fetchall()
            courses = [_course_row_to_dict(conn, r) for r in rows]
        return {"courses": courses}

    @app.delete("/api/courses/{course_id}")
    def api_delete_course(course_id: int, delete_files: bool = False) -> dict[str, Any]:
        try:
            with job_lock:
                check_course_idle(course_id)
                return delete_course_with_cleanup(db, paths, course_id, delete_files=delete_files)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/courses/{course_id}/resolve")
    def api_resolve_course(course_id: int) -> dict[str, Any]:
        require_site()
        settings = db.load_settings()
        try:
            with reserve_course(course_id, "正在展开目录"):
                course = resolve_course_catalog(db, paths, course_id, adapter=site)
            return {"course": course}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except BilibiliAdapterError as exc:
            safe_msg = redact_secrets(exc.message, [settings.bilibili_cookie_text, settings.llm_api_key])
            raise HTTPException(status_code=502, detail=f"[{exc.code}] {safe_msg}") from exc

    # --- 批次与队列 ---
    @app.post("/api/batches")
    def api_create_batch(req: CreateBatchRequest) -> dict[str, Any]:
        try:
            selections = [BatchSelectionItem(course_id=s.course_id, pages=s.pages) for s in req.selections]
            batch = create_batch(
                db,
                selections,
                selected_skills=req.selected_skills,
                name=req.name,
                auto_transcribe_if_no_sub=req.auto_transcribe_if_no_sub,
            )
            return {"batch": batch}
        except BatchValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def visible_batch(batch: dict[str, Any], active_id: int | None) -> dict[str, Any]:
        # SQLite 的结束状态先于队列释放课程。收尾期间保持轮询，避免刚显示完成就被拒绝重试。
        if batch["id"] == active_id and batch["status"] in {"completed", "partial", "paused_rate_limit", "ready"}:
            return {**batch, "status": "running"}
        return batch

    def batch_snapshot(batch_id: int) -> dict[str, Any]:
        return visible_batch(get_batch_detail(db, batch_id), task_manager.get_active_batch_id())

    @app.get("/api/batches")
    def api_list_batches() -> dict[str, Any]:
        batches = get_batches_detail(db)
        active_id = task_manager.get_active_batch_id()
        return {"batches": [visible_batch(b, active_id) for b in batches], "active_batch_id": active_id}

    @app.get("/api/batches/{batch_id}")
    def api_get_batch(batch_id: int) -> dict[str, Any]:
        try:
            return {"batch": batch_snapshot(batch_id)}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    def dispatch(batch_id: int, sync: bool, model_revision: str | None = None, **kwargs: Any) -> dict[str, Any]:
        try:
            with db.session() as conn:
                courses = conn.execute(
                    "SELECT DISTINCT course_id FROM batch_items WHERE batch_id = ?", (batch_id,)
                ).fetchall()
            with job_lock:
                batch = get_batch_detail(db, batch_id)
                if model_revision and batch["selected_skills"] and db.load_settings().model_revision != model_revision:
                    raise BatchValidationError("模型设置已变化，请核对当前模型再运行任务。")
                if batch["selected_skills"] in ([NOTES], [NOTES_ONLY]):
                    settings = db.load_settings()
                    try:
                        check_notes_config(settings)
                    except ValueError as exc:
                        raise BatchValidationError(str(exc)) from exc
                if any(r["course_id"] in manual_jobs for r in courses):
                    raise HTTPException(status_code=409, detail="课程正在导入或分析，请稍后再运行批次。")
                finished = task_manager.submit_batch(batch_id, **kwargs)
            if sync:
                finished.wait()
                return {"batch": batch_snapshot(batch_id)}
            return {"batch": batch_snapshot(batch_id), "queued": True}
        except BatchValidationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/batches/{batch_id}/run")
    def api_run_batch(batch_id: int, sync: bool = False, model_revision: str | None = None) -> dict[str, Any]:
        return dispatch(batch_id, sync, model_revision)

    @app.post("/api/batches/{batch_id}/cancel")
    def api_cancel_batch(batch_id: int) -> dict[str, Any]:
        try:
            batch = task_manager.cancel_batch(batch_id)
            return {"batch": batch}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.delete("/api/batches/{batch_id}")
    def api_delete_batch(batch_id: int, delete_files: bool = False) -> dict[str, Any]:
        try:
            with db.session() as conn:
                row = conn.execute("SELECT id FROM batches WHERE id = ?", (batch_id,)).fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="批次不存在。")
            task_manager.cancel_batch(batch_id)
            return delete_batch_with_cleanup(db, paths, batch_id, delete_files=delete_files)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.delete("/api/batches/{batch_id}/items/{item_id}")
    def api_delete_batch_item(batch_id: int, item_id: int, delete_files: bool = False) -> dict[str, Any]:
        try:
            task_manager.cancel_item(batch_id, item_id)
            return delete_batch_item_with_cleanup(db, paths, batch_id, item_id, delete_files=delete_files)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/batches/{batch_id}/resume")
    def api_resume_batch(batch_id: int, sync: bool = False, model_revision: str | None = None) -> dict[str, Any]:
        return dispatch(batch_id, sync, model_revision, resume=True)

    @app.post("/api/batches/{batch_id}/items/{item_id}/retry")
    def api_retry_batch_item(
        batch_id: int, item_id: int, req: RetryItemRequest, sync: bool = False, model_revision: str | None = None,
    ) -> dict[str, Any]:
        return dispatch(
            batch_id, sync, model_revision, target_item_ids={item_id},
            force_transcribe_item_ids={item_id} if req.force_transcribe else set(),
        )

    @app.get("/api/batches/{batch_id}/index")
    def api_batch_index(batch_id: int) -> dict[str, Any]:
        try:
            return build_batch_index_data(db, batch_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # --- 人工导入字幕 / 本地音频 ---
    @contextmanager
    def importing_episode(episode_id: int):
        with db.session() as conn:
            row = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="分集不存在。")
        with reserve_course(row["course_id"], "正在导入或转写"):
            yield dict(row)

    def finish_import(ep: dict, segments: list, metadata: dict) -> dict[str, Any]:
        now = utc_now_iso()
        manual = metadata["source"] == "manual_import"
        with db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            tpath = save_episode_transcript(conn, paths, ep, segments, metadata)
            # 离线导入只完成文本准备。分析要等用户显式启动，也不重开已结束的历史批次。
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
                    detail += "，请启动批次或在审阅页分析"
                conn.execute(
                    """
                    UPDATE batch_items SET status = ?, stage = ?, progress_pct = ?, stage_detail = ?,
                        force_transcribe = 0, reused_transcript = 0, error_code = '', error_msg = '', updated_at = ?
                    WHERE id = ?
                    """,
                    (status, status, 95 if pending else 100, detail, now, row["id"]),
                )
        for row in changed:
            refresh_batch_status(db, row["batch_id"])
        return {"episode_id": ep["id"], "segments_count": len(segments), "transcript_path": str(tpath)}

    @app.get("/api/episodes/{episode_id}/result")
    def episode_result(episode_id: int):
        try:
            with db.session() as conn:
                conn.execute("BEGIN")
                return read_result(conn, episode_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/api/batches/{batch_id}/download")
    def download_batch(batch_id: int):
        try:
            return Response(bundle(db, batch_id), media_type="application/zip", headers={
                "Content-Disposition": f'attachment; filename="videos-{batch_id}.zip"',
                "Cache-Control": "no-store",
            })
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    def read_subtitle(file: UploadFile | None, subtitle_text: str | None) -> tuple[list, dict]:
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

    @app.post("/api/episodes/{episode_id}/import-subtitle")
    def api_import_subtitle(
        episode_id: int,
        file: UploadFile | None = File(default=None),
        subtitle_text: str | None = Form(default=None),
    ) -> dict[str, Any]:
        with importing_episode(episode_id) as ep:
            return finish_import(ep, *read_subtitle(file, subtitle_text))

    @app.post("/api/quick-start")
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
    ) -> dict[str, Any]:
        if not offline:
            require_site()
        if not offline and (file is not None or subtitle_text):
            raise HTTPException(400, "导入字幕请切换到本地字幕。")
        subtitle = read_subtitle(file, subtitle_text) if offline else None
        settings = db.load_settings()
        try:
            if with_notes:
                check_notes_config(settings)
                if model_revision != settings.model_revision:
                    raise HTTPException(409, "生效的模型已变化，请刷新并确认模型后重新开始。")
            links = preview_links(raw_text, offline=offline, page_range=page_range).resolve(settings.request_delay_sec, site)
            with job_lock:
                # 展开短链期间可能从另一页改了模型，不向未经本次确认的服务提交字幕。
                if with_notes and db.load_settings().model_revision != model_revision:
                    raise HTTPException(409, "模型设置已变化，请刷新后重新开始。")
                selections, name = select_links(db, links)
                for cid in {s.course_id for s in selections}:
                    check_course_idle(cid)
                if offline:
                    sel = selections[0]
                    with db.session() as conn:
                        old = conn.execute(
                            "SELECT id, transcript_path FROM episodes WHERE course_id=? AND page=?",
                            (sel.course_id, sel.pages[0]),
                        ).fetchone()
                    if old and old["transcript_path"] and old["id"] != replace_episode_id:
                        return JSONResponse(status_code=409, content={
                            "replace_episode_id": old["id"],
                            "detail": f"{links[0].bvid} P{sel.pages[0]} 已有字幕。替换会影响引用该集的所有批次，笔记需重新生成。",
                        })
                mode = NOTES_ONLY if offline else NOTES
                batch = create_batch(db, selections, selected_skills=[mode] if with_notes else [], name=name,
                                     auto_transcribe_if_no_sub=not offline and auto_transcribe_if_no_sub)
                if subtitle:
                    with db.session() as conn:
                        ep = conn.execute("SELECT * FROM episodes WHERE id=?",
                                          (batch["items"][0]["episode_id"],)).fetchone()
                    finish_import(dict(ep), *subtitle)
                if not offline or with_notes:
                    task_manager.submit_batch(batch["id"])
            return {"batch": batch_snapshot(batch["id"])}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    def transcribe_local(ep: dict, audio: Path) -> dict[str, Any]:
        if not audio.is_file():
            raise HTTPException(status_code=400, detail="该分集尚未保存本地音频，请先采集或上传音频。")
        settings = db.load_settings()
        with db.session() as conn:
            conn.execute(
                "UPDATE episodes SET transcribe_status = 'transcribing', updated_at = ? WHERE id = ?",
                (utc_now_iso(), ep["id"]),
            )
        try:
            with db.session() as conn:
                title = conn.execute("SELECT title FROM courses WHERE id=?", (ep["course_id"],)).fetchone()[0]
            terms = title_terms(ep["title"], title)
            result = SubprocessWhisperTranscriber().transcribe(
                audio, model_size=settings.whisper_model_size, device=settings.whisper_device,
                hf_endpoint=settings.hf_endpoint, model_path=settings.whisper_model_path,
                **({"terminology": terms} if terms else {}),
            )
            return finish_import(ep, result.segments, {
                "source": "faster_whisper", "device_used": result.device_used, "language": result.language,
                "elapsed_sec": result.elapsed_sec, "compute_type": result.compute_type,
            })
        except (RuntimeError, ValueError, OSError) as exc:
            safe = redact_secrets(str(exc), [settings.llm_api_key, settings.bilibili_cookie_text])
            with db.session() as conn:
                conn.execute(
                    """
                    UPDATE episodes SET transcribe_status = 'failed', last_error_code = 'transcribe_failed',
                        last_error_msg = ?, updated_at = ? WHERE id = ?
                    """,
                    (safe, utc_now_iso(), ep["id"]),
                )
            raise HTTPException(status_code=502, detail=f"音频转写失败，已保留音频。{safe}") from exc

    @app.post("/api/episodes/{episode_id}/import-audio")
    def api_import_audio(
        episode_id: int,
        file: UploadFile = File(...),
        transcribe_now: bool = Form(default=True),
    ) -> dict[str, Any]:
        with importing_episode(episode_id) as ep:
            ext = Path(file.filename or "audio.mp3").suffix.lower() or ".mp3"
            if not re.fullmatch(r"\.[a-z0-9]{1,10}", ext):
                raise HTTPException(status_code=400, detail="音频文件扩展名不正确。")
            dest = paths.audio_dir / f"{ep['bvid']}_p{ep['page']}_manual{ext}"
            with tempfile.NamedTemporaryFile(dir=paths.audio_dir, delete=False) as tmp:
                temp_path = Path(tmp.name)
            try:
                with temp_path.open("wb") as fp:
                    shutil.copyfileobj(file.file, fp)
                    if fp.tell() == 0:
                        raise HTTPException(status_code=400, detail="上传的音频为空。")
                temp_path.replace(dest)
            finally:
                temp_path.unlink(missing_ok=True)
            with db.session() as conn:
                conn.execute(
                    """
                    UPDATE episodes SET audio_path = ?, fetch_status = 'done', transcribe_status = 'pending',
                        last_error_code = '', last_error_msg = '', updated_at = ? WHERE id = ?
                    """,
                    (str(dest), utc_now_iso(), episode_id),
                )
            response = {"episode_id": episode_id, "audio_path": str(dest), "segments_count": 0}
            if transcribe_now:
                response.update(transcribe_local(ep, dest))
            return response

    @app.post("/api/episodes/{episode_id}/transcribe")
    def api_transcribe_episode(episode_id: int) -> dict[str, Any]:
        with importing_episode(episode_id) as ep:
            return transcribe_local(ep, Path(ep["audio_path"]))

    # --- Skills 与课程审阅 ---
    @app.get("/api/skills")
    def api_list_skills() -> dict[str, Any]:
        with db.session() as conn:
            rows = conn.execute("SELECT * FROM skills ORDER BY rowid ASC").fetchall()
        return {"skills": [dict(r) for r in rows]}

    @app.put("/api/skills/{skill_key}")
    def api_update_skill(skill_key: str, req: UpdateSkillRequest) -> dict[str, Any]:
        try:
            skill = update_skill_definition(db, skill_key, req.prompt_template, req.enabled_by_default)
            return {"skill": skill}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/courses/{course_id}/analyze")
    def api_analyze_course(course_id: int, req: AnalyzeCourseRequest) -> dict[str, Any]:
        def progress(detail: str) -> None:
            with job_lock:
                manual_jobs[course_id] = detail

        try:
            with reserve_course(course_id, "正在准备课程文本"):
                if req.model_revision and db.load_settings().model_revision != req.model_revision:
                    raise HTTPException(409, "模型设置已变化，请核对当前模型再开始分析。")
                card = run_course_skills(db, course_id, skill_keys=req.skill_keys, progress_callback=progress)
                finish_pending_analysis(db, course_id, card)
            return {"card": card}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            settings = db.load_settings()
            safe = redact_secrets(str(exc), [settings.llm_api_key, settings.bilibili_cookie_text])
            raise HTTPException(status_code=502, detail=safe) from exc

    @app.get("/api/courses/{course_id}/analysis-status")
    def api_analysis_status(course_id: int) -> dict[str, Any]:
        with job_lock:
            return {"detail": manual_jobs.get(course_id, "")}

    @app.get("/api/courses/{course_id}/card")
    def api_get_course_card(course_id: int) -> dict[str, Any]:
        try:
            return {"card": get_course_card(db, course_id, check_source=True)}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/courses/{course_id}/versions")
    def api_get_course_versions(course_id: int) -> dict[str, Any]:
        try:
            card = get_course_card(db, course_id)
            return {"course_id": course_id, "versions": card.get("versions", [])}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.put("/api/courses/{course_id}/review")
    def api_update_course_review(course_id: int, req: ReviewUpdateRequest) -> dict[str, Any]:
        try:
            card = update_human_review(
                db,
                course_id,
                human_fields=req.human_fields,
                internal_notes=req.internal_notes,
                review_status=req.review_status,
                expected_revision=req.expected_revision,
            )
            return {"card": card}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/courses/{course_id}/sync-card")
    def api_sync_card(course_id: int) -> dict[str, Any]:
        try:
            return {"card": sync_course_card_from_skills(db, course_id, reset_to_pending=False)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # --- 导出与隔离 RAG 测试 ---
    @app.post("/api/exports")
    def api_export_approved(req: ExportRequest) -> dict[str, Any]:
        try:
            res = export_approved_courses(
                db, paths, course_ids=req.course_ids, output_dir=req.output_dir, batch_id=req.batch_id,
            )
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc
        return {"export": res}

    @app.get("/api/exports")
    def api_list_exports() -> dict[str, Any]:
        with db.session() as conn:
            rows = conn.execute("SELECT * FROM exports ORDER BY id DESC LIMIT 20").fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["exported_bvids"] = json.loads(item.pop("exported_bvids_json") or "[]")
            out.append(item)
        return {"exports": out}

    @app.post("/api/rag/test-query")
    def api_rag_test_query(req: RagQueryRequest) -> dict[str, Any]:
        cards_dir = Path(req.cards_dir) if req.cards_dir else (paths.exports_dir / "latest" / "cards")
        rag = IsolatedTestRag()
        chunks_loaded = rag.ingest_directory(cards_dir) if cards_dir.is_dir() else 0
        res = rag.query(req.question, top_k=req.top_k)
        res["chunks_loaded"] = chunks_loaded
        res["cards_dir"] = str(cards_dir)
        return res

    # --- 设置（凭据脱敏） ---
    @app.get("/api/settings")
    def api_get_settings() -> dict[str, Any]:
        return {"settings": db.load_settings().to_public_dict()}

    def model_config(current: AppSettings, updates: dict[str, Any]) -> AppSettings:
        candidate = replace(current, **updates)
        try:
            if candidate.llm_model and "llm_model" in updates:
                validate_model_name(candidate)
            if current.llm_api_key and "llm_api_key" not in updates and endpoint_identity(candidate) != endpoint_identity(current):
                raise ValueError("服务地址或 API 协议已变更，请重新填写 API Key，避免把原密钥发给新服务。")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return candidate

    @app.post("/api/settings/test-model")
    def api_test_model(req: ModelSettingsRequest) -> dict[str, Any]:
        candidate = model_config(db.load_settings(), req.model_dump(exclude_none=True))
        try:
            if candidate.provider_mode == "local_qwen":
                local_notes.check_runtime()
                model = local_notes.NAME
            elif candidate.provider_mode not in API_PROTOCOLS:
                raise ValueError("仅字幕模式不调用模型，请先选择本机 Qwen 或模型 API。")
            else:
                validate_model_settings(candidate)
                model = candidate.llm_model
            with db.model_call(model, "连接测试"):
                return test_model_connection(candidate)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/settings/models")
    def api_models(req: ModelSettingsRequest) -> dict[str, Any]:
        candidate = model_config(db.load_settings(), req.model_dump(exclude_none=True))
        if candidate.provider_mode not in API_PROTOCOLS:
            raise HTTPException(400, "请先选择模型 API，再查询可用模型。")
        try:
            return {"models": list_models(candidate)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/model-calls")
    def api_model_calls() -> dict[str, Any]:
        return {"calls": db.recent_model_calls()}

    @app.put("/api/settings")
    def api_update_settings(req: SettingsUpdateRequest) -> dict[str, Any]:
        with job_lock:
            return save_settings(req.model_dump(exclude_none=True))

    def save_settings(updates: dict[str, Any]) -> dict[str, Any]:
        current = db.load_settings()
        candidate = model_config(current, updates)
        if ModelSettingsRequest.model_fields.keys() & updates.keys() and candidate.provider_mode != "local_extractive":
            try:
                check_notes_config(candidate)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        if any(getattr(current, k) != getattr(candidate, k) for k in ModelSettingsRequest.model_fields):
            with db.session() as conn:
                busy = conn.execute(
                    "SELECT 1 FROM batches WHERE status IN ('queued', 'running') AND selected_skills_json != '[]'"
                ).fetchone()
            if busy or manual_jobs:
                raise HTTPException(status_code=409, detail="任务执行中，结束后再更改模型设置。")
        return {"settings": db.save_settings(updates).to_public_dict()}

    @app.get("/api/settings/profiles")
    def list_profiles():
        return {"profiles": db.public_profiles()}

    @app.post("/api/settings/profiles")
    def pin_model(req: PinModelRequest):
        with job_lock:
            current = db.load_settings()
            if req.model_revision != current.model_revision:
                raise HTTPException(409, "当前配置已变化，请刷新后重试。")
            try:
                check_notes_config(current)
                db.pin_model(current)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            return list_profiles()

    @app.post("/api/settings/profiles/{profile_id}/activate")
    def activate_profile(profile_id: int):
        with job_lock:
            profile = db.load_profile(profile_id)
            if not profile:
                raise HTTPException(404, "该配置已移除，请刷新后重试。")
            # 协议、地址和密钥一起从本机读取，不接受客户端字段覆盖。
            profile["llm_structured"] = bool(profile["llm_structured"])
            return save_settings(profile)

    @app.delete("/api/settings/profiles/{profile_id}")
    def unpin_model(profile_id: int):
        with job_lock:
            db.unpin_model(profile_id)
            return list_profiles()

    return app


app = create_app()
