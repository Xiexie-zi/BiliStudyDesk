from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from app.batch_runner import BatchSelectionItem, add_to_inbox, create_batch
from app.config import AppPaths
from app.db import Database, utc_now_iso
from app.exporter import ExportSafetyError, export_approved_courses
from app.rag_verifier import IsolatedTestRag
from app.review_service import update_human_review
from app.skills import run_course_skills
from app.transcriber import save_transcript_file


def _seed_course(db: Database, paths: AppPaths, bvid: str, title: str, text: str) -> int:
    cid = add_to_inbox(db, bvid)["course"]["id"]
    tpath = save_transcript_file(
        paths.transcripts_dir,
        bvid,
        1,
        [{"id": 1, "start": 10.0, "end": 25.0, "text": text}, {"id": 2, "start": 30.0, "end": 45.0, "text": text}, {"id": 3, "start": 50.0, "end": 65.0, "text": text}],
    )
    with db.session() as conn:
        conn.execute("UPDATE courses SET title = ?, author = '测试UP', total_episodes = 1 WHERE id = ?", (title, cid))
        conn.execute(
            "INSERT INTO episodes (course_id, bvid, page, title, duration_sec, transcript_path, updated_at) VALUES (?, ?, 1, 'P1', 120, ?, ?)",
            (cid, bvid, str(tpath), utc_now_iso()),
        )
    run_course_skills(db, cid, skill_keys=["overview", "content", "knowledge", "quality"])
    return cid


