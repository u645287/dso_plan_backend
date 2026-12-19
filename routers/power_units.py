from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request

from api_response import ApiError, ok
from config import get_settings
from dependencies.auth import require_permission
from repository import audit as audit_repo
from repository import power_units as repo
from schemas.power_schemas import FuelBody, PlantBody, UnitBody

settings = get_settings()
router = APIRouter(prefix=settings.API_PREFIX, tags=["機組管理"])

_PERM = "power.unit.manage"
UuidPath = Annotated[str, Path(pattern=r"^[0-9a-fA-F-]{36}$")]

_ERRORS = {
    "FUEL_EXISTS": (400, "燃料代碼已存在"),
    "FUEL_NOT_FOUND": (404, "燃料不存在"),
    "FUEL_IN_USE": (400, "仍有機組使用此燃料，無法刪除"),
    "PLANT_EXISTS": (400, "電廠代碼已存在"),
    "PLANT_NOT_FOUND": (404, "電廠不存在"),
    "PLANT_IN_USE": (400, "電廠底下仍有機組，無法刪除"),
    "UNIT_EXISTS": (400, "機組代碼已存在"),
    "UNIT_NOT_FOUND": (404, "機組不存在"),
    "UNIT_IN_USE": (400, "此機組已出現在大修排程版本中，無法刪除，請改為結束生效期間"),
    "UNIT_OUT_OF_PLANT": (400, "機組生效期間必須落在電廠生效期間內"),
    "SECONDARY_SAME_AS_PRIMARY": (400, "次燃料不可與主燃料相同"),
    "PERIOD_FROM_REQUIRED": (400, "每段生效期間都要填起日"),
    "PERIOD_RANGE_INVALID": (400, "生效迄日必須晚於起日（迄日不含當日）"),
    "PERIOD_OVERLAP": (400, "生效期間彼此不可重疊"),
    "INVALID_DATE": (400, "日期格式錯誤"),
}


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _raise(exc: ValueError) -> None:
    code = str(exc)
    status, message = _ERRORS.get(code, (400, "操作失敗"))
    data = getattr(exc, "items", None)
    if data:
        message = f"{message}：{'、'.join(data)}"
    raise ApiError(status, message, code, data) from exc


async def _audit(user: dict, action: str, target: str, request: Request) -> None:
    await audit_repo.awrite_audit(user["account"], action, target=target, ip=_ip(request))


@router.get("/power/fuels")
async def list_fuels(user: dict = Depends(require_permission(_PERM))):
    return ok(await repo.alist_fuels())


@router.post("/power/fuels")
async def create_fuel(body: FuelBody, request: Request, user: dict = Depends(require_permission(_PERM))):
    data = body.model_dump()
    data["light_color"] = data["light_color"].upper()
    data["dark_color"] = data["dark_color"].upper()
    try:
        row = await repo.acreate_fuel(data)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "fuel_create", body.fuel_code, request)
    return ok(row, "燃料已建立")


@router.patch("/power/fuels/{fuel_id}")
async def update_fuel(
    fuel_id: UuidPath, body: FuelBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    data = body.model_dump()
    data.pop("fuel_code")
    data["light_color"] = data["light_color"].upper()
    data["dark_color"] = data["dark_color"].upper()
    try:
        row = await repo.aupdate_fuel(fuel_id, data)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "fuel_update", body.fuel_code, request)
    return ok(row, "燃料已更新")


@router.delete("/power/fuels/{fuel_id}")
async def delete_fuel(fuel_id: UuidPath, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await repo.adelete_fuel(fuel_id)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "fuel_delete", row["fuel_code"], request)
    return ok(None, "燃料已刪除")


@router.get("/power/plants")
async def list_plants(user: dict = Depends(require_permission(_PERM))):
    return ok(await repo.alist_plants())


@router.post("/power/plants")
async def create_plant(body: PlantBody, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await repo.acreate_plant(body.model_dump())
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "plant_create", body.plant_code, request)
    return ok(row, "電廠已建立")


@router.patch("/power/plants/{plant_id}")
async def update_plant(
    plant_id: UuidPath, body: PlantBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await repo.aupdate_plant(plant_id, body.model_dump())
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "plant_update", body.plant_code, request)
    return ok(row, "電廠已更新")


@router.delete("/power/plants/{plant_id}")
async def delete_plant(plant_id: UuidPath, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await repo.adelete_plant(plant_id)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "plant_delete", row["plant_code"], request)
    return ok(None, "電廠已刪除")


@router.get("/power/units")
async def list_units(user: dict = Depends(require_permission(_PERM))):
    return ok(await repo.alist_units())


@router.post("/power/units")
async def create_unit(body: UnitBody, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await repo.acreate_unit(body.model_dump())
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "unit_create", body.unit_code, request)
    return ok(row, "機組已建立")


@router.patch("/power/units/{unit_id}")
async def update_unit(
    unit_id: UuidPath, body: UnitBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await repo.aupdate_unit(unit_id, body.model_dump())
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "unit_update", body.unit_code, request)
    return ok(row, "機組已更新")


@router.delete("/power/units/{unit_id}")
async def delete_unit(unit_id: UuidPath, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await repo.adelete_unit(unit_id)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "unit_delete", row["unit_code"], request)
    return ok(None, "機組已刪除")

