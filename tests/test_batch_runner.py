from __future__ import annotations

from pathlib import Path

import pytest

from app.core.bilibili_adapter import AudioDownloadResult, CatalogResult, EpisodeMeta, SubtitleFetchResult
from app.core.config import AppPaths
from app.core.db import Database, utc_now_iso
from app.core.transcriber import TranscriptionResult
from app.services.batch_runner import (
    BatchSelectionItem,
    BatchValidationError,
    add_to_inbox,
    create_batch,
    delete_batch_item_with_cleanup,
    delete_batch_with_cleanup,
    delete_course_with_cleanup,
    recover_interrupted_tasks,
    resolve_course_catalog,
    retry_batch_item,
    run_batch,
)


class FakeAdapter:
    def __init__(self, mode_by_page: dict[int, str] | None = None) -> None:
        self.mode_by_page = mode_by_page or {}
        self.subtitle_calls: list[int] = []
        self.audio_calls: list[int] = []

    def resolve_catalog(self, url_or_bvid: str, cookie_path: str | None = None) -> CatalogResult:
        return CatalogResult(
            bvid="BV1ResolveP3",
            title="多P选集测试课",
            author="测试作者",
            source_url="https://www.bilibili.com/video/BV1ResolveP3",
            episodes=[EpisodeMeta(page=p, title=f"第{p}集", duration_sec=60) for p in range(1, 5)],
        )

    def fetch_episode_subtitles(self, bvid: str, page: int, cookie_path: str | None = None) -> SubtitleFetchResult:
        self.subtitle_calls.append(page)
        mode = self.mode_by_page.get(page, "human")
        if mode in {"human", "ai"}:
            return SubtitleFetchResult(
                status="available",
                source="bilibili_ai" if mode == "ai" else "bilibili_human",
                lang="zh-CN",
                ignored_tracks=["danmaku"],
                segments=[{"id": 1, "start": 3.0, "end": 8.0, "text": f"P{page} 人工字幕内容 FastAPI"}],
            )
        if mode == "anon_empty_audio":
            return SubtitleFetchResult(
                status="anon_empty",
                source="none",
                ignored_tracks=["danmaku"],
                audio_available=True,
                error_code="no_subtitle",
                error_message="无可用字幕",
            )
        if mode == "rate_limited":
            return SubtitleFetchResult(
                status="rate_limited",
                source="none",
                error_code="rate_limited",
                error_message="触发 412 限流",
            )
        if mode == "login_required":
            return SubtitleFetchResult(
                status="login_required",
                source="none",
                error_code="login_required",
                error_message="需要登录",
            )
        return SubtitleFetchResult(status="invalid_url", source="none", error_code="invalid_url", error_message="失效")

    def download_episode_audio(
        self, bvid: str, page: int, output_dir: Path, cookie_path: str | None = None
    ) -> AudioDownloadResult:
        self.audio_calls.append(page)
        output_dir.mkdir(parents=True, exist_ok=True)
        p = output_dir / f"{bvid}_p{page}.mp3"
        p.write_bytes(b"MP3DATA")
        return AudioDownloadResult(success=True, audio_path=str(p), duration_sec=45)


class FakeTranscriber:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def transcribe(self, audio_path: Path, model_size: str = "small", device: str = "auto") -> TranscriptionResult:
        self.calls.append(audio_path.name)
        return TranscriptionResult(
            segments=[{"id": 1, "start": 1.0, "end": 4.0, "text": f"转写结果 {audio_path.name}"}],
            device_used="cpu",
            compute_type="int8",
            elapsed_sec=0.02,
            audio_duration_sec=45.0,
            language="zh",
        )


def _setup_course(db: Database, bvid: str, pages: int) -> int:
    r = add_to_inbox(db, bvid)
    cid = r["course"]["id"]
    with db.session() as conn:
        conn.execute("UPDATE courses SET title = '测试课', total_episodes = ? WHERE id = ?", (pages, cid))
        for p in range(1, pages + 1):
            conn.execute(
                "INSERT INTO episodes (course_id, bvid, page, title, duration_sec, updated_at) VALUES (?, ?, ?, ?, 100, ?)",
                (cid, bvid, p, f"P{p}", utc_now_iso()),
            )
    return cid


