from __future__ import annotations

import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.config import API_PROTOCOLS, AppSettings


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


DEFAULT_SKILLS: list[dict[str, Any]] = [
    {
        "key": "overview",
        "name": "视频概述",
        "description": "一段话说明讲什么、适合谁、看完能做什么。",
        "enabled_by_default": 1,
        "prompt_template": (
            "你正在为学习小组整理 B 站技术课程推荐卡。\n"
            "仅根据提供的带时间戳字幕片段，输出 JSON：\n"
            '{"summary": "一段话概述讲什么/适合谁/看完能做什么", '
            '"target_audience": "适用人群", '
            '"learning_outcomes": ["看完能做什么1"], '
            '"evidence_refs": [{"page": 1, "segment_id": 1, "note": "依据"}]}\n'
            "如仅分析部分分集，必须明确说明范围，禁止对未分析分集下结论。"
        ),
    },
    {
        "key": "content",
        "name": "视频内容",
        "description": "按讲解顺序列出章节、主题和对应时间点。",
        "enabled_by_default": 0,
        "prompt_template": (
            "你正在整理课程章节导航。\n"
            "仅根据提供的字幕片段，按讲解顺序列出章节、主题、主要讲解点以及对应的 (page, segment_id)。\n"
            '输出 JSON：{"chapters": [{"title": "章节名", "summary": "主要内容", '
            '"page": 1, "segment_id": 1, "needs_visual_review": false}]}'
        ),
    },
    {
        "key": "knowledge",
        "name": "视频知识点",
        "description": "提取概念、先修知识、步骤、示例及本课能回答的具体问题。",
        "enabled_by_default": 0,
        "prompt_template": (
            "你正在提取课程可用于课程资料库 检索的知识条目。\n"
            "输出 JSON：{"
            '"concepts": ["核心概念"], '
            '"prerequisites": ["先修要求"], '
            '"steps_and_examples": [{"topic": "步骤/示例", "detail": "说明", "page": 1, "segment_id": 1}], '
            '"answerable_questions": ["学习小组成员可能会问的具体问题"]}'
        ),
    },
    {
        "key": "quality",
        "name": "视频质量",
        "description": "对讲解结构、示例充分度、人群匹配度给判断与证据，单列待人工确认项。",
        "enabled_by_default": 1,
        "prompt_template": (
            "你正在做课程质量初评与审阅辅助。\n"
            "只基于字幕口播文本判断，绝不编造屏幕中未口述的代码或画面；若高度依赖屏幕演示，请标为需回看画面。\n"
            "输出 JSON：{"
            '"structure_assessment": "讲解结构判断", '
            '"example_sufficiency": "示例充分度判断", '
            '"audience_fit": "人群匹配度说明", '
            '"limitations": ["局限或覆盖缺口"], '
            '"evidence": [{"claim": "核心判断", "page": 1, "segment_id": 1}], '
            '"manual_checks": [{"item": "待人工确认项", "tag": "需回看画面", "page": 1, "segment_id": 1}]}'
        ),
    },
]


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS courses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bvid TEXT UNIQUE,
    source_url TEXT NOT NULL,
    raw_input TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    total_episodes INTEGER NOT NULL DEFAULT 0,
    catalog_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'inbox',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    bvid TEXT NOT NULL,
    page INTEGER NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    duration_sec INTEGER NOT NULL DEFAULT 0,
    subtitle_status TEXT NOT NULL DEFAULT 'unknown',
    subtitle_source TEXT NOT NULL DEFAULT 'none',
    subtitle_lang TEXT NOT NULL DEFAULT '',
    ignored_tracks_json TEXT NOT NULL DEFAULT '[]',
    audio_path TEXT NOT NULL DEFAULT '',
    transcript_path TEXT NOT NULL DEFAULT '',
    fetch_status TEXT NOT NULL DEFAULT 'pending',
    transcribe_status TEXT NOT NULL DEFAULT 'pending',
    last_error_code TEXT NOT NULL DEFAULT '',
    last_error_msg TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(course_id, page)
);

CREATE TABLE IF NOT EXISTS episode_notes (
    episode_id INTEGER PRIMARY KEY REFERENCES episodes(id) ON DELETE CASCADE,
    fingerprint TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    result_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    remote_paused INTEGER NOT NULL DEFAULT 0,
    pause_reason TEXT NOT NULL DEFAULT '',
    selected_skills_json TEXT NOT NULL DEFAULT '["overview","quality"]',
    auto_transcribe_if_no_sub INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS batch_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    episode_id INTEGER NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
    bvid TEXT NOT NULL,
    page INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    stage TEXT NOT NULL DEFAULT '',
    progress_pct INTEGER NOT NULL DEFAULT 0,
    stage_detail TEXT NOT NULL DEFAULT '',
    reused_transcript INTEGER NOT NULL DEFAULT 0,
    force_transcribe INTEGER NOT NULL DEFAULT 0,
    error_code TEXT NOT NULL DEFAULT '',
    error_msg TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(batch_id, episode_id)
);

