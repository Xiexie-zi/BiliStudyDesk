from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import AppPaths
from app.core.db import Database, utc_now_iso
from app.core.transcriber import save_transcript_file
from app.main import create_app
from app.services.batch_runner import add_to_inbox
from app.services.skill_runner import (
    create_skill,
    list_skills,
    load_repo_skills,
    parse_skill_markdown,
    run_skill_markdown,
    sync_repo_skills,
    update_skill_definition,
)


def _setup_course_with_episodes(tmp_path: Path, pages_texts: dict[int, list[dict]]) -> tuple[Database, int]:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    sync_repo_skills(db)
    cid = add_to_inbox(db, "BV1SkillTst1")["course"]["id"]
    with db.session() as conn:
        conn.execute("UPDATE courses SET title = 'FastAPI 实战课', total_episodes = 10 WHERE id = ?", (cid,))
        for p, segs in pages_texts.items():
            tpath = save_transcript_file(paths.transcripts_dir, "BV1SkillTst1", p, segs)
            conn.execute(
                "INSERT INTO episodes (course_id, bvid, page, title, duration_sec, transcript_path, updated_at) VALUES (?, 'BV1SkillTst1', ?, ?, 180, ?, ?)",
                (cid, p, f"第 {p} 集", str(tpath), utc_now_iso()),
            )
    return db, cid


def test_repo_skill_and_rubric_autoload_and_frontmatter_parsing(tmp_path: Path) -> None:
    repo_skills = load_repo_skills()
    keys = {s["key"]: s for s in repo_skills}
    assert "course-quality-evaluator" in keys
    cqe = keys["course-quality-evaluator"]
    assert cqe["source"] == "repo"
    assert "Quality Matters" in cqe["prompt_template"]
    assert "附加参考资料：references/rubric.md" in cqe["prompt_template"]

    parsed = parse_skill_markdown(
        "---\nname: my-custom-skill\ndescription: >-\n  第一行说明\n  第二行说明\n---\n\n# 我的自定义技能\n\n输出 Markdown。",
    )
    assert parsed["key"] == "my-custom-skill"
    assert parsed["name"] == "我的自定义技能"
    assert "第一行说明 第二行说明" in parsed["description"]
    assert "输出 Markdown。" in parsed["prompt_template"]


def test_freeform_markdown_skill_never_requires_structure_assessment_and_supports_editing(tmp_path: Path, monkeypatch) -> None:
    db, cid = _setup_course_with_episodes(
        tmp_path,
        {
            1: [{"id": 1, "start": 12.0, "end": 25.0, "text": "今天讲 FastAPI 路由与 Pydantic 校验。"}],
            3: [{"id": 1, "start": 45.0, "end": 60.0, "text": "这里演示 Depends 依赖注入的用法。"}],
        },
    )
    db.save_settings({
        "provider_mode": "openai_compatible",
        "llm_base_url": "https://api.example.invalid/v1",
        "llm_model": "demo-model",
        "llm_api_key": "secret-token-999",
    })

    # 用户把任何预设或自定义 Skill 改写成纯文字 Markdown 指令，绝不应报缺少 structure_assessment
    updated = update_skill_definition(db, "course-quality-evaluator", "请直接用 Markdown 评价这门课，不要输出 JSON。")
    assert updated["version"] == 2

    captured: list[list[dict[str, str]]] = []

    def fake_chat(settings, messages):
        captured.append(messages)
        return "# 自由格式 Markdown 报告\n\n- [P3 00:45] Depends 讲解到位。\n- secret-token-999"

    monkeypatch.setattr("app.services.skill_runner.chat_completion", fake_chat)

    # 只分析 P3，附带用户背景说明
    report = run_skill_markdown(
        db, cid, "course-quality-evaluator", pages=[3], user_context="我有 Python 基础 secret-token-999"
    )
    assert len(captured) == 1
    assert "P3 00:45" in captured[0][1]["content"]
    assert "P1 00:12" not in captured[0][1]["content"]
    assert "secret-token-999" not in captured[0][1]["content"]
    assert "自由格式 Markdown 报告" in report["output_markdown"]
    assert "secret-token-999" not in report["output_markdown"]
    assert report["pages"] == [3]
    assert "P3" in report["coverage_scope"]


def test_long_transcript_triggers_map_reduce_chunking(tmp_path: Path, monkeypatch) -> None:
    segs = [{"id": i, "start": i * 10.0, "end": i * 10.0 + 5.0, "text": f"第{i}段：" + ("知识内容" * 160)} for i in range(1, 55)]
    db, cid = _setup_course_with_episodes(tmp_path, {1: segs})
    db.save_settings({
        "provider_mode": "openai_compatible",
        "llm_base_url": "https://api.example.invalid/v1",
        "llm_model": "demo-model",
        "llm_api_key": "k-123456",
    })
    calls: list[str] = []

    def fake_chat(settings, messages):
        calls.append(messages[0]["content"])
        if "分段" in messages[0]["content"] or "阶段性笔记" in messages[0]["content"]:
            return "- [P1 00:10] 分段提炼摘要"
        return "## 最终汇总评估\n\n- [P1 00:10] 结构完整，得分 88/100"

    monkeypatch.setattr("app.services.skill_runner.chat_completion", fake_chat)
    report = run_skill_markdown(db, cid, "deep-study-notes")
    assert len(calls) >= 3  # 至少 2 个分段提取 + 1 次汇总
    assert report["request_count"] == len(calls)
    assert "最终汇总评估" in report["output_markdown"]


