"""健康检查、站点授权边界、模型配置与常用收藏夹路由。"""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool, field_validator

from app.api.deps import WorkbenchRuntime, get_runtime
from app.core import local_notes
from app.core.bilibili_adapter import resolve_ffmpeg_executable
from app.core.config import API_PROTOCOLS, ApiProtocol, AppSettings
from app.core.llm_client import list_models, test_model_connection, validate_model_name, validate_model_settings
from app.core.model_protocols import endpoint_identity
from app.services.episode_notes import check_notes_config

router = APIRouter()


class SiteAccessRequest(BaseModel):
    platform_permission: StrictBool
    content_permission: StrictBool


class PinModelRequest(BaseModel):
    model_revision: str


class ModelSettingsRequest(BaseModel):
    provider_mode: ApiProtocol | Literal["local_extractive", "local_qwen"] | None = None
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None
    llm_structured: bool | None = None

    @field_validator("llm_base_url", "llm_model", "llm_api_key")
    @classmethod
    def trim_model_fields(cls, value: str | None) -> str | None:
        return value.strip() if value else value


class SettingsUpdateRequest(ModelSettingsRequest):
    bilibili_cookie_path: str | None = None
    bilibili_cookie_text: str | None = None
    whisper_model_size: str | None = None
    whisper_device: Literal["auto", "cuda", "cpu"] | None = None
    hf_endpoint: str | None = None
    whisper_model_path: str | None = None
    request_delay_sec: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @field_validator("hf_endpoint", "llm_base_url")
    @classmethod
    def validate_endpoint(cls, value: str | None) -> str | None:
        if not value:
            return value
        try:
            url = urlsplit(value.strip())
            valid = (
                url.scheme in {"http", "https"}
                and url.hostname
                and url.port != 0
                and url.username is None
                and not url.query
                and not url.fragment
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("请填写不含登录信息或查询参数的 HTTP(S) 服务地址。")
        return value.strip().rstrip("/")


def _model_config(current: AppSettings, updates: dict[str, Any]) -> AppSettings:
    candidate = replace(current, **updates)
    try:
        if candidate.llm_model and "llm_model" in updates:
            validate_model_name(candidate)
        if (
            current.llm_api_key
            and "llm_api_key" not in updates
            and endpoint_identity(candidate) != endpoint_identity(current)
        ):
            raise ValueError("服务地址或 API 协议已变更，请重新填写 API Key，避免把原密钥发给新服务。")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return candidate


def _save_settings(rt: WorkbenchRuntime, updates: dict[str, Any]) -> dict[str, Any]:
    current = rt.db.load_settings()
    candidate = _model_config(current, updates)
    if ModelSettingsRequest.model_fields.keys() & updates.keys() and candidate.provider_mode != "local_extractive":
        try:
            check_notes_config(candidate)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if any(getattr(current, k) != getattr(candidate, k) for k in ModelSettingsRequest.model_fields):
        with rt.db.session() as conn:
            busy = conn.execute(
                "SELECT 1 FROM batches WHERE status IN ('queued', 'running') AND selected_skills_json != '[]'"
            ).fetchone()
        if busy or rt.manual_jobs:
            raise HTTPException(status_code=409, detail="任务执行中，结束后再更改模型设置。")
    return {"settings": rt.db.save_settings(updates).to_public_dict()}


@router.get("/api/health")
def health(rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    return {
        "status": "ok",
        "model_diagnostics": True,
        "site_enabled": rt.site.enabled,
        "episode_notes": True,
        "multi_protocol": True,
        "skills_workbench": True,
        "local_qwen_available": local_notes.available(),
        "db_path": str(rt.paths.db_path),
        "ffmpeg": resolve_ffmpeg_executable() or "",
    }


@router.put("/api/site-access")
def update_site_access(req: SiteAccessRequest, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, bool]:
    rt.site.set_access(platform_permission=req.platform_permission, content_permission=req.content_permission)
    return {"site_enabled": rt.site.enabled}


@router.get("/api/settings")
def api_get_settings(rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    return {"settings": rt.db.load_settings().to_public_dict()}


@router.post("/api/settings/test-model")
def api_test_model(req: ModelSettingsRequest, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    candidate = _model_config(rt.db.load_settings(), req.model_dump(exclude_none=True))
    try:
        if candidate.provider_mode == "local_qwen":
            local_notes.check_runtime()
            model = local_notes.NAME
        elif candidate.provider_mode not in API_PROTOCOLS:
            raise ValueError("仅字幕模式不调用模型，请先选择本机 Qwen 或模型 API。")
        else:
            validate_model_settings(candidate)
            model = candidate.llm_model
        with rt.db.model_call(model, "连接测试"):
            return test_model_connection(candidate)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/api/settings/models")
def api_models(req: ModelSettingsRequest, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    candidate = _model_config(rt.db.load_settings(), req.model_dump(exclude_none=True))
    if candidate.provider_mode not in API_PROTOCOLS:
        raise HTTPException(400, "请先选择模型 API，再查询可用模型。")
    try:
        return {"models": list_models(candidate)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/api/model-calls")
def api_model_calls(rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    return {"calls": rt.db.recent_model_calls()}


@router.put("/api/settings")
def api_update_settings(req: SettingsUpdateRequest, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    with rt.job_lock:
        return _save_settings(rt, req.model_dump(exclude_none=True))


@router.get("/api/settings/profiles")
def list_profiles(rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    return {"profiles": rt.db.public_profiles()}


@router.post("/api/settings/profiles")
def pin_model(req: PinModelRequest, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    with rt.job_lock:
        current = rt.db.load_settings()
        if req.model_revision != current.model_revision:
            raise HTTPException(409, "当前配置已变化，请刷新后重试。")
        try:
            check_notes_config(current)
            rt.db.pin_model(current)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return list_profiles(rt)


@router.post("/api/settings/profiles/{profile_id}/activate")
def activate_profile(profile_id: int, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    with rt.job_lock:
        profile = rt.db.load_profile(profile_id)
        if not profile:
            raise HTTPException(404, "该配置已移除，请刷新后重试。")
        profile["llm_structured"] = bool(profile["llm_structured"])
        return _save_settings(rt, profile)


@router.delete("/api/settings/profiles/{profile_id}")
def unpin_model(profile_id: int, rt: WorkbenchRuntime = Depends(get_runtime)) -> dict[str, Any]:
    with rt.job_lock:
        rt.db.unpin_model(profile_id)
        return list_profiles(rt)
