from __future__ import annotations

import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.core.config import API_PROTOCOLS, AppSettings


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


DEFAULT_SKILLS: list[dict[str, Any]] = [
    {
        "key": "deep-study-notes",
        "name": "课程精读笔记",
        "description": "保留 [P集数 MM:SS] 锚点，梳理前置条件、核心原理、示例步骤与待核对画面。",
        "enabled_by_default": 0,
        "source": "builtin",
        "source_path": "",
        "prompt_template": (
            "你是一位严谨的课程学习笔记整理助手。输入是带 `[P集数 MM:SS]` 时间戳的课程口播字幕。\n"
            "请遵守以下要求，输出结构清晰的 Markdown 学习笔记：\n"
            "1. 仅依据字幕原文整理，不编造说话人未提到的命令、结论或屏幕细节；明显同音误识别可结合上下文修正并标注存疑。\n"
            "2. 在每条核心结论、步骤、例子或踩坑提示后保留对应 `[P集数 MM:SS]` 时间戳，方便学习者回到原片核对。\n"
            "3. 去除口头禅、寒暄与无意义重复，按以下结构组织：\n"
            "   - **核心主题与适用前置**\n"
            "   - **核心概念与原理拆解**（含 `[P集数 MM:SS]`）\n"
            "   - **实操步骤 / 案例要点**（含 `[P集数 MM:SS]`）\n"
            "   - **常见踩坑与适用边界**\n"
            "   - **需回看原片核对的画面/代码点**（如有“看屏幕/这段代码”等表述）"
        ),
    },
    {
        "key": "qa-flashcards",
        "name": "复习问答与自测",
        "description": "将课程字幕提炼为 Q&A 复习题、易混点辨析与自测清单，附带时间戳锚点。",
        "enabled_by_default": 0,
        "source": "builtin",
        "source_path": "",
        "prompt_template": (
            "你是一位帮助学习者做间隔复习与自测的助教。输入是带 `[P集数 MM:SS]` 时间戳的课程字幕。\n"
            "请输出一份可用来直接刷题/复习的 Markdown 资料：\n"
            "1. **核心概念快问快答（Q&A）**：提炼 5–12 个最关键的问题与简明答案，每个答案末尾标注依据的 `[P集数 MM:SS]`。\n"
            "2. **高频易混点对比**：列出课程中容易混淆的概念、步骤或错误前提，说明差异。\n"
            "3. **学完自测检查表**：3–6 条能验证自己是否真正掌握的实操/思考题（不直接附答案，仅标注参考回看时间戳）。\n"
            "只依据给定字幕，不要编造未讲过的知识点。"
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
    selected_skills_json TEXT NOT NULL DEFAULT '[]',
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
    source TEXT NOT NULL DEFAULT 'custom',
    source_path TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS skill_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    skill_key TEXT NOT NULL,
    skill_name TEXT NOT NULL,
    skill_version INTEGER NOT NULL DEFAULT 1,
    pages_json TEXT NOT NULL DEFAULT '[]',
    coverage_scope TEXT NOT NULL DEFAULT '',
    user_context TEXT NOT NULL DEFAULT '',
    provider_used TEXT NOT NULL DEFAULT '',
    model_name TEXT NOT NULL DEFAULT '',
    request_count INTEGER NOT NULL DEFAULT 1,
    output_markdown TEXT NOT NULL,
    created_at TEXT NOT NULL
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

CREATE INDEX IF NOT EXISTS idx_batch_items_episode ON batch_items(episode_id);
CREATE INDEX IF NOT EXISTS idx_batch_items_course ON batch_items(course_id);
CREATE INDEX IF NOT EXISTS idx_skill_reports_course ON skill_reports(course_id, id);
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
            "batches": [
                ("auto_transcribe_if_no_sub", "INTEGER NOT NULL DEFAULT 0"),
            ],
            "batch_items": [
                ("stage", "TEXT NOT NULL DEFAULT ''"),
                ("progress_pct", "INTEGER NOT NULL DEFAULT 0"),
                ("stage_detail", "TEXT NOT NULL DEFAULT ''"),
                ("force_transcribe", "INTEGER NOT NULL DEFAULT 0"),
            ],
            "skills": [
                ("source", "TEXT NOT NULL DEFAULT 'custom'"),
                ("source_path", "TEXT NOT NULL DEFAULT ''"),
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
        # 清理老库里未改动过的旧版 JSON 强校验默认 Skill；用户手动改过的（version > 1）完整保留。
        conn.execute(
            """
            DELETE FROM skills
            WHERE key IN ('overview', 'content', 'knowledge', 'quality')
              AND version = 1
              AND source = 'custom'
              AND (
                  prompt_template LIKE '%输出 JSON%'
                  OR prompt_template LIKE '%structure_assessment%'
                  OR prompt_template LIKE '%evidence_refs%'
              )
            """
        )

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
                    (key, name, description, prompt_template, enabled_by_default, source, source_path, version, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        sk["key"],
                        sk["name"],
                        sk["description"],
                        sk["prompt_template"],
                        sk["enabled_by_default"],
                        sk["source"],
                        sk["source_path"],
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