def test_duplicate_inbox_and_30_episode_cap(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)

    r1 = add_to_inbox(db, "https://www.bilibili.com/video/BV1BatchCap0?p=2")
    r2 = add_to_inbox(db, "BV1BatchCap0")
    assert r1["duplicate"] is False
    assert r2["duplicate"] is True
    assert r1["course"]["id"] == r2["course"]["id"]

    cid = r1["course"]["id"]
    with db.session() as conn:
        for p in range(1, 32):
            conn.execute(
                "INSERT INTO episodes (course_id, bvid, page, title, duration_sec, updated_at) VALUES (?, 'BV1BatchCap0', ?, ?, 60, ?)",
                (cid, p, f"P{p}", utc_now_iso()),
            )

    with pytest.raises(BatchValidationError):
        create_batch(db, [BatchSelectionItem(course_id=cid, pages=list(range(1, 32)))])

    # 去重后刚好 30 集应放行
    b = create_batch(db, [BatchSelectionItem(course_id=cid, pages=list(range(1, 31)) + [1, 2])])
    assert len(b["items"]) == 30


def test_has_subtitle_skips_audio_and_no_subtitle_transcribes(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1SubAudio2", 2)

    batch = create_batch(
        db,
        [BatchSelectionItem(course_id=cid, pages=[1, 2])],
        auto_transcribe_if_no_sub=True,
    )
    adapter = FakeAdapter({1: "human", 2: "anon_empty_audio"})
    transcriber = FakeTranscriber()

    res = run_batch(db, paths, batch["id"], adapter=adapter, transcriber=transcriber)
    assert res["status"] == "completed"
    assert adapter.audio_calls == [2]  # P1 有字幕绝不下载音频
    assert len(transcriber.calls) == 1

    # 再次创建批次复用同一分集，不重复访问站点或转写
    batch2 = create_batch(db, [BatchSelectionItem(course_id=cid, pages=[1, 2])])
    adapter.subtitle_calls.clear()
    adapter.audio_calls.clear()
    transcriber.calls.clear()
    res2 = run_batch(db, paths, batch2["id"], adapter=adapter, transcriber=transcriber)
    assert adapter.subtitle_calls == []
    assert adapter.audio_calls == []
    assert transcriber.calls == []
    assert all(it["reused_transcript"] == 1 for it in res2["items"])


def test_rate_limit_pauses_remote_but_finishes_local_audio_and_recovers(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1RateLim03", 4)

    # P3 预先有本地音频，P2 会触发限流；限流后 P3 仍应继续完成本地转写，P4 应被暂停不请求站点
    p3_audio = paths.audio_dir / "BV1RateLim03_p3.mp3"
    p3_audio.write_bytes(b"LOCAL_MP3")
    with db.session() as conn:
        conn.execute("UPDATE episodes SET audio_path = ? WHERE course_id = ? AND page = 3", (str(p3_audio), cid))

    batch = create_batch(db, [BatchSelectionItem(course_id=cid, pages=[1, 2, 3, 4])], auto_transcribe_if_no_sub=True)
    adapter = FakeAdapter({1: "human", 2: "rate_limited", 3: "human", 4: "human"})
    transcriber = FakeTranscriber()

    res = run_batch(db, paths, batch["id"], adapter=adapter, transcriber=transcriber)
    assert res["remote_paused"] is True
    assert 4 not in adapter.subtitle_calls  # 限流后未请求 P4
    by_page = {it["page"]: it for it in res["items"]}
    assert by_page[1]["status"] == "done"
    assert by_page[2]["status"] == "paused_rate_limit"
    assert by_page[3]["status"] == "done"  # 本地音频继续转写成功
    assert by_page[4]["status"] == "paused_rate_limit"

    # 模拟异常中断重启恢复 + 单集重试
    with db.session() as conn:
        conn.execute("UPDATE batches SET status = 'running' WHERE id = ?", (batch["id"],))
        conn.execute("UPDATE batch_items SET status = 'fetching' WHERE batch_id = ? AND page = 4", (batch["id"],))
    adapter.mode_by_page[2] = "human"
    adapter.mode_by_page[4] = "human"
    recovered = recover_interrupted_tasks(db, paths, adapter=adapter, transcriber=transcriber)
    assert batch["id"] in recovered
    res_retry = retry_batch_item(db, paths, batch["id"], by_page[2]["id"], adapter=adapter, transcriber=transcriber)
    assert all(it["status"] == "done" for it in res_retry["items"])


def test_resolve_catalog_preserves_preselected_page(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)

    added = add_to_inbox(db, "https://www.bilibili.com/video/BV1ResolveP3?p=3")
    resolved = resolve_course_catalog(db, paths, added["course"]["id"], adapter=FakeAdapter())
    assert resolved["source_url"] == "https://www.bilibili.com/video/BV1ResolveP3?p=3"
    assert len(resolved["episodes"]) == 4


def test_retry_targets_single_item_only(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1RetryOne1", 3)

    batch = create_batch(db, [BatchSelectionItem(course_id=cid, pages=[1, 2, 3])])
    adapter = FakeAdapter({1: "human", 2: "login_required", 3: "invalid_url"})
    transcriber = FakeTranscriber()
    res1 = run_batch(db, paths, batch["id"], adapter=adapter, transcriber=transcriber)
    by_page = {it["page"]: it for it in res1["items"]}
    assert by_page[2]["status"] == "needs_login"
    assert by_page[3]["status"] == "failed"

    adapter.subtitle_calls.clear()
    adapter.mode_by_page[2] = "human"
    adapter.mode_by_page[3] = "human"
    res2 = retry_batch_item(db, paths, batch["id"], by_page[2]["id"], adapter=adapter, transcriber=transcriber)
    assert adapter.subtitle_calls == [2]  # 仅重试指定分集，不误触发 P3
    by_page2 = {it["page"]: it for it in res2["items"]}
    assert by_page2[2]["status"] == "done"
    assert by_page2[3]["status"] == "failed"


def test_no_subtitle_waits_by_default_and_can_cancel_or_delete_with_cleanup(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1NoSubWt01", 2)

    # 默认 auto_transcribe_if_no_sub=False：无字幕时停在 no_subtitle，不擅自下载长音频
    batch = create_batch(db, [BatchSelectionItem(course_id=cid, pages=[1, 2])])
    adapter = FakeAdapter({1: "anon_empty_audio", 2: "human"})
    transcriber = FakeTranscriber()
    res = run_batch(db, paths, batch["id"], adapter=adapter, transcriber=transcriber)
    assert adapter.audio_calls == []
    assert transcriber.calls == []
    by_page = {it["page"]: it for it in res["items"]}
    assert by_page[1]["status"] == "no_subtitle"
    assert by_page[2]["status"] == "done"

    # 手动点击直接转写 P1
    res_force = retry_batch_item(
        db, paths, batch["id"], by_page[1]["id"], force_transcribe=True, adapter=adapter, transcriber=transcriber
    )
    assert adapter.audio_calls == [1]
    assert len(transcriber.calls) == 1
    assert all(it["status"] == "done" for it in res_force["items"])

    # 验证删除单集（保留缓存 vs 清理缓存）与删除课程
    p1_audio = paths.audio_dir / "BV1NoSubWt01_p1.mp3"
    assert p1_audio.is_file()
    delete_batch_item_with_cleanup(db, paths, batch["id"], by_page[2]["id"], delete_files=False)
    assert (paths.transcripts_dir / "BV1NoSubWt01" / "p2.json").is_file()

    delete_batch_with_cleanup(db, paths, batch["id"], delete_files=True)
    assert not p1_audio.is_file()

    # 取消信号测试
    batch2 = create_batch(db, [BatchSelectionItem(course_id=cid, pages=[1, 2])])
    cancelled_res = run_batch(db, paths, batch2["id"], adapter=adapter, transcriber=transcriber, cancel_check=lambda: True)
    assert cancelled_res["status"] == "cancelled"

    delete_course_with_cleanup(db, paths, cid, delete_files=True)
    assert not (paths.transcripts_dir / "BV1NoSubWt01" / "p2.json").is_file()


def test_legacy_sqlite_schema_migrates_cleanly(tmp_path: Path) -> None:
    import sqlite3

    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            remote_paused INTEGER NOT NULL DEFAULT 0,
            pause_reason TEXT NOT NULL DEFAULT '',
            selected_skills_json TEXT NOT NULL DEFAULT '["overview"]',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE batch_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL,
            course_id INTEGER NOT NULL,
            episode_id INTEGER NOT NULL,
            bvid TEXT NOT NULL,
            page INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            reused_transcript INTEGER NOT NULL DEFAULT 0,
            error_code TEXT NOT NULL DEFAULT '',
            error_msg TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "INSERT INTO batches (name, status, created_at, updated_at) VALUES ('old', 'running', '2026-01-01', '2026-01-01')"
    )
    conn.execute("INSERT INTO batches (name, created_at, updated_at) VALUES ('draft', '2026-01-01', '2026-01-01')")
    conn.execute("""
        INSERT INTO batch_items (batch_id, course_id, episode_id, bvid, page, updated_at)
        VALUES (2, 1, 1, 'BV1ApiTest01', 1, '2026-01-01')
    """)
    conn.commit()
    conn.close()

    db = Database(db_path)
    with db.session() as c2:
        row = c2.execute("SELECT auto_transcribe_if_no_sub FROM batches WHERE name = 'old'").fetchone()
        assert row["auto_transcribe_if_no_sub"] == 0
        cols = {r["name"] for r in c2.execute("PRAGMA table_info(batch_items)").fetchall()}
        assert {"stage", "progress_pct", "stage_detail", "force_transcribe"}.issubset(cols)
        assert c2.execute("SELECT status FROM batches WHERE id=1").fetchone()[0] == "running"
        assert c2.execute("SELECT status FROM batches WHERE id=2").fetchone()[0] == "ready"
        assert c2.execute("SELECT status FROM batch_items WHERE batch_id=2").fetchone()[0] == "ready"


def test_task_manager_watchdog_unblocks_queue_after_cancel_or_delete(tmp_path: Path) -> None:
    import threading
    import time
    from app.services.batch_runner import get_batch_detail
    from app.services.task_manager import BatchTaskManager

    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1Watchdog1", 1)

    b1 = create_batch(db, [BatchSelectionItem(course_id=cid, pages=[1])], name="stuck-batch")
    b2 = create_batch(db, [BatchSelectionItem(course_id=cid, pages=[1])], name="next-batch")

    b1_started = threading.Event()
    release_stuck = threading.Event()

    def _fake_runner(db_arg, paths_arg, batch_id, **_kwargs):
        if batch_id == b1["id"]:
            b1_started.set()
            # 模拟旧任务即使收到 cancel_check 也卡在底层 C 阻塞里不返回
            release_stuck.wait(timeout=5.0)
            return {}
        with db_arg.session() as conn:
            conn.execute("UPDATE batches SET status = 'completed' WHERE id = ?", (batch_id,))
            conn.execute("UPDATE batch_items SET status = 'done', progress_pct = 100 WHERE batch_id = ?", (batch_id,))
        return get_batch_detail(db_arg, batch_id)

    mgr = BatchTaskManager(db, paths, runner_fn=_fake_runner, cancel_grace_sec=0.3)
    mgr.start()
    try:
        mgr.submit_batch(b1["id"])
        assert b1_started.wait(timeout=2.0)

        mgr.submit_batch(b2["id"])
        # 取消并删除 b1，看门狗应在 0.3s 后自动切出新 worker 处理 b2，而不是永久卡在 queued
        mgr.cancel_batch(b1["id"])
        delete_batch_with_cleanup(db, paths, b1["id"])

        deadline = time.perf_counter() + 3.0
        b2_status = ""
        while time.perf_counter() < deadline:
            b2_status = get_batch_detail(db, b2["id"])["status"]
            if b2_status == "completed":
                break
            time.sleep(0.05)
        assert b2_status == "completed", f"删除卡死任务后 b2 仍未完成，当前状态: {b2_status}"
    finally:
        release_stuck.set()
        mgr.stop(timeout=2.0)


def test_short_link_merges_empty_bv_entry_and_keeps_redirect_page(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    existing = add_to_inbox(db, "BV1ResolveP3")["course"]
    short = add_to_inbox(db, "https://b23.tv/Abc123")["course"]
    with pytest.raises(BatchValidationError, match="先解析短链"):
        create_batch(db, [BatchSelectionItem(short["id"], [1])])

    class Redirect(FakeAdapter):
        def resolve_catalog(self, *args, **kwargs):
            catalog = super().resolve_catalog(*args, **kwargs)
            catalog.preselected_p = 3
            return catalog

    result = resolve_course_catalog(db, paths, short["id"], adapter=Redirect())
    assert result["id"] == existing["id"]
    assert result["source_url"].endswith("?p=3")
    assert len(result["episodes"]) == 4
    for page in [0, 5]:
        with pytest.raises(BatchValidationError):
            create_batch(db, [BatchSelectionItem(existing["id"], [page])])


def test_unsubmitted_batch_not_recovered_and_no_skills_means_collect_only(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1Ready0001", 2)
    adapter = FakeAdapter()
    batch = create_batch(db, [BatchSelectionItem(cid, [1, 2])], selected_skills=[])
    assert batch["status"] == "ready"
    assert recover_interrupted_tasks(db, paths, adapter=adapter) == []
    assert adapter.subtitle_calls == []
    result = run_batch(db, paths, batch["id"], adapter=adapter)
    assert result["status"] == "completed"
    with db.session() as conn:
        assert not conn.execute("SELECT * FROM skill_reports").fetchall()


def test_batch_keeps_starting_notes_mode_and_reuses_cached_episode_notes(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1Ready0002", 1)
    db.save_settings({"provider_mode": "openai_compatible", "llm_base_url": "https://api.example.invalid/v1", "llm_model": "demo", "llm_api_key": "k-123456"})
    batch = create_batch(db, [BatchSelectionItem(cid, [1])], selected_skills=["episode_notes"])

    monkeypatch.setattr(
        "app.services.episode_notes.chat_completion",
        lambda *a, **kw: '{"summary":"简要概览","points":[{"text":"核心要点","segment_id":1}]}',
    )

    class ChangedSettings(FakeAdapter):
        def fetch_episode_subtitles(self, *args, **kwargs):
            # 抓取过程中切回仅字幕，不应影响本批已选的简要笔记生成
            db.save_settings({"provider_mode": "local_extractive"})
            return super().fetch_episode_subtitles(*args, **kwargs)

    adapter = ChangedSettings()
    first = run_batch(db, paths, batch["id"], adapter=adapter)
    assert first["status"] == "completed"
    assert "简要笔记生成完成" in first["items"][0]["stage_detail"]
    db.save_settings({"provider_mode": "openai_compatible", "llm_base_url": "https://api.example.invalid/v1", "llm_model": "demo", "llm_api_key": "k-123456"})
    second = run_batch(db, paths, batch["id"], adapter=adapter)
    assert second["status"] == "completed" and adapter.subtitle_calls == [1]
    assert "复用已有 AI 笔记" in second["items"][0]["stage_detail"]


def test_force_failure_preserves_original_and_does_not_repeat_internal_type_error(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1Force0001", 1)
    batch = create_batch(db, [BatchSelectionItem(cid, [1])])
    adapter = FakeAdapter()
    first = run_batch(db, paths, batch["id"], adapter=adapter)["items"][0]
    transcript = Path(first["transcript_path"])
    before = transcript.read_bytes()
    audio = paths.audio_dir / "existing.mp3"
    audio.write_bytes(b"local")
    with db.session() as conn:
        conn.execute("UPDATE episodes SET audio_path = ? WHERE course_id = ?", (str(audio), cid))

    class Broken(FakeTranscriber):
        def transcribe(self, audio_path, **kwargs):
            self.calls.append(audio_path.name)
            raise TypeError("模型内部类型错误")

    transcriber = Broken()
    failure = retry_batch_item(db, paths, batch["id"], first["id"], True, adapter, transcriber)
    assert transcriber.calls == ["existing.mp3"]
    assert failure["items"][0]["error_code"] == "transcribe_failed"
    assert failure["items"][0]["transcript_path"] == str(transcript)
    assert transcript.read_bytes() == before
    success = retry_batch_item(db, paths, batch["id"], first["id"], True, adapter, FakeTranscriber())
    assert success["items"][0]["subtitle_source"] == "faster_whisper"
    assert transcript.read_bytes() != before
    assert adapter.audio_calls == []


def test_recovery_limits_scope_and_keeps_force_intent(tmp_path: Path) -> None:
    from app.services.batch_runner import get_batch_detail, prepare_batch_job

    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1Retry0001", 3)
    batch = create_batch(db, [BatchSelectionItem(cid, [1, 2, 3])])
    adapter = FakeAdapter({2: "login_required", 3: "invalid_url"})
    run_batch(db, paths, batch["id"], adapter=adapter)
    target = batch["items"][0]["id"]
    prepare_batch_job(db, batch["id"], {target}, {target})
    adapter.subtitle_calls.clear()
    transcriber = FakeTranscriber()
    assert recover_interrupted_tasks(db, paths, adapter, transcriber) == [batch["id"]]
    assert adapter.subtitle_calls == []
    assert adapter.audio_calls == [1]
    assert len(transcriber.calls) == 1
    result = get_batch_detail(db, batch["id"])
    assert [r["status"] for r in result["items"]] == ["done", "needs_login", "failed"]
    assert not result["items"][0]["force_transcribe"]


def test_single_retry_preserves_pause_and_notes_failure_is_scoped(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1Pause0001", 3)
    batch = create_batch(db, [BatchSelectionItem(cid, [1, 2, 3])], selected_skills=["episode_notes"])
    adapter = FakeAdapter({2: "rate_limited"})
    monkeypatch.setattr("app.services.batch_runner.summarize", lambda *a, **kw: "简要笔记生成完成")
    run_batch(db, paths, batch["id"], adapter=adapter)

    def broken(*args, **kwargs):
        raise RuntimeError("分析超时")

    monkeypatch.setattr("app.services.batch_runner.summarize", broken)
    adapter.mode_by_page[2] = "human"
    result = retry_batch_item(db, paths, batch["id"], batch["items"][1]["id"], adapter=adapter)
    assert result["status"] == "paused_rate_limit"
    assert result["remote_paused"]
    assert [it["status"] for it in result["items"]] == ["done", "failed", "paused_rate_limit"]
    assert result["items"][1]["stage_detail"] == "分析超时"
    assert result["items"][1]["progress_pct"] == 0


def test_notes_retry_reuses_text_and_finishes_only_targeted_item(tmp_path: Path, monkeypatch) -> None:
    from app.services.batch_runner import get_batch_detail

    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1Retry0002", 3)
    batch = create_batch(db, [BatchSelectionItem(cid, [1, 2, 3])], selected_skills=["episode_notes"])
    adapter = FakeAdapter({3: "login_required"})
    progress = []

    def failing_notes(db_arg, ep_id, settings, stopped, progress_cb):
        progress_cb("正在生成笔记")
        progress.extend(row["stage_detail"] for row in get_batch_detail(db_arg, batch["id"])["items"][:2])
        raise RuntimeError("笔记生成失败")

    with monkeypatch.context() as patch:
        patch.setattr("app.services.batch_runner.summarize", failing_notes)
        result = run_batch(db, paths, batch["id"], adapter=adapter)
    assert "正在生成笔记" in progress
    assert [row["error_code"] for row in result["items"]] == ["skill_failed", "skill_failed", "login_required"]
    monkeypatch.setattr("app.services.batch_runner.summarize", lambda *a, **kw: "简要笔记生成完成")
    result = retry_batch_item(db, paths, batch["id"], batch["items"][0]["id"], adapter=adapter)
    assert adapter.subtitle_calls == [1, 2, 3] and not adapter.audio_calls
    assert [row["status"] for row in result["items"]] == ["done", "failed", "needs_login"]
    assert not result["items"][0]["error_code"] and result["items"][0]["progress_pct"] == 100


def test_shared_cache_survives_deletion_and_corrupt_cache_is_replaced(tmp_path: Path) -> None:
    from app.services.batch_runner import get_batches_detail

    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1Cache0001", 1)
    adapter = FakeAdapter()
    first = create_batch(db, [BatchSelectionItem(cid, [1])])
    second = create_batch(db, [BatchSelectionItem(cid, [1])])
    result = run_batch(db, paths, first["id"], adapter=adapter)
    listed = get_batches_detail(db)
    assert [r["id"] for r in listed] == [second["id"], first["id"]]
    assert listed[1] == result
    transcript = Path(result["items"][0]["transcript_path"])
    assert not delete_batch_with_cleanup(db, paths, first["id"], delete_files=True)["removed_files"]
    assert transcript.is_file()
    transcript.write_text("{", encoding="utf-8")
    result = run_batch(db, paths, second["id"], adapter=adapter)
    assert adapter.subtitle_calls == [1, 1]
    assert result["status"] == "completed"
    assert get_batches_detail(db) == [result]
    assert delete_batch_with_cleanup(db, paths, second["id"], delete_files=True)["removed_files"] == 1
    assert not transcript.exists()


def test_worker_dedup_exception_and_stop_preserve_pending_work(tmp_path: Path) -> None:
    import threading
    from app.services.batch_runner import get_batch_detail
    from app.services.task_manager import BatchTaskManager

    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1Worker001", 2)
    first = create_batch(db, [BatchSelectionItem(cid, [1])])["id"]
    second = create_batch(db, [BatchSelectionItem(cid, [2])])["id"]
    started = threading.Event()
    release = threading.Event()

    def runner(db, paths, batch_id, **kwargs):
        started.set()
        release.wait(3)
        raise RuntimeError("模拟故障 SESSDATA=fake_sample_value")

    manager = BatchTaskManager(db, paths, runner_fn=runner)
    try:
        done = manager.submit_batch(first)
        assert started.wait(2)
        with pytest.raises(BatchValidationError):
            manager.submit_batch(first)
        assert manager.is_batch_busy(first)
        release.set()
        assert done.wait(2)
        result = get_batch_detail(db, first)
        assert result["status"] == "partial"
        assert result["items"][0]["error_code"] == "worker_failed"
        assert "fake_sample_value" not in str(result)
        assert not manager.is_batch_busy(first)
        started.clear()
        release.clear()
        manager.submit_batch(second)
        assert started.wait(2)
        manager.stop(timeout=0.01)
        release.set()
        adapter = FakeAdapter()
        assert recover_interrupted_tasks(db, paths, adapter) == [second]
        assert get_batch_detail(db, second)["status"] == "completed"
    finally:
        release.set()
        manager.stop()


def test_cancelled_worker_cannot_overwrite_its_retried_batch(tmp_path: Path) -> None:
    import threading
    from app.services.batch_runner import get_batch_detail
    from app.services.task_manager import BatchTaskManager

    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1Stale0001", 1)
    bid = create_batch(db, [BatchSelectionItem(cid, [1])])["id"]
    entered = threading.Event()
    release = threading.Event()
    returned = threading.Event()

    class SlowOnce(FakeAdapter):
        def fetch_episode_subtitles(self, *args, **kwargs):
            reply = super().fetch_episode_subtitles(*args, **kwargs)
            if not entered.is_set():
                entered.set()
                release.wait(5)
                reply.segments[0]["text"] = "旧线程返回的字幕"
            return reply

    adapter = SlowOnce()

    def runner(*args, **kwargs):
        result = run_batch(*args, adapter=adapter, **kwargs)
        if kwargs["cancel_check"]():
            returned.set()
        return result

    manager = BatchTaskManager(db, paths, runner_fn=runner, cancel_grace_sec=0.02)
    try:
        manager.submit_batch(bid)
        assert entered.wait(2)
        assert manager.cancel_batch(bid)["status"] == "cancelled"
        result = manager.run_sync(bid, resume=True)
        assert result["status"] == "completed"
        release.set()
        assert returned.wait(2)
        assert get_batch_detail(db, bid)["status"] == "completed"
        assert "旧线程" not in Path(result["items"][0]["transcript_path"]).read_text(encoding="utf-8")
    finally:
        release.set()
        manager.stop()


def test_remove_active_item_cannot_cancel_other_episodes_or_save_stale_results(tmp_path: Path) -> None:
    import threading
    from app.services.batch_runner import get_batch_detail
    from app.services.task_manager import BatchTaskManager

    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1Delete001", 2)
    batch = create_batch(db, [BatchSelectionItem(cid, [1, 2])])
    bid = batch["id"]
    first_id = batch["items"][0]["id"]
    entered = threading.Event()
    release = threading.Event()

    class SlowAdapter(FakeAdapter):
        def fetch_episode_subtitles(self, bvid, page, cookie_path=None):
            if page == 1:
                entered.set()
                release.wait(5)
            return super().fetch_episode_subtitles(bvid, page, cookie_path)

    adapter = SlowAdapter()
    manager = BatchTaskManager(db, paths, runner_fn=lambda *a, **kw: run_batch(*a, adapter=adapter, **kw))
    try:
        done = manager.submit_batch(bid, sleep_between_requests=False)
        assert entered.wait(2)
        manager.cancel_item(bid, first_id)
        delete_batch_item_with_cleanup(db, paths, bid, first_id)
        release.set()
        assert done.wait(3)
        result = get_batch_detail(db, bid)
        assert result["status"] == "completed"
        assert [r["page"] for r in result["items"]] == [2]
        assert not (paths.transcripts_dir / "BV1Delete001" / "p1.json").exists()
        with db.session() as conn:
            row = conn.execute("SELECT * FROM episodes WHERE page = 1").fetchone()
        assert not row["transcript_path"]
        assert row["fetch_status"] != "fetching"
    finally:
        release.set()
        manager.stop()


def test_rate_pause_persists_across_shutdown_mid_local_transcription(tmp_path: Path) -> None:
    from app.services.batch_runner import get_batch_detail, prepare_batch_job

    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1Limit0001", 3)
    local_audio = paths.audio_dir / "local.mp3"
    local_audio.write_bytes(b"local")
    with db.session() as conn:
        conn.execute("UPDATE episodes SET audio_path = ? WHERE page = 2", (str(local_audio),))
    batch = create_batch(db, [BatchSelectionItem(cid, [1, 2, 3])], auto_transcribe_if_no_sub=True)
    bid = batch["id"]
    adapter = FakeAdapter({1: "rate_limited"})
    stopped = False

    class StopDuringLocal(FakeTranscriber):
        def transcribe(self, *args, **kwargs):
            nonlocal stopped
            stopped = True
            raise RuntimeError("服务关闭")

    targets, force = prepare_batch_job(db, bid)
    run_batch(
        db, paths, bid, adapter=adapter, transcriber=StopDuringLocal(), managed=True,
        target_item_ids=targets, force_transcribe_item_ids=force, cancel_check=lambda: stopped,
    )
    assert get_batch_detail(db, bid)["remote_paused"]
    assert recover_interrupted_tasks(db, paths, adapter, FakeTranscriber()) == [bid]
    assert adapter.subtitle_calls == [1]
    result = get_batch_detail(db, bid)
    assert result["status"] == "paused_rate_limit"
    assert [r["status"] for r in result["items"]] == ["paused_rate_limit", "done", "paused_rate_limit"]


def test_cookie_text_stays_in_memory_and_errors_are_redacted(tmp_path: Path) -> None:
    import io

    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1Memory001", 2)
    dummy = "SESSDATA=test_only_secret_value"
    db.save_settings({"bilibili_cookie_text": dummy})
    batch = create_batch(db, [BatchSelectionItem(cid, [1, 2])])

    class SessionAdapter(FakeAdapter):
        def fetch_episode_subtitles(self, bvid, page, cookie_path=None):
            assert isinstance(cookie_path, io.StringIO)
            assert cookie_path.getvalue() == dummy
            self.subtitle_calls.append(page)
            raise RuntimeError(dummy)

    adapter = SessionAdapter()
    result = run_batch(db, paths, batch["id"], adapter=adapter)
    assert adapter.subtitle_calls == [1, 2]
    assert result["status"] == "partial"
    assert "test_only_secret_value" not in str(result)
    assert not list(paths.secrets_dir.iterdir())


@pytest.mark.parametrize("mode, auto, expected", [
    ("ai", True, "bilibili_ai"),
    ("human", False, "bilibili_human"),
    ("anon_empty_audio", False, "no_subtitle"),
    ("login_required", False, "needs_login"),
    ("anon_empty_audio", True, "faster_whisper"),
])
def test_cached_audio_respects_subtitle_priority(tmp_path, mode, auto, expected):
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    cid = _setup_course(db, "BV1Cache0001", 1)
    audio = paths.audio_dir / "cached.mp3"
    audio.write_bytes(b"local")
    with db.session() as conn:
        conn.execute("UPDATE episodes SET audio_path = ?", (str(audio),))
    batch = create_batch(db, [BatchSelectionItem(cid, [1])], auto_transcribe_if_no_sub=auto)
    adapter = FakeAdapter({1: mode})
    transcriber = FakeTranscriber()
    item = run_batch(db, paths, batch["id"], adapter=adapter, transcriber=transcriber)["items"][0]
    assert adapter.subtitle_calls == [1] and not adapter.audio_calls
    assert transcriber.calls == (["cached.mp3"] if expected == "faster_whisper" else [])
    if expected in {"needs_login", "no_subtitle"}:
        assert item["status"] == expected
    else:
        assert item["status"] == "done" and item["subtitle_source"] == expected
