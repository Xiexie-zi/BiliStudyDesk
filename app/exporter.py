from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from app.config import AppPaths, DEMO_BVID, redact_secrets
from app.db import Database, utc_now_iso


class ExportSafetyError(ValueError):
    """导出包包含未审核内容或敏感信息。"""


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest().upper()


def _format_card_markdown(version_row: Any) -> str:
    snap = json.loads(version_row["snapshot_json"] or "{}")
    bvid = version_row["bvid"]
    title = snap.get("title") or bvid
    author = snap.get("author") or "未知作者"
    source_url = f"https://www.bilibili.com/video/{bvid}"
    coverage = version_row["coverage_scope"] or snap.get("coverage_scope") or "已审核分集"
    approved_date = snap.get("approved_date") or str(version_row["approved_at"])[:10]
    version_no = version_row["version_no"]

    source_header = f"> 来源课程：{title} | 原视频：{source_url}"

    summary = snap.get("summary") or "暂无概述。"
    target_audience = snap.get("target_audience") or "未指定"
    reason = snap.get("recommendation_reason") or ""
    prereqs = snap.get("prerequisites") or []
    questions = snap.get("answerable_questions") or []
    concepts = snap.get("concepts") or []
    chapters = snap.get("recommended_chapters") or []
    if not chapters and "content" not in snap.get("skill_versions", {}):
        # 默认仅运行概述和初评时，也把已审的分集时间点带入检索库。
        refs = snap.get("evidence_refs") or snap.get("quality_assessment", {}).get("evidence") or []
        chapters = [
            {**ref, "title": f"P{ref['page']} 参考片段", "summary": ref.get("note") or ref.get("claim", "")}
            for ref in refs if isinstance(ref, dict) and ref.get("page")
        ]
    limitations = snap.get("limitations") or []

    lines: list[str] = [
        f"# {title}",
        "",
        f"- **BV号**：`{bvid}`",
        f"- **作者**：{author}",
        f"- **原视频链接**：{source_url}",
        f"- **已审分集与覆盖范围**：{coverage}",
        f"- **审核版本**：v{version_no}",
        f"- **审核日期**：{approved_date}",
        "",
        "## 课程概述与适用人群",
        source_header,
        "",
        f"**概述**：{summary}",
        "",
        f"**适用人群**：{target_audience}",
    ]
    if reason:
        lines.extend(["", f"**推荐理由**：{reason}"])

    lines.extend(["", "## 先修要求与核心知识点", source_header, ""])
    if prereqs:
        lines.append("**先修要求：**")
        for p in prereqs:
            lines.append(f"- {p}")
        lines.append("")
    if concepts:
        lines.append("**核心知识点：**")
        for c in concepts:
            lines.append(f"- {c}")

    lines.extend(["", "## 本课能回答的问题", source_header, ""])
    if questions:
        for q in questions:
            lines.append(f"- {q}")
    else:
        lines.append("- 待补充具体问答场景。")

    lines.extend(["", "## 推荐章节与时间点", source_header, ""])
    if chapters:
        for ch in chapters:
            if isinstance(ch, dict):
                ch_title = ch.get("title") or "章节"
                ts = ch.get("timestamp") or "00:00"
                url = ch.get("url") or source_url
                if url != source_url and not re.fullmatch(re.escape(source_url) + r"\?p=\d+&t=\d+", str(url)):
                    raise ExportSafetyError("推荐章节包含非本课程的跳转地址，请检查后重新审核。")
                ch_sum = ch.get("summary") or ""
                lines.append(f"- **{ch_title}**（`{ts}`）[跳转原片]({url})：{ch_sum}")
            else:
                lines.append(f"- {ch}")
    else:
        lines.append(f"- 可从 [课程原片]({source_url}) 已审分集开始观看。")

    lines.extend(["", "## 局限与适用边界", source_header, ""])
    if limitations:
        for lim in limitations:
            lines.append(f"- {lim}")
    else:
        lines.append("- 仅对已审分集负责，完整课程细节请结合原视频确认。")

    lines.append("")
    return "\n".join(lines).replace("\r\n", "\n").replace("\r", "\n")


