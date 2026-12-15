from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.batch_runner import add_to_inbox
from app.config import AppPaths
from app.db import Database, utc_now_iso
from app.review_service import get_course_card, sync_course_card_from_skills, update_human_review
from app.skills import chunk_episode_segments, run_course_skills, update_skill_definition
from app.transcriber import TranscriptionCancelledError, save_transcript_file


def test_single_skill_recalc_and_preserve_human_edits_on_new_episodes(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)

    r = add_to_inbox(db, "BV1SkillTst1")
    cid = r["course"]["id"]
    p3_seg = [
        {"id": 1, "start": 15.0, "end": 30.0, "text": "看屏幕这段代码，我们演示 FastAPI 路由与 Depends 依赖注入。"},
        {"id": 2, "start": 40.0, "end": 55.0, "text": "接着配置 Pydantic 请求模型完成校验。"},
        {"id": 3, "start": 60.0, "end": 75.0, "text": "最后测试接口返回值。"},
    ]
    t3 = save_transcript_file(paths.transcripts_dir, "BV1SkillTst1", 3, p3_seg)
    with db.session() as conn:
        conn.execute("UPDATE courses SET title = 'FastAPI 专题', total_episodes = 10 WHERE id = ?", (cid,))
        conn.execute(
            "INSERT INTO episodes (course_id, bvid, page, title, duration_sec, transcript_path, updated_at) VALUES (?, 'BV1SkillTst1', 3, '依赖注入', 180, ?, ?)",
            (cid, str(t3), utc_now_iso()),
        )

    card1 = run_course_skills(db, cid, skill_keys=["overview", "quality"])
    assert "P3" in card1["coverage_scope"]
    assert "10" in card1["coverage_scope"]
    # 检查屏幕依赖标注与程序生成跳转链接
    checks = card1["generated"]["quality_assessment"]["manual_checks"]
    assert any(c.get("tag") == "需回看画面" and "p=3&t=15" in c.get("url", "") for c in checks)

    # 人工编辑并认可
    approved = update_human_review(
        db,
        cid,
        human_fields={
            "target_audience": "会写基本路由、想理解依赖注入的同学",
            "recommendation_reason": "优先看 P3 的示例",
        },
        internal_notes="内部记录：UP主语速略快，暂不对外公开",
        review_status="approved",
    )
    assert approved["review_status"] == "approved"
    assert approved["approved_version_id"] is not None
    old_ver_id = approved["approved_version_id"]

    # 修改单个 Skill（overview）并仅重算 overview
    update_skill_definition(db, "overview", "自定义概述模板：仅测试单 Skill 重算")
    card2 = run_course_skills(db, cid, skill_keys=["overview"])
    assert card2["skills"]["overview"]["skill_version"] == 2
    assert card2["skills"]["quality"]["skill_version"] == 1  # 未重算的 Skill 保持原版本

    # 补集（加入 P4）并重算：保留人工修改与内部评语，且当前状态回 pending，原已认可版本 ID 保留
    t4 = save_transcript_file(
        paths.transcripts_dir,
        "BV1SkillTst1",
        4,
        [{"id": 1, "start": 5.0, "end": 20.0, "text": "P4 讲解 SQLite 数据库事务管理。"}],
    )
    with db.session() as conn:
        conn.execute(
            "INSERT INTO episodes (course_id, bvid, page, title, duration_sec, transcript_path, updated_at) VALUES (?, 'BV1SkillTst1', 4, '数据库事务', 200, ?, ?)",
            (cid, str(t4), utc_now_iso()),
        )
    card3 = run_course_skills(db, cid, skill_keys=["overview", "quality"])
    assert "P3, P4" in card3["coverage_scope"]
    assert card3["review_status"] == "pending"
    assert card3["human"]["target_audience"] == "会写基本路由、想理解依赖注入的同学"
    assert card3["internal_notes"] == "内部记录：UP主语速略快，暂不对外公开"
    assert card3["approved_version_id"] == old_ver_id


