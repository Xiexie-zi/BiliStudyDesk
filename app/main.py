"""FastAPI 应用装配、安全中间件与静态页面托管。"""
from __future__ import annotations

import hashlib
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api import batches, courses, settings, skills
from app.api.deps import WorkbenchRuntime
from app.core.bilibili_adapter import YtDlpBilibiliAdapter
from app.core.config import AppPaths
from app.core.db import Database
from app.services.batch_runner import recover_interrupted_tasks, run_batch
from app.services.skill_runner import sync_repo_skills
from app.services.task_manager import BatchTaskManager

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(root_dir: Path | str | None = None, auto_recover: bool = True) -> FastAPI:
    paths = AppPaths.from_root(root_dir)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    sync_repo_skills(db)
    site = YtDlpBilibiliAdapter()
    task_manager = BatchTaskManager(db, paths, runner_fn=partial(run_batch, adapter=site))
    runtime = WorkbenchRuntime(paths=paths, db=db, site=site, task_manager=task_manager)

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
        title="BiliStudyDesk · 分集字幕与学习笔记",
        version="0.2.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"], www_redirect=False)
    app.state.paths = paths
    app.state.db = db
    app.state.task_manager = task_manager
    app.state.runtime = runtime

    @app.middleware("http")
    async def local_workbench_requests(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            fetch_site = request.headers.get("sec-fetch-site")
            expected = f"{request.url.scheme}://{request.headers.get('host', '')}"
            if fetch_site in {"same-site", "cross-site"} or (origin and origin.lower() != expected.lower()):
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
        response.headers["Cache-Control"] = "no-cache" if request.url.path.startswith("/static/") else "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        if request.url.path.startswith("/api/settings"):
            return JSONResponse(
                status_code=422,
                content={"detail": [{"loc": err["loc"], "msg": err["msg"]} for err in exc.errors()]},
            )
        return await request_validation_exception_handler(request, exc)

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def serve_index() -> HTMLResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.is_file():
            raise HTTPException(status_code=404, detail="前端页面未找到。")
        html = index_path.read_text(encoding="utf-8")
        for asset in STATIC_DIR.iterdir():
            ref = f'"/static/{asset.name}"'
            if ref in html and asset.suffix in {".js", ".css", ".svg"}:
                version = hashlib.sha256(asset.read_bytes()).hexdigest()[:12]
                html = html.replace(ref, f'"/static/{asset.name}?v={version}"')
        return HTMLResponse(html)

    app.include_router(settings.router)
    app.include_router(courses.router)
    app.include_router(batches.router)
    app.include_router(skills.router)

    return app


app = create_app()