CREATE TABLE IF NOT EXISTS skills (
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    prompt_template TEXT NOT NULL,
    enabled_by_default INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS skill_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    skill_key TEXT NOT NULL REFERENCES skills(key) ON DELETE CASCADE,
    skill_version INTEGER NOT NULL,
    episodes_fingerprint TEXT NOT NULL,
    output_json TEXT NOT NULL,
    provider_used TEXT NOT NULL,
    request_count INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS course_cards (
    course_id INTEGER PRIMARY KEY REFERENCES courses(id) ON DELETE CASCADE,
    coverage_scope TEXT NOT NULL DEFAULT '',
    analyzed_pages_json TEXT NOT NULL DEFAULT '[]',
    generated_json TEXT NOT NULL DEFAULT '{}',
    human_json TEXT NOT NULL DEFAULT '{}',
    internal_notes TEXT NOT NULL DEFAULT '',
    review_status TEXT NOT NULL DEFAULT 'pending',
    approved_version_id INTEGER,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id INTEGER REFERENCES courses(id) ON DELETE CASCADE,
    purpose TEXT NOT NULL,
    model TEXT NOT NULL,
    started_at TEXT NOT NULL,
    duration_ms INTEGER,
    status TEXT NOT NULL
);

-- 只有主动收藏的 API 配置才会保留额外的密钥。不复制 Cookie 或转写设置。
CREATE TABLE IF NOT EXISTS model_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider_mode TEXT NOT NULL,
    llm_base_url TEXT NOT NULL,
    llm_model TEXT NOT NULL,
    llm_structured INTEGER NOT NULL,
    llm_api_key TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(provider_mode, llm_base_url, llm_model)
);

CREATE TABLE IF NOT EXISTS review_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    version_no INTEGER NOT NULL,
    coverage_scope TEXT NOT NULL,
    analyzed_pages_json TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    approved_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS exports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    export_dir TEXT NOT NULL,
    exported_bvids_json TEXT NOT NULL,
    batch_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_batch_items_episode ON batch_items(episode_id);