def _course(tmp_path: Path):
    paths = AppPaths.from_root(tmp_path)
    paths.ensure_dirs()
    db = Database(paths.db_path)
    bvid = "BV1SkillTst1"
    cid = add_to_inbox(db, bvid)["course"]["id"]
    segs = [{"start": i * 5, "end": i * 5 + 3, "text": f"学习FastAPI和C++第{i}步"} for i in range(1, 7)]
    path = save_transcript_file(paths.transcripts_dir, bvid, 3, segs)
    with db.session() as conn:
        conn.executemany(
            "INSERT INTO episodes (course_id, bvid, page, transcript_path, updated_at) VALUES (?, ?, ?, ?, ?)",
            [(cid, bvid, p, str(file), utc_now_iso()) for p, file in [(3, path), (4, tmp_path / "missing.json")]],
        )
    return db, cid, path


def test_only_current_analyzed_pages_and_skill_results_can_be_approved(tmp_path: Path) -> None:
    db, cid, path = _course(tmp_path)
    with pytest.raises(ValueError, match="尚未分析"):
        sync_course_card_from_skills(db, cid, reset_to_pending=False)
    first = run_course_skills(db, cid, ["knowledge", "content"])
    assert first["analyzed_pages"] == [3]
    assert {"FastAPI", "C++"} <= set(first["generated"]["concepts"])
    update_human_review(db, cid, {"summary": "手动修改"}, review_status="approved")

    # 原指纹只检查前五段的文字，无法检测第六段时间戳改变。
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["segments"][-1]["start"] += 1
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="重新分析"):
        update_human_review(db, cid, {}, review_status="approved")
    with pytest.raises(ValueError, match="尚未分析"):
        sync_course_card_from_skills(db, cid, reset_to_pending=False)
    updated = run_course_skills(db, cid, ["overview"], reuse_existing=True)
    assert updated["review_status"] == "pending"
    assert set(updated["skills"]) == {"overview"}
    assert not updated["generated"]["recommended_chapters"]
    assert updated["merged_preview"]["summary"] == "手动修改"
    assert len(updated["versions"]) == 1


def test_review_revision_cache_and_explicit_clear(tmp_path: Path) -> None:
    db, cid, _ = _course(tmp_path)
    first = run_course_skills(db, cid, ["overview", "quality"])
    edited = update_human_review(
        db, cid, {"target_audience": "", "limitations": []}, expected_revision=first["revision"],
        review_status="approved",
    )
    assert edited["merged_preview"]["target_audience"] == ""
    assert edited["merged_preview"]["limitations"] == []
    cached = run_course_skills(db, cid, ["overview", "quality"], reuse_existing=True)
    assert cached["revision"] == edited["revision"]
    assert cached["review_status"] == "approved"
    with pytest.raises(ValueError, match="重新加载"):
        update_human_review(db, cid, {}, review_status="approved", expected_revision=first["revision"])
    cleared = update_human_review(db, cid, {"limitations": None})
    assert cleared["merged_preview"]["limitations"] == first["generated"]["limitations"]
    with pytest.raises(ValueError, match="文本列表"):
        update_human_review(db, cid, {"limitations": "错误类型"})
    assert get_course_card(db, cid)["revision"] == cleared["revision"]


def test_bad_model_evidence_rolls_back_all_skills_without_holding_writer_lock(tmp_path: Path, monkeypatch) -> None:
    db, cid, _ = _course(tmp_path)
    db.save_settings({"provider_mode": "openai_compatible", "llm_api_key": "test-key-12345"})
    responses = iter([
        {"summary": "示例", "evidence_refs": [{"page": "P3", "segment_id": "#2"}]},
        {"chapters": [{"page": "P3", "segment_id": 999}]},
    ])

    def fake_post(*args, **kwargs):
        # 同时模拟另一个页面更新设置。模型等待期间不能占用数据库写锁。
        with db.session() as conn:
            conn.execute("PRAGMA busy_timeout=50")
            conn.execute("BEGIN IMMEDIATE")
        assert "test-key-12345" not in str(kwargs["json"]["messages"])
        return httpx.Response(
            200, request=httpx.Request("POST", "https://example.invalid"),
            json={"choices": [{"message": {"content": json.dumps(next(responses))}}]},
        )

    monkeypatch.setattr("app.llm_client.httpx.post", fake_post)
    with pytest.raises(RuntimeError, match="P3#999"):
        run_course_skills(db, cid, ["overview", "content"])
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM skill_runs").fetchone()[0] == 0
    assert get_course_card(db, cid)["generated"] == {}


