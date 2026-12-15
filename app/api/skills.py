"""Skill 管理（含仓库同步与 .md/.txt 导入）及通用 Markdown 分析路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from app.api.deps import WorkbenchRuntime, get_runtime
from app.core.config import redact_secrets
from app.services.skill_runner import (
    create_skill,
    delete_skill,
    delete_skill_report,
    list_skill_reports,
    list_skills,
    parse_uploaded_skill_files,
    reset_skill,
    run_skill_markdown,
    sync_repo_skills,
    update_skill_definition,
)

router = APIRouter()


class CreateSkillRequest(BaseModel):
    name: str
    description: str = ""
    prompt_template: str
    key: str | None = None


class UpdateSkillRequest(BaseModel):
    prompt_template: str
    name: str | None = None
    description: str | None = None
    enabled_by_default: bool | None = None


class RunSkillRequest(BaseModel):
    skill_key: str
    pages: list[int] | None = None
    user_context: str = ""
    model_revision: str | None = None


@router.get("/api/skills")
def api_list_skills(rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    return {"skills": list_skills(rt.db)}


@router.post("/api/skills")
def api_create_skill(req: CreateSkillRequest, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    try:
        skill = create_skill(
            rt.db,
            name=req.name,
            description=req.description,
            prompt_template=req.prompt_template,
            key=req.key,
        )
        return {"skill": skill}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/skills/import")
def api_import_skills(
    files: list[UploadFile] = File(...),
    target_key: str | None = Form(default=None),
    name: str | None = Form(default=None),
    description: str | None = Form(default=None),
    rt: WorkbenchRuntime = Depends(get_runtime),
) -> dict[str, Any]:
    try:
        raw_files = [(f.filename or "skill.md", f.file.read()) for f in files]
        parsed = parse_uploaded_skill_files(raw_files)
        if target_key and target_key.strip():
            skill = update_skill_definition(
                rt.db,
                target_key.strip(),
                parsed["prompt_template"],
                name=name if name and name.strip() else None,
                description=description if description and description.strip() else None,
            )
            return {"skill": skill, "mode": "updated"}
        skill = create_skill(
            rt.db,
            name=(name or "").strip() or parsed["name"],
            description=(description or "").strip() or parsed["description"],
            prompt_template=parsed["prompt_template"],
            key=parsed["key"],
            source="custom",
        )
        return {"skill": skill, "mode": "created"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/skills/sync-repo")
def api_sync_repo_skills(rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    return {"skills": sync_repo_skills(rt.db)}


@router.put("/api/skills/{skill_key}")
def api_update_skill(
    skill_key: str, req: UpdateSkillRequest, rt: WorkbenchRuntime = Depends(get_runtime)
) -> dict[str, Any]:
    try:
        skill = update_skill_definition(
            rt.db,
            skill_key,
            req.prompt_template,
            name=req.name,
            description=req.description,
            enabled_by_default=req.enabled_by_default,
        )
        return {"skill": skill}
    except ValueError as exc:
        code = 404 if "不存在" in str(exc) else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.post("/api/skills/{skill_key}/reset")
def api_reset_skill(skill_key: str, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    try:
        return {"skill": reset_skill(rt.db, skill_key)}
    except ValueError as exc:
        code = 404 if "不存在" in str(exc) else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.delete("/api/skills/{skill_key}")
def api_delete_skill(skill_key: str, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    try:
        return delete_skill(rt.db, skill_key)
    except ValueError as exc:
        code = 404 if "不存在" in str(exc) else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.post("/api/courses/{course_id}/run-skill")
def api_run_skill(
    course_id: int, req: RunSkillRequest, rt: WorkbenchRuntime = Depends(get_runtime)
) -> dict[str, Any]:
    def progress(detail: str) -> None:
        with rt.job_lock:
            rt.manual_jobs[course_id] = detail

    try:
        with rt.reserve_course(course_id, "正在准备课程字幕"):
            if req.model_revision and rt.db.load_settings().model_revision != req.model_revision:
                raise HTTPException(409, "模型设置已变化，请核对当前模型后再开始分析。")
            report = run_skill_markdown(
                rt.db,
                course_id,
                req.skill_key,
                pages=req.pages,
                user_context=req.user_context,
                progress_callback=progress,
            )
        return {"report": report}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        settings = rt.db.load_settings()
        safe = redact_secrets(str(exc), [settings.llm_api_key, settings.bilibili_cookie_text])
        raise HTTPException(status_code=502, detail=safe) from exc


@router.get("/api/courses/{course_id}/analysis-status")
def api_analysis_status(course_id: int, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    with rt.job_lock:
        return {"detail": rt.manual_jobs.get(course_id, "")}


@router.get("/api/courses/{course_id}/skill-reports")
def api_list_skill_reports(course_id: int, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    try:
        return {"reports": list_skill_reports(rt.db, course_id)}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/api/skill-reports/{report_id}")
def api_delete_skill_report(report_id: int, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    try:
        return delete_skill_report(rt.db, report_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
