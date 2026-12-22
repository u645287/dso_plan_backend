from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request
from pydantic import ValidationError

from api_response import ApiError, ok
from config import get_settings
from dependencies.auth import require_permission
from repository import audit as audit_repo
from repository import reserve_scenario as reserve
from schemas.reserve_schemas import ReserveComputeBody, ScenarioCreateBody, ScenarioSaveBody

settings = get_settings()
router = APIRouter(prefix=f"{settings.API_PREFIX}/power/outage", tags=["大修備轉容量"])

VIEW = "power.outage.view"
EDIT = "power.outage.edit"
Year = Annotated[int, Path(ge=2000, le=2100)]
ScenarioId = Annotated[int, Path(ge=1)]

_ERRORS = {
    "SCENARIO_NOT_FOUND": (404, "找不到這個需求情境"),
    "SCENARIO_NAME_TAKEN": (400, "同一年度已有相同名稱的情境"),
    "REPO_NOT_FOUND": (404, "此年度尚未建立大修排程"),
    "COMMIT_NOT_FOUND": (404, "版本不存在"),
    "PERIOD_OVERLAP": (400, "同一張表的期間不可重疊"),
    "PERIOD_RANGE_INVALID": (400, "迄日必須晚於起日"),
    "PERIOD_FROM_REQUIRED": (400, "起日必填"),
}


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _raise(exc: ValueError) -> None:
    code = str(exc)
    status, message = _ERRORS.get(code, (400, "操作失敗"))
    raise ApiError(status, message, code, getattr(exc, "data", None)) from exc


async def _audit(user: dict, action: str, year: int, detail: dict, request: Request) -> None:
    await audit_repo.awrite_audit(
        user["account"], action, target=f"outage:{year}", detail=detail, ip=_ip(request)
    )


@router.get("/{year}/reserve-scenarios")
async def list_scenarios(year: Year, user: dict = Depends(require_permission(VIEW))):
    return ok(await reserve.alist_scenarios(year))


@router.post("/{year}/reserve-scenarios")
async def create_scenario(
    year: Year, body: ScenarioCreateBody, request: Request, user: dict = Depends(require_permission(EDIT))
):
    try:
        row = await reserve.acreate_scenario(
            year, body.name, user["account"], body.note, body.default_threshold_pct, body.copy_from
        )
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "reserve_scenario_create", year, {"scenario_id": row["scenario_id"], "name": row["name"]}, request)
    return ok(row, "已建立需求情境")


@router.get("/{year}/reserve-scenarios/{scenario_id}")
async def get_scenario(year: Year, scenario_id: ScenarioId, user: dict = Depends(require_permission(VIEW))):
    try:
        return ok(await reserve.aget_scenario(year, scenario_id))
    except ValueError as exc:
        _raise(exc)


@router.put("/{year}/reserve-scenarios/{scenario_id}")
async def save_scenario(
    year: Year,
    scenario_id: ScenarioId,
    body: ScenarioSaveBody,
    request: Request,
    user: dict = Depends(require_permission(EDIT)),
):
    try:
        row = await reserve.asave_scenario(year, scenario_id, body.model_dump())
    except ValueError as exc:
        _raise(exc)
    except ValidationError as exc:
        raise ApiError(422, "請求格式錯誤", "VALIDATION_ERROR", exc.errors()) from exc
    await _audit(user, "reserve_scenario_save", year, {"scenario_id": scenario_id, "name": row["name"]}, request)
    return ok(row, "已儲存需求情境")


@router.delete("/{year}/reserve-scenarios/{scenario_id}")
async def delete_scenario(
    year: Year, scenario_id: ScenarioId, request: Request, user: dict = Depends(require_permission(EDIT))
):
    try:
        await reserve.adelete_scenario(year, scenario_id)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "reserve_scenario_delete", year, {"scenario_id": scenario_id}, request)
    return ok(None, "已刪除需求情境")


@router.post("/{year}/reserve")
async def compute_reserve(year: Year, body: ReserveComputeBody, user: dict = Depends(require_permission(VIEW))):
    try:
        blocks = [b.model_dump() for b in body.blocks] if body.blocks is not None else None
        adjustments = [a.model_dump() for a in body.adjustments] if body.adjustments is not None else None
        return ok(await reserve.acompute(year, body.scenario_id, blocks, body.commit_id, adjustments))
    except ValueError as exc:
        _raise(exc)