def _assert_safe_export_content(
    markdown_text: str,
    internal_notes: str,
    forbidden_secrets: list[str],
) -> None:
    if internal_notes and internal_notes.strip() and internal_notes.strip() in markdown_text:
        raise ExportSafetyError("导出门禁拦截：导出内容不得包含内部评语。")
    for sec in forbidden_secrets:
        s = (sec or "").strip()
        if len(s) >= 6 and s in markdown_text:
            raise ExportSafetyError("导出门禁拦截：导出内容不得包含本地凭据或 API Key。")
    if re.search(r"(?i)\b(?:SESSDATA|bili_jct|DedeUserID(?:__ckMd5)?|ac_time_value)\s*=|\bsk-[A-Za-z0-9_\-]{12,}\b", markdown_text):
        raise ExportSafetyError("导出门禁拦截：检测到凭据片段。")


def _previous_files(target: Path) -> dict[Path, str]:
    """仅信任旧清单中的 BV 号和哈希。清单里的绝对路径不能用来删除或覆盖文件。"""
    manifest = target / "manifest.json"
    if not manifest.exists():
        return {}
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(data.get("items"), list) or data.get("count") != len(data["items"]) or not data.get("exported_at"):
            raise ValueError("清单格式无效")
        previous = {}
        for item in data["items"]:
            bvid = item["bvid"]
            if not re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid):
                raise ValueError("BV 号无效")
            previous[Path("cards") / f"{bvid}.md"] = item["sha256"]
        for name in ("batch_index.md", "batch_index.json"):
            if name in data.get("index_hashes", {}):
                previous[Path(name)] = data["index_hashes"][name]
        return previous
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ExportSafetyError("目录中已有无法识别的 manifest.json，请更换导出目录。") from exc


def _publish_export(target: Path, files: dict[Path, str], stale: set[Path]) -> None:
    """先写完所有文件，最后替换清单。中途失败时还原上一次成功导出。"""
    (target / "cards").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".export-", dir=target) as tmp:
        staging = Path(tmp)
        for name, text in files.items():
            (staging / name).parent.mkdir(parents=True, exist_ok=True)
            (staging / name).write_bytes(text.encode("utf-8"))
        backups: dict[Path, Path | None] = {}
        try:
            for name in [*stale, *files]:
                dst = target / name
                if dst.exists():
                    backup = staging / f"old-{len(backups)}"
                    shutil.copyfile(dst, backup)
                else:
                    backup = None
                if name in files:
                    (staging / name).replace(dst)
                else:
                    dst.unlink(missing_ok=True)
                backups[dst] = backup
        except OSError:
            for dst, backup in reversed(backups.items()):
                if backup:
                    backup.replace(dst)
                else:
                    dst.unlink(missing_ok=True)
            raise


