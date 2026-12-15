from __future__ import annotations

import logging
import queue
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from app.core.config import AppPaths
from app.core.db import Database
from app.services.batch_runner import (
    BatchValidationError,
    _call_with_supported_options,
    get_batch_detail,
    mark_batch_cancelled,
    mark_worker_failed,
    prepare_batch_job,
    run_batch,
)


@dataclass
class _QueuedBatchJob:
    batch_id: int
    target_item_ids: set[int]
    force_transcribe_item_ids: set[int]
    sleep_between_requests: bool
    cancel_event: threading.Event = field(default_factory=threading.Event)
    cancelled_item_ids: set[int] = field(default_factory=set)
    done_event: threading.Event = field(default_factory=threading.Event)


class BatchTaskManager:
    """同步和异步请求共用单个执行队列。用户取消与服务停止分别处理。"""

    def __init__(
        self,
        db: Database,
        paths: AppPaths,
        runner_fn: Callable[..., dict[str, Any]] | None = None,
        cancel_grace_sec: float = 1.5,
    ) -> None:
        self.db = db
        self.paths = paths
        self.runner_fn = runner_fn or run_batch
        self.cancel_grace_sec = cancel_grace_sec
        self._queue: queue.Queue[_QueuedBatchJob | None] = queue.Queue()
        self._lock = threading.Lock()
        self._jobs_by_batch: dict[int, _QueuedBatchJob] = {}
        self._active_job: _QueuedBatchJob | None = None
        self._worker_gen = 0
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._spawn_worker_locked()

    def _spawn_worker_locked(self) -> None:
        self._worker_gen += 1
        gen = self._worker_gen
        self._thread = threading.Thread(
            target=self._worker_loop,
            args=(gen, self._queue),
            name=f"batch-worker-{gen}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        # 不把正常关机当作用户取消。数据库中的排队和中间态将由启动恢复逻辑接管。
        with self._lock:
            self._worker_gen += 1
            for job in self._jobs_by_batch.values():
                job.cancel_event.set()
                job.done_event.set()
            self._jobs_by_batch.clear()
            self._active_job = None
            thread = self._thread
            self._thread = None
            self._queue.put(None)
            self._queue = queue.Queue()
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)

    def submit_batch(
        self,
        batch_id: int,
        target_item_ids: set[int] | None = None,
        force_transcribe_item_ids: set[int] | None = None,
        sleep_between_requests: bool = True,
        resume: bool = False,
        *,
        recovering: bool = False,
    ) -> threading.Event:
        with self._lock:
            if batch_id in self._jobs_by_batch:
                raise BatchValidationError("该批次已排队或正在执行，请勿重复提交。")
            targets, force_ids = prepare_batch_job(
                self.db, batch_id, target_item_ids, force_transcribe_item_ids, resume, recovering
            )
            job = _QueuedBatchJob(batch_id, targets, force_ids, sleep_between_requests)
            self._jobs_by_batch[batch_id] = job
            if self._thread is None or not self._thread.is_alive():
                self._spawn_worker_locked()
            self._queue.put(job)
            return job.done_event

    def submit_recovered_batch(self, batch_id: int) -> None:
        self.submit_batch(batch_id, recovering=True)

    def run_sync(self, batch_id: int, **kwargs: Any) -> dict[str, Any]:
        self.submit_batch(batch_id, **kwargs).wait()
        return get_batch_detail(self.db, batch_id)

    def is_batch_busy(self, batch_id: int) -> bool:
        with self._lock:
            return batch_id in self._jobs_by_batch

    def cancel_item(self, batch_id: int, item_id: int) -> None:
        with self._lock:
            job = self._jobs_by_batch.get(batch_id)
            if not job or item_id not in job.target_item_ids:
                return
            job.cancelled_item_ids.add(item_id)
            # 删除批次中的一集不应取消其余分集。
            if not job.target_item_ids <= job.cancelled_item_ids:
                return
            job.cancel_event.set()
        self._release_cancelled_job(job)

    def cancel_batch(self, batch_id: int) -> dict[str, Any]:
        with self._lock:
            job = self._jobs_by_batch.get(batch_id)
            if job:
                job.cancel_event.set()
            result = mark_batch_cancelled(self.db, batch_id)
        if job:
            self._release_cancelled_job(job)
        return result

    def _release_cancelled_job(self, job: _QueuedBatchJob) -> None:
        with self._lock:
            if self._active_job is not job:
                self._finish_locked(job)
                return
        if job.done_event.wait(timeout=self.cancel_grace_sec):
            return
        with self._lock:
            if self._active_job is job:
                # 底层阻塞无法立即退出时退役旧线程，禁止其继续消费队列。
                self._finish_locked(job)
                self._spawn_worker_locked()

    def _finish_locked(self, job: _QueuedBatchJob) -> None:
        if self._active_job is job:
            self._active_job = None
        if self._jobs_by_batch.get(job.batch_id) is job:
            del self._jobs_by_batch[job.batch_id]
        job.done_event.set()

    def get_active_batch_id(self) -> int | None:
        with self._lock:
            return self._active_job.batch_id if self._active_job else None

    def _worker_loop(self, gen: int, jobs: queue.Queue[_QueuedBatchJob | None]) -> None:
        while gen == self._worker_gen:
            job = jobs.get()
            if job is None:
                jobs.task_done()
                return
            try:
                with self._lock:
                    if job.cancel_event.is_set() or gen != self._worker_gen:
                        continue
                    self._active_job = job
                _call_with_supported_options(
                    self.runner_fn, self.db, self.paths, job.batch_id,
                    target_item_ids=job.target_item_ids,
                    force_transcribe_item_ids=job.force_transcribe_item_ids,
                    sleep_between_requests=job.sleep_between_requests,
                    cancel_check=job.cancel_event.is_set,
                    item_cancel_check=job.cancelled_item_ids.__contains__,
                    managed=True,
                )
            except Exception as exc:
                with self._lock:
                    if not job.cancel_event.is_set():
                        try:
                            mark_worker_failed(self.db, job.batch_id, exc)
                        except Exception:
                            # 避免日志带入原始异常中的凭据或整段字幕。
                            logging.getLogger(__name__).error("无法记录批次 #%s 的失败状态", job.batch_id)
            finally:
                with self._lock:
                    self._finish_locked(job)
                jobs.task_done()