@pytest.mark.parametrize("action", ["cancel", "replace"])
def test_late_analysis_cannot_overwrite_card(tmp_path: Path, monkeypatch, action: str) -> None:
    db, cid, path = _course(tmp_path)
    original = run_course_skills(db, cid, ["overview"])
    cancelled = False

    def analysis(*args):
        nonlocal cancelled
        if action == "cancel":
            cancelled = True
        else:
            path.unlink()
        return {"summary": "禁止写回"}

    monkeypatch.setattr("app.skills._run_local_extractive_skill", analysis)
    with pytest.raises(TranscriptionCancelledError if action == "cancel" else ValueError):
        run_course_skills(db, cid, ["overview"], cancel_check=lambda: cancelled)
    assert get_course_card(db, cid)["revision"] == original["revision"]


def test_oversized_single_subtitle_chunk_keeps_original_evidence() -> None:
    text = "时间戳字幕" * 25
    chunks = chunk_episode_segments(3, "章节", [{"id": 9, "start": 45, "text": text}], max_chars_per_chunk=32)
    assert len(chunks) > 1
    parts = [s for chunk in chunks for s in chunk["segments"]]
    assert "".join(s["text"] for s in parts) == text
    assert all(s["line"].startswith("[P3#9 ") and len(s["line"]) <= 32 for s in parts)


def test_invalid_skill_or_unconfigured_cloud_does_not_run_a_fallback(tmp_path: Path) -> None:
    db, cid, _ = _course(tmp_path)
    for keys in ([], ["overview", "typo"]):
        with pytest.raises(ValueError, match="Skill"):
            run_course_skills(db, cid, keys)
    db.save_settings({"provider_mode": "openai_compatible"})
    with pytest.raises(ValueError, match="API Key"):
        run_course_skills(db, cid)
    assert get_course_card(db, cid)["generated"] == {}


def test_empty_legacy_subtitle_does_not_create_fake_ai_result(tmp_path, monkeypatch):
    db, cid, path = _course(tmp_path)
    db.save_settings({"provider_mode": "openai_compatible", "llm_api_key": "dummy-token"})
    path.write_text(json.dumps({"segments": [{"id": 1, "text": "  "}]}), encoding="utf-8")
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("空白字幕不应调用模型"))
    with pytest.raises(ValueError, match="字幕文件无效"):
        run_course_skills(db, cid, ["overview"])
    assert not db.recent_model_calls()
    assert not get_course_card(db, cid)["skills"]


def test_quality_keeps_assessments_from_later_chunks(tmp_path, monkeypatch):
    db, cid, path = _course(tmp_path)
    db.save_settings({"provider_mode": "openai_compatible", "llm_api_key": "dummy-token"})
    path.write_text(json.dumps({"segments": [{"id": 1, "text": "测试" * 1800}]}), encoding="utf-8")
    progress = []

    def reply(*args, **kwargs):
        index = len(progress)
        return json.dumps({"structure_assessment": f"结构{index}", "audience_fit": f"人群{index}",
                           "example_sufficiency": f"示例{index}"})

    monkeypatch.setattr("app.skills.chat_completion", reply)
    card = run_course_skills(db, cid, ["quality"], progress_callback=progress.append)
    assert len(progress) == 2 and "2/2" in progress[1]
    assert card["analysis"]["requests"] == card["skills"]["quality"]["request_count"] == 2
    quality = card["generated"]["quality_assessment"]
    assert quality["structure_assessment"] == "结构1 结构2"
    assert quality["example_sufficiency"] == "示例1 示例2"
    assert quality["audience_fit"] == "人群1 人群2"
