"""API 共享运行时状态与并发/权限辅助工具。"""
from __future__ import annotations

import threading
from contextlib import contextmanager

from fastapi import HTTPException, Request

from app.core.bilibili_adapter import BilibiliAdapterError, YtDlpBilibiliAdapter
from app.core.config import AppPaths
from app.core.db import Database
from app.services.task_manager import BatchTaskManager


class WorkbenchRuntime:
    """持有单实例工作台的数据库、路径、站点适配器、后台队列和课程互斥锁。"""

    def __init__(self, paths: AppPaths, db: Database, site: YtDlpBilibiliAdapter, task_manager: BatchTaskManager) -> None:
        self.paths = paths
        self.db = db
        self.site = site
        self.task_manager = task_manager
        self.manual_jobs: dict[int, str] = {}
        self.job_lock = threading.Lock()

    def require_site(self) -> None:
        try:
            self.site.require_access()
        except BilibiliAdapterError as exc:
            raise HTTPException(403, exc.message) from None

    def check_course_idle(self, course_id: int) -> None:
        with self.db.session() as conn:
            bids = conn.execute(
                "SELECT DISTINCT batch_id FROM batch_items WHERE course_id = ?", (course_id,)
            ).fetchall()
        if course_id in self.manual_jobs or any(self.task_manager.is_batch_busy(row["batch_id"]) for row in bids):
            raise HTTPException(status_code=409, detail="该课程正在导入、分析或执行批次，请勿重复提交。")

    @contextmanager
    def reserve_course(self, course_id: int, detail: str):
        with self.job_lock:
            self.check_course_idle(course_id)
            self.manual_jobs[course_id] = detail
        try:
            yield
        finally:
            with self.job_lock:
                self.manual_jobs.pop(course_id, None)


def get_runtime(request: Request) -> WorkbenchRuntime:
    return request.app.state.runtime