CREATE INDEX IF NOT EXISTS idx_batch_items_course ON batch_items(course_id);
CREATE INDEX IF NOT EXISTS idx_skill_runs_course_key ON skill_runs(course_id, skill_key, id);
CREATE INDEX IF NOT EXISTS idx_review_versions_course ON review_versions(course_id, version_no);
"""


class Database:
    """SQLite 数据库封装，负责表结构初始化、连接管理与通用配置读写。"""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        return conn

    @contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _migrate_columns(self, conn: sqlite3.Connection) -> None:
        migrations = {
            # NULL 表示历史运行未记录请求次数，不能当作零次调用。
            "skill_runs": [("request_count", "INTEGER")],
            "batches": [
                ("auto_transcribe_if_no_sub", "INTEGER NOT NULL DEFAULT 0"),
            ],
            "batch_items": [
                ("stage", "TEXT NOT NULL DEFAULT ''"),
                ("progress_pct", "INTEGER NOT NULL DEFAULT 0"),
                ("stage_detail", "TEXT NOT NULL DEFAULT ''"),
                ("force_transcribe", "INTEGER NOT NULL DEFAULT 0"),
            ],
        }
        for table, cols in migrations.items():
            existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for col_name, col_def in cols:
                if col_name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")
                    if table == "batch_items" and col_name == "force_transcribe":
                        # 旧版将刚创建、尚未提交的批次也标为 queued。首次升级不能
                        # 把它们当成重启前已在运行的任务，尤其是需要访问模型的批次。
                        conn.execute("""
                            UPDATE batches SET status = 'ready'
                            WHERE status = 'queued' AND remote_paused = 0
                            AND EXISTS (SELECT 1 FROM batch_items WHERE batch_id = batches.id)
                            AND NOT EXISTS (
                                SELECT 1 FROM batch_items WHERE batch_id = batches.id
                                AND (status != 'queued' OR stage != '' OR progress_pct != 0 OR error_code != '')
                            )
                        """)
                        conn.execute("""
                            UPDATE batch_items SET status = 'ready'
                            WHERE status = 'queued' AND batch_id IN (SELECT id FROM batches WHERE status = 'ready')
                        """)

    def init_schema(self) -> None:
        with self.session() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.execute("BEGIN IMMEDIATE")
            self._migrate_columns(conn)
            now = utc_now_iso()
            for sk in DEFAULT_SKILLS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO skills
                    (key, name, description, prompt_template, enabled_by_default, version, updated_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        sk["key"],
                        sk["name"],
                        sk["description"],
                        sk["prompt_template"],
                        sk["enabled_by_default"],
                        now,
                    ),
                )

    def load_settings(self) -> AppSettings:
        defaults = AppSettings()
        with self.session() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        raw: dict[str, Any] = {}
        for row in rows:
            try:
                raw[row["key"]] = json.loads(row["value"])
            except json.JSONDecodeError:
                raw[row["key"]] = row["value"]

        return AppSettings(
            provider_mode=str(raw.get("provider_mode", defaults.provider_mode)),
            llm_last_protocol=str(raw.get("llm_last_protocol", defaults.llm_last_protocol)),
            llm_base_url=str(raw.get("llm_base_url", defaults.llm_base_url)),
            llm_model=str(raw.get("llm_model", defaults.llm_model)),
            llm_api_key=str(raw.get("llm_api_key", defaults.llm_api_key)),
            llm_key_revision=str(raw.get("llm_key_revision", "")),
            llm_structured=raw.get("llm_structured") is True,
            bilibili_cookie_path=str(raw.get("bilibili_cookie_path", defaults.bilibili_cookie_path)),
            bilibili_cookie_text=str(raw.get("bilibili_cookie_text", defaults.bilibili_cookie_text)),
            whisper_model_size=str(raw.get("whisper_model_size", defaults.whisper_model_size)),
            whisper_device=str(raw.get("whisper_device", defaults.whisper_device)),
            hf_endpoint=str(raw.get("hf_endpoint", defaults.hf_endpoint)),
            whisper_model_path=str(raw.get("whisper_model_path", defaults.whisper_model_path)),
            request_delay_sec=float(raw.get("request_delay_sec", defaults.request_delay_sec)),
        )

    @contextmanager
    def model_call(self, model: str, purpose: str, course_id: int | None = None) -> Iterator[None]:
        """记录每次对话调用及结果校验，不保存请求、响应、接口地址或原始异常。"""
        with self.session() as conn:
            call_id = conn.execute(
                """INSERT INTO model_calls (course_id, purpose, model, started_at, status)
                   VALUES (?, ?, ?, ?, 'running')""",
                (course_id, purpose, model, utc_now_iso()),
            ).lastrowid
        started = time.perf_counter()
        status = "failed"
        try:
            yield
            status = "success"
        finally:
            duration = round((time.perf_counter() - started) * 1000)
            with self.session() as conn:
                conn.execute(
                    "UPDATE model_calls SET status = ?, duration_ms = ? WHERE id = ?",
                    (status, duration, call_id),
                )
                conn.execute("DELETE FROM model_calls WHERE id <= (SELECT MAX(id) - 100 FROM model_calls)")

    def recent_model_calls(self) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute(
                """SELECT m.*, c.bvid FROM model_calls m LEFT JOIN courses c ON c.id = m.course_id
                   ORDER BY m.id DESC LIMIT 20"""
            ).fetchall()
        return [dict(row) for row in rows]

    def pin_model(self, settings: AppSettings) -> None:
        if settings.provider_mode not in API_PROTOCOLS:
            raise ValueError("请先保存并启用要收藏的 API 模型。")
        with self.session() as conn:
            conn.execute(
                """INSERT INTO model_profiles
                   (provider_mode, llm_base_url, llm_model, llm_structured, llm_api_key, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(provider_mode, llm_base_url, llm_model) DO UPDATE SET
                   llm_structured=excluded.llm_structured, llm_api_key=excluded.llm_api_key,
                   updated_at=excluded.updated_at""",
                (settings.provider_mode, settings.llm_base_url, settings.llm_model, settings.llm_structured,
                 settings.llm_api_key, utc_now_iso()),
            )

    def public_profiles(self) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute(
                """SELECT id, provider_mode, llm_base_url, llm_model, llm_structured FROM model_profiles
                   ORDER BY updated_at DESC, id DESC"""
            ).fetchall()
        return [dict(row) for row in rows]

    def load_profile(self, profile_id: int) -> dict[str, Any] | None:
        with self.session() as conn:
            row = conn.execute(
                """SELECT provider_mode, llm_base_url, llm_model, llm_structured, llm_api_key
                   FROM model_profiles WHERE id=?""", (profile_id,),
            ).fetchone()
        return dict(row) if row else None

    def unpin_model(self, profile_id: int) -> None:
        with self.session() as conn:
            conn.execute("DELETE FROM model_profiles WHERE id=?", (profile_id,))

    def save_settings(self, updates: dict[str, Any]) -> AppSettings:
        if updates.get("provider_mode") in API_PROTOCOLS:
            updates = {**updates, "llm_last_protocol": updates["provider_mode"]}
        # 密钥首尾相同也能识别另一个窗口的切换，无需把密钥散列暴露给前端。
        if updates.get("llm_api_key") is not None and updates["llm_api_key"] != self.load_settings().llm_api_key:
            updates = {**updates, "llm_key_revision": secrets.token_hex(12)}
        allowed_keys = {
            "provider_mode",
            "llm_last_protocol",
            "llm_key_revision",
            "llm_base_url",
            "llm_model",
            "llm_api_key",
            "llm_structured",
            "bilibili_cookie_path",
            "bilibili_cookie_text",
            "whisper_model_size",
            "whisper_device",
            "hf_endpoint",
            "whisper_model_path",
            "request_delay_sec",
        }
        now = utc_now_iso()
        with self.session() as conn:
            for k, v in updates.items():
                if k not in allowed_keys or v is None:
                    continue
                conn.execute(
                    """
                    INSERT INTO settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (k, json.dumps(v, ensure_ascii=False), now),
                )
        return self.load_settings()