def export_approved_courses(
    db: Database,
    paths: AppPaths,
    course_ids: list[int] | None = None,
    output_dir: Path | str | None = None,
    batch_id: int | None = None,
) -> dict[str, Any]:
    """只导出当前认可的审核快照。显式课程列表与批次范围取交集。"""
    target_dir = Path(output_dir) if output_dir else (paths.exports_dir / "latest")
    cards_dir = target_dir / "cards"
    if cards_dir.resolve() != target_dir.resolve() / "cards":
        raise ExportSafetyError("导出包的 cards 子目录不能指向其他目录。")
    settings = db.load_settings()
    secrets_list = [settings.llm_api_key, settings.bilibili_cookie_text]
    files: dict[Path, str] = {}
    exported_items = []
    exported_bvids = []

    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        batch_index_info = None
        if batch_id is not None:
            index_files, batch_index_info = _render_batch_index(db, batch_id, target_dir)
            files.update(index_files)

        previous = _previous_files(target_dir)
        for name in files:
            if name not in previous and (target_dir / name).exists():
                raise ExportSafetyError(f"导出目录中已有同名批次索引，请先备份或另选目录：{name}")
        for name, digest in previous.items():
            file = target_dir / name
            if file.exists() and _sha256_text(file.read_text(encoding="utf-8")) != digest:
                raise ExportSafetyError(f"上次导出后文件已被手工修改，请先备份或另选导出目录：{name}")

        query = """
            SELECT c.id, c.bvid, cc.internal_notes, rv.snapshot_json, rv.version_no, rv.coverage_scope, rv.approved_at
            FROM courses c
            JOIN course_cards cc ON c.id = cc.course_id
            JOIN review_versions rv ON rv.id = cc.approved_version_id AND rv.course_id = c.id
            WHERE cc.review_status = 'approved'
        """
        params: list[int] = []
        if course_ids is not None:
            query += " AND c.id IN (" + ",".join("?" for _ in course_ids) + ")" if course_ids else " AND 0"
            params.extend(course_ids)
        if batch_id is not None:
            query += " AND EXISTS (SELECT 1 FROM batch_items bi WHERE bi.batch_id = ? AND bi.course_id = c.id)"
            params.append(batch_id)
        for row in conn.execute(query + " ORDER BY c.id ASC", params):
            bvid = row["bvid"]
            if bvid == DEMO_BVID:
                continue
            snap = json.loads(row["snapshot_json"])
            if not re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid or "") or snap.get("bvid") != bvid:
                raise ExportSafetyError("课程 BV 号与审核版本不一致，请重新分析和审核。")
            name = Path("cards") / f"{bvid}.md"
            if name in files:
                raise ExportSafetyError("两门课程的 BV 号在当前文件系统上发生冲突。")
            md_text = _format_card_markdown(row)
            _assert_safe_export_content(md_text, row["internal_notes"] or "", secrets_list)
            files[name] = md_text
            new_sha = _sha256_text(md_text)
            action = "created"
            if (target_dir / name).exists():
                if name not in previous:
                    raise ExportSafetyError(f"目标文件不在旧导出清单中，已保留原文件：{name}")
                action = "unchanged" if previous[name] == new_sha else "updated"
            exported_bvids.append(bvid)
            exported_items.append({
                "course_id": row["id"],
                "bvid": bvid,
                "title": snap.get("title") or bvid,
                "version_no": row["version_no"],
                "coverage_scope": row["coverage_scope"],
                "file": str(target_dir / name),
                "sha256": new_sha,
                "action": action,
            })

        manifest = {
            "exported_at": utc_now_iso(),
            "count": len(exported_items),
            "items": exported_items,
            "index_hashes": {name.name: _sha256_text(value) for name, value in files.items() if name.parent == Path(".")},
        }
        files[Path("manifest.json")] = json.dumps(manifest, ensure_ascii=False, indent=2)
        _assert_safe_export_content(files[Path("manifest.json")], "", secrets_list)

        conn.execute(
            """
            INSERT INTO exports (export_dir, exported_bvids_json, batch_id, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (str(target_dir), json.dumps(exported_bvids), batch_id, manifest["exported_at"]),
        )
        _publish_export(target_dir, files, set(previous) - files.keys())

    return {
        "export_dir": str(target_dir),
        "count": len(exported_items),
        "exported_bvids": exported_bvids,
        "items": exported_items,
        "batch_index": batch_index_info,
    }


def build_batch_index_data(db: Database, batch_id: int) -> dict[str, Any]:
    settings = db.load_settings()
    secrets = [settings.llm_api_key, settings.bilibili_cookie_text]
    with db.session() as conn:
        batch = conn.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch:
            raise ValueError(f"批次不存在: {batch_id}")
        rows = conn.execute(
            """
            SELECT bi.*, c.title AS course_title, e.title AS episode_title,
                   cc.review_status
            FROM batch_items bi
            JOIN courses c ON bi.course_id = c.id
            JOIN episodes e ON bi.episode_id = e.id
            LEFT JOIN course_cards cc ON bi.course_id = cc.course_id
            WHERE bi.batch_id = ?
            ORDER BY bi.id ASC
            """,
            (batch_id,),
        ).fetchall()

    buckets: dict[str, list[dict[str, Any]]] = {
        "completed": [],
        "in_progress": [],
        "no_subtitle": [],
        "cancelled": [],
        "pending_analysis": [],
        "needs_login": [],
        "failed": [],
        "paused_rate_limit": [],
        "pending_review": [],
    }
    seen_pending_courses: set[int] = set()
    awaiting = {r["course_id"] for r in rows if r["status"] == "awaiting_analysis"}
    for r in rows:
        item = {
            "item_id": r["id"],
            "course_id": r["course_id"],
            "bvid": r["bvid"],
            "page": r["page"],
            "course_title": redact_secrets(r["course_title"], secrets),
            "episode_title": redact_secrets(r["episode_title"], secrets),
            "status": r["status"],
            "error_code": redact_secrets(r["error_code"], secrets),
            "error_msg": redact_secrets(r["error_msg"], secrets),
            "review_status": r["review_status"] or "pending",
        }
        st = r["status"]
        if st in {"done", "awaiting_analysis"}:
            if st == "done":
                buckets["completed"].append(item)
                if r["course_id"] in awaiting:
                    continue  # 同课仍有待分析分集，不能用旧稿标为待审。
            pending_analysis = st == "awaiting_analysis" or not r["review_status"]
            if (pending_analysis or r["review_status"] == "pending") and r["course_id"] not in seen_pending_courses:
                seen_pending_courses.add(r["course_id"])
                buckets["pending_analysis" if pending_analysis else "pending_review"].append(item)
        elif st in {"needs_login", "paused_rate_limit", "no_subtitle", "cancelled", "failed"}:
            buckets[st].append(item)
        else:
            buckets["in_progress"].append(item)

    return {
        "batch_id": batch_id,
        "name": redact_secrets(batch["name"], secrets),
        "status": batch["status"],
        "remote_paused": bool(batch["remote_paused"]),
        "pause_reason": redact_secrets(batch["pause_reason"], secrets),
        "buckets": buckets,
    }


def _render_batch_index(
    db: Database, batch_id: int, out_dir: Path
) -> tuple[dict[Path, str], dict[str, Any]]:
    data = build_batch_index_data(db, batch_id)

    lines = [
        f"# 批次索引：{data['name']} (#{batch_id})",
        "",
        f"- 状态：`{data['status']}`",
        f"- 站点暂停：`{'是' if data['remote_paused'] else '否'}` {data['pause_reason']}",
        "",
    ]
    labels = [
        ("completed", "已完成本批所选任务"),
        ("in_progress", "等待或处理中"),
        ("pending_analysis", "待分析课程"),
        ("pending_review", "待人工审阅课程"),
        ("needs_login", "待补充登录态"),
        ("no_subtitle", "待转写或导入字幕"),
        ("cancelled", "已取消"),
        ("paused_rate_limit", "因风控暂停"),
        ("failed", "失败待重试"),
    ]
    for key, title in labels:
        items = data["buckets"][key]
        lines.append(f"## {title}（{len(items)}）")
        if not items:
            lines.append("- 无")
        else:
            for it in items:
                err = f" | {it['error_code']}: {it['error_msg']}" if it["error_msg"] else ""
                lines.append(f"- `{it['bvid']}` P{it['page']} {it['course_title']} / {it['episode_title']}{err}")
        lines.append("")

    files = {
        Path("batch_index.md"): "\n".join(lines).replace("\r\n", "\n").replace("\r", "\n"),
        Path("batch_index.json"): json.dumps(data, ensure_ascii=False, indent=2),
    }
    return files, {
        "md_path": str(out_dir / "batch_index.md"),
        "json_path": str(out_dir / "batch_index.json"),
        "summary": {k: len(v) for k, v in data["buckets"].items()},
    }


def export_batch_index(db: Database, batch_id: int, output_dir: Path | str) -> dict[str, Any]:
    out_dir = Path(output_dir)
    files, info = _render_batch_index(db, batch_id, out_dir)
    _publish_export(out_dir, files, set())
    return info