def test_export_excludes_unapproved_internal_notes_and_secrets(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    db.save_settings({"llm_api_key": "sk-secret-key-999999", "bilibili_cookie_text": "SESSDATA=secret_sess_xyz;"})

    c_ok = _seed_course(db, paths, "BV1ExpOk0001", "已认可课", "FastAPI Depends 依赖注入讲解。")
    c_hold = _seed_course(db, paths, "BV1ExpHold02", "暂存课", "Docker 网络桥接。")
    c_rej = _seed_course(db, paths, "BV1ExpRej003", "不收录课", "无关内容。")
    _c_pend = _seed_course(db, paths, "BV1ExpPend04", "待审课", "尚未审核。")

    update_human_review(
        db,
        c_ok,
        human_fields={"target_audience": "后端新手", "recommendation_reason": "讲解清楚"},
        internal_notes="INTERNAL_SECRET_NOTE_DO_NOT_EXPORT",
        review_status="approved",
    )
    update_human_review(db, c_hold, human_fields={}, internal_notes="hold note", review_status="hold")
    update_human_review(db, c_rej, human_fields={}, internal_notes="rej note", review_status="rejected")

    res = export_approved_courses(db, paths)
    assert res["exported_bvids"] == ["BV1ExpOk0001"]

    md_file = Path(res["export_dir"]) / "cards" / "BV1ExpOk0001.md"
    content = md_file.read_text(encoding="utf-8")
    assert "INTERNAL_SECRET_NOTE_DO_NOT_EXPORT" not in content
    assert "sk-secret-key-999999" not in content
    assert "secret_sess_xyz" not in content
    assert "> 来源课程：已认可课 | 原视频：https://www.bilibili.com/video/BV1ExpOk0001" in content

    # 再次导出时识别更新
    assert res["items"][0]["action"] == "created"
    update_human_review(
        db,
        c_ok,
        human_fields={"recommendation_reason": "更新后的推荐理由"},
        review_status="approved",
    )
    res2 = export_approved_courses(db, paths)
    assert res2["items"][0]["action"] == "updated"

    # 验证技术示例里的 Authorization: Bearer 教学文案不会被误拦截，而真实凭据和内部评语会被拦截
    c_teach = _seed_course(
        db,
        paths,
        "BV1TeachAuth",
        "API 鉴权教学课",
        "课程讲解在请求头传递 Authorization Bearer token 示例。",
    )
    update_human_review(
        db,
        c_teach,
        human_fields={"recommendation_reason": "演示 Authorization: Bearer demo_placeholder 示例写法"},
        internal_notes="内部评语_不应泄露",
        review_status="approved",
    )
    res3 = export_approved_courses(db, paths)
    assert "BV1TeachAuth" in res3["exported_bvids"]


def _approved_pair(tmp_path: Path):
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    a = _seed_course(db, paths, "BV1ExpOk0001", "FastAPI 教程", "FastAPI 路由依赖注入示例。")
    b = _seed_course(db, paths, "BV1ExpHold02", "Git 协作", "Git checkout 分支协作。")
    for cid in (a, b):
        update_human_review(db, cid, {}, review_status="approved")
    return db, paths, a, b


def test_reexport_replaces_only_managed_cards_and_honors_empty_selection(tmp_path: Path) -> None:
    db, paths, a, b = _approved_pair(tmp_path)
    first = export_approved_courses(db, paths)
    cards = Path(first["export_dir"]) / "cards"
    foreign = cards / "user-notes.md"
    foreign.write_text("# 私人记录\n## 备忘\nGit 私人记录", encoding="utf-8")
    for item in first["items"]:
        assert item["sha256"] == hashlib.sha256(Path(item["file"]).read_bytes()).hexdigest().upper()

    update_human_review(db, b, {}, review_status="hold")
    with db.session() as conn:
        conn.execute("UPDATE courses SET title = '尚未审核的新标题' WHERE id = ?", (a,))
    second = export_approved_courses(db, paths)
    assert second["exported_bvids"] == ["BV1ExpOk0001"]
    assert second["items"][0]["title"] == "FastAPI 教程"
    assert second["items"][0]["action"] == "unchanged"
    assert not (cards / "BV1ExpHold02.md").exists()
    rag = IsolatedTestRag()
    assert rag.ingest_directory(cards) == 5
    result = rag.query("FastAPI 路由依赖注入示例")
    assert result["hits"][0]["jump_links"][0].endswith("?p=1&t=10")
    assert export_approved_courses(db, paths, course_ids=[])["count"] == 0
    assert list(cards.iterdir()) == [foreign]
    assert rag.ingest_directory(cards) == 0


def test_batch_scoping_redacted_index_and_invalid_batch_no_damage(tmp_path: Path) -> None:
    db, paths, a, b = _approved_pair(tmp_path)
    db.save_settings({"llm_api_key": "sensitive-test-key"})
    batch = create_batch(db, [BatchSelectionItem(a, [1])], name="sensitive-test-key 处理批次")
    with db.session() as conn:
        conn.execute("UPDATE batch_items SET status = 'no_subtitle', error_msg = 'SESSDATA=private_test'")
    res = export_approved_courses(db, paths, batch_id=batch["id"])
    assert res["exported_bvids"] == ["BV1ExpOk0001"]
    assert res["batch_index"]["summary"]["no_subtitle"] == 1
    target = Path(res["export_dir"])
    index = target / "batch_index.json"
    index_text = index.read_text(encoding="utf-8")
    assert "private_test" not in index_text and "sensitive-test-key" not in index_text
    with pytest.raises(ValueError, match="批次不存在"):
        export_approved_courses(db, paths, batch_id=999)
    assert json.loads((target / "manifest.json").read_text(encoding="utf-8"))["count"] == 1
    assert export_approved_courses(db, paths, course_ids=[b], batch_id=batch["id"])["count"] == 0
    export_approved_courses(db, paths)
    assert not index.exists() and not (target / "batch_index.md").exists()


def test_unsafe_card_or_manually_modified_export_never_partially_published(tmp_path: Path) -> None:
    db, paths, a, b = _approved_pair(tmp_path)
    out = Path(export_approved_courses(db, paths)["export_dir"])
    first = out / "cards" / "BV1ExpOk0001.md"
    old_bytes = first.read_bytes()
    update_human_review(db, a, {"summary": "更新第一门课"}, review_status="approved")
    update_human_review(db, b, {"summary": "sessdata = demo_secret"}, review_status="approved")
    with pytest.raises(ExportSafetyError, match="凭据"):
        export_approved_courses(db, paths)
    assert first.read_bytes() == old_bytes
    first.write_text("手工修改的内容", encoding="utf-8")
    with pytest.raises(ExportSafetyError, match="手工修改"):
        export_approved_courses(db, paths, course_ids=[])
    assert first.read_text(encoding="utf-8") == "手工修改的内容"
    rag = IsolatedTestRag()
    assert rag.ingest_directory(out / "cards") == 5
    assert all(chunk.bvid == "BV1ExpHold02" for chunk in rag.chunks)


def test_publication_error_restores_previous_export(tmp_path: Path, monkeypatch) -> None:
    db, paths, a, _ = _approved_pair(tmp_path)
    out = Path(export_approved_courses(db, paths)["export_dir"])
    before = {p: p.read_bytes() for p in out.rglob("*") if p.is_file()}
    update_human_review(db, a, {"summary": "更新第一门课"}, review_status="approved")
    replace = Path.replace

    def fail_manifest_write(source, target):
        if source.name == "manifest.json" and source.parent != out:
            raise PermissionError("模拟文件占用")
        return replace(source, target)

    monkeypatch.setattr(Path, "replace", fail_manifest_write)
    with pytest.raises(PermissionError, match="模拟文件占用"):
        export_approved_courses(db, paths, course_ids=[a])
    assert {p: p.read_bytes() for p in out.rglob("*") if p.is_file()} == before
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM exports").fetchone()[0] == 1


def test_default_skills_offer_matching_episode_time_links(tmp_path: Path) -> None:
    db, paths, cid, _ = _approved_pair(tmp_path)
    path = save_transcript_file(
        paths.transcripts_dir, "BV1ExpOk0001", 2,
        [{"start": 95, "end": 100, "text": "排查数据库事务隔离级别和 SQLite 写锁争用。"}],
    )
    with db.session() as conn:
        conn.execute("UPDATE courses SET total_episodes = 2 WHERE id = ?", (cid,))
        conn.execute(
            "INSERT INTO episodes (course_id, bvid, page, transcript_path, updated_at) VALUES (?, ?, 2, ?, ?)",
            (cid, "BV1ExpOk0001", str(path), utc_now_iso()),
        )
    card = run_course_skills(db, cid)
    assert set(card["skills"]) == {"overview", "quality"}
    update_human_review(db, cid, {}, review_status="approved")
    out = Path(export_approved_courses(db, paths)["export_dir"])
    rag = IsolatedTestRag()
    rag.ingest_directory(out / "cards")
    result = rag.query("SQLite 数据库事务隔离级别怎么排查")
    assert result["hits"][0]["jump_links"][0].endswith("?p=2&t=95")