def test_skill_api_import_crud_reset_and_reports(tmp_path: Path, monkeypatch) -> None:
    with TestClient(create_app(tmp_path, auto_recover=False), base_url="http://127.0.0.1") as client:
        skills = client.get("/api/skills").json()["skills"]
        assert any(s["key"] == "course-quality-evaluator" and s["source"] == "repo" for s in skills)

        # 多文件导入新建 Skill（SKILL.md + references.md）
        imp = client.post(
            "/api/skills/import",
            files=[
                ("files", ("SKILL.md", "---\nname: interview-drill\ndescription: 面试突击\n---\n# 面试刷题\n提取面试题。".encode("utf-8"))),
                ("files", ("rubric.md", "## 评分标准\n优先考察原理题。".encode("utf-8"))),
            ],
        )
        assert imp.status_code == 200
        created = imp.json()["skill"]
        assert imp.json()["mode"] == "created"
        assert created["key"] == "interview-drill"
        assert created["source"] == "custom"
        assert "附加参考资料：rubric.md" in created["prompt_template"]

        # 导入单文件覆盖已有 Skill
        over = client.post(
            "/api/skills/import",
            data={"target_key": created["key"]},
            files=[("files", ("custom.txt", "新的纯文本提示词内容".encode("utf-8")))],
        )
        assert over.status_code == 200
        assert over.json()["mode"] == "updated"
        assert over.json()["skill"]["version"] == 2
        assert over.json()["skill"]["prompt_template"] == "新的纯文本提示词内容"

        # 非法扩展名 / 空内容 / 非 UTF-8 拒绝
        assert client.post("/api/skills/import", files=[("files", ("bad.exe", b"abc"))]).status_code == 400
        assert client.post("/api/skills/import", files=[("files", ("empty.md", b"   "))]).status_code == 400
        assert client.post("/api/skills/import", files=[("files", ("gbk.txt", "中文".encode("gbk")))]).status_code == 400

        # 仓库内置不可删除，但可编辑后恢复预设
        assert client.delete("/api/skills/course-quality-evaluator").status_code == 400
        client.put("/api/skills/course-quality-evaluator", json={"prompt_template": "临时改写"}).raise_for_status()
        reset = client.post("/api/skills/course-quality-evaluator/reset")
        assert reset.status_code == 200 and reset.json()["skill"]["version"] == 1
        assert "Quality Matters" in reset.json()["skill"]["prompt_template"]

        # 自定义 Skill 可以删除
        assert client.delete(f"/api/skills/{created['key']}").status_code == 200

        # 仅字幕模式下运行 Skill 给出明确提示；配置 API 后可运行并生成/删除历史报告
        cid = client.post("/api/courses/inbox", json={"raw_text": "BV1SkillApi1"}).json()["added_or_matched"][0]["course"]["id"]
        bid = client.post("/api/batches", json={"selections": [{"course_id": cid, "pages": [1]}]}).json()["batch"]["id"]
        ep_id = client.get(f"/api/batches/{bid}").json()["batch"]["items"][0]["episode_id"]
        client.post(f"/api/episodes/{ep_id}/import-subtitle", data={"subtitle_text": "[00:08] Python 装饰器本质是高阶函数"}).raise_for_status()

        assert client.post(f"/api/courses/{cid}/run-skill", json={"skill_key": "deep-study-notes"}).status_code == 400
        client.put(
            "/api/settings",
            json={"provider_mode": "ollama", "llm_base_url": "http://127.0.0.1:11434", "llm_model": "qwen2.5"},
        ).raise_for_status()
        monkeypatch.setattr("app.services.skill_runner.chat_completion", lambda *a, **kw: "## 精读笔记\n\n- [P1 00:08] 装饰器是高阶函数")
        rep = client.post(f"/api/courses/{cid}/run-skill", json={"skill_key": "deep-study-notes"}).raise_for_status().json()["report"]
        assert len(client.get(f"/api/courses/{cid}/skill-reports").json()["reports"]) == 1
        assert client.delete(f"/api/skill-reports/{rep['id']}").status_code == 200
        assert client.get(f"/api/courses/{cid}/skill-reports").json()["reports"] == []


def test_legacy_skills_migration_cleans_untouched_v1_and_preserves_edited_custom(tmp_path: Path) -> None:
    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE skills (
            key TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT NOT NULL,
            prompt_template TEXT NOT NULL,
            enabled_by_default INTEGER NOT NULL DEFAULT 0,
            version INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        );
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
        "INSERT INTO skills (key, name, description, prompt_template, version, updated_at) VALUES ('overview', '视频概述', '旧', '输出 JSON：{\"summary\":\"...\"}', 1, '2026-01-01')"
    )
    conn.execute(
        "INSERT INTO skills (key, name, description, prompt_template, version, updated_at) VALUES ('quality', '视频质量', '用户改过', '我的自定义质量提示词，输出 Markdown', 2, '2026-01-01')"
    )
    conn.commit()
    conn.close()

    db = Database(db_path)
    sync_repo_skills(db)
    by_key = {s["key"]: s for s in list_skills(db)}
    assert "overview" not in by_key  # 未修改的旧版 JSON 默认项已清理
    assert "quality" in by_key and by_key["quality"]["source"] == "custom"  # 用户改过的 v2 完整保留
    assert "course-quality-evaluator" in by_key
