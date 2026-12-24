from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request

from api_response import ApiError, ok
from config import get_settings
from dependencies.auth import require_permission
from repository import audit as audit_repo
from repository import gdis_query
from repository import power_units as repo
from schemas.power_schemas import (
    FuelBody,
    GdisLinkCreate,
    GdisLinkUpdate,
    PhysicalUnitBody,
    PlantBody,
    TechTypeBody,
    UnitBody,
)

settings = get_settings()
router = APIRouter(prefix=settings.API_PREFIX, tags=["機組管理"])

_PERM = "power.unit.manage"
IdPath = Annotated[int, Path(ge=1)]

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
    "PERIOD_FUEL_REQUIRED": (400, "每段生效期間都要填主燃料"),
    "METER_EXISTS": (400, "電號已被其他機組使用"),
    "METER_INVALID": (400, "電號格式不符"),
    "PERIOD_FROM_REQUIRED": (400, "每段生效期間都要填起日"),
    "PERIOD_RANGE_INVALID": (400, "生效迄日必須晚於起日（迄日不含當日）"),
    "PERIOD_OVERLAP": (400, "生效期間彼此不可重疊"),
    "INVALID_DATE": (400, "日期格式錯誤"),
    "PLANT_CODE_INVALID": (400, "電廠代碼格式錯誤"),
    "UNIT_CODE_INVALID": (400, "機組代碼格式錯誤"),
    "GDIS_UNIT_ID_INVALID": (400, "GDIS UnitID 格式錯誤"),
    "GDIS_UNIT_ID_EXISTS": (400, "GDIS UnitID 已存在"),
    "GDIS_LINK_NOT_FOUND": (404, "找不到這筆 GDIS 對照"),
    "UNIT_NUMBER_INVALID": (400, "UNIT_NUMBER 格式錯誤"),
    "UNIT_NUMBER_EXISTS": (400, "UNIT_NUMBER 已被其他對照使用"),
    "LINK_ROLE_INVALID": (400, "對照角色只能是本體、複循環組件、用電或小額綠電"),
    "TECH_TYPE_EXISTS": (400, "技術類別代碼已存在"),
    "TECH_TYPE_NOT_FOUND": (404, "技術類別不存在"),
    "TECH_TYPE_IN_USE": (400, "仍有機組使用此技術類別，無法刪除"),
    "PHYSICAL_EXISTS": (400, "實體機組代碼已存在"),
    "PHYSICAL_NOT_FOUND": (404, "實體機組不存在"),
    "PERIOD_CAPACITY_REQUIRED": (400, "實體機組每段生效期間都要填容量"),
    "GDIS_CONFIG_INVALID": (400, "GDIS 資料表或欄名設定無效"),
    "GDIS_DRIVER_MISSING": (500, "尚未安裝 GDIS SQL Server 驅動"),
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
    fuel_id: IdPath, body: FuelBody, request: Request, user: dict = Depends(require_permission(_PERM))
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
async def delete_fuel(fuel_id: IdPath, request: Request, user: dict = Depends(require_permission(_PERM))):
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
    plant_id: IdPath, body: PlantBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await repo.aupdate_plant(plant_id, body.model_dump())
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "plant_update", body.plant_code, request)
    return ok(row, "電廠已更新")


@router.delete("/power/plants/{plant_id}")
async def delete_plant(plant_id: IdPath, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await repo.adelete_plant(plant_id)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "plant_delete", row["plant_code"], request)
    return ok(None, "電廠已刪除")


@router.get("/power/tech-types")
async def list_tech_types(user: dict = Depends(require_permission(_PERM))):
    return ok(await repo.alist_tech_types())


@router.post("/power/tech-types")
async def create_tech_type(body: TechTypeBody, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await repo.acreate_tech_type(body.model_dump())
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "tech_type_create", body.type_code, request)
    return ok(row, "技術類別已建立")


@router.patch("/power/tech-types/{tech_type_id}")
async def update_tech_type(
    tech_type_id: IdPath, body: TechTypeBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    data = body.model_dump()
    data.pop("type_code")
    try:
        row = await repo.aupdate_tech_type(tech_type_id, data)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "tech_type_update", body.type_code, request)
    return ok(row, "技術類別已更新")


@router.delete("/power/tech-types/{tech_type_id}")
async def delete_tech_type(
    tech_type_id: IdPath, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await repo.adelete_tech_type(tech_type_id)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "tech_type_delete", row["type_code"], request)
    return ok(None, "技術類別已刪除")


@router.get("/power/gdis/unregistered")
async def gdis_unregistered_status(user: dict = Depends(require_permission(_PERM))):
    status = gdis_query.gdis_status()
    return ok({**status, "connected": False, "reason": None if status["configured"] else "GDIS_NOT_CONFIGURED", "items": []})


@router.post("/power/gdis/unregistered/refresh")
async def gdis_unregistered_refresh(request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        data = await gdis_query.alist_unregistered()
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "gdis_unregistered_refresh", data.get("reason") or "ok", request)
    return ok(data, "已重查未註冊清單" if data.get("connected") else "尚未取得 GDIS 清單")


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
    unit_id: IdPath, body: UnitBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await repo.aupdate_unit(unit_id, body.model_dump())
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "unit_update", body.unit_code, request)
    return ok(row, "機組已更新")


@router.delete("/power/units/{unit_id}")
async def delete_unit(unit_id: IdPath, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await repo.adelete_unit(unit_id)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "unit_delete", row["unit_code"], request)
    return ok(None, "機組已刪除")


@router.post("/power/units/{unit_id}/gdis-links")
async def create_gdis_link(
    unit_id: IdPath, body: GdisLinkCreate, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await repo.acreate_gdis_link(unit_id, body.model_dump())
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "gdis_link_create", str(body.gdis_unit_id), request)
    return ok(row, "GDIS 對照已新增")


@router.patch("/power/gdis-links/{gdis_unit_id}")
async def update_gdis_link(
    gdis_unit_id: IdPath, body: GdisLinkUpdate, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await repo.aupdate_gdis_link(gdis_unit_id, body.model_dump())
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "gdis_link_update", str(gdis_unit_id), request)
    return ok(row, "GDIS 對照已更新")


@router.delete("/power/gdis-links/{gdis_unit_id}")
async def delete_gdis_link(
    gdis_unit_id: IdPath, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await repo.adelete_gdis_link(gdis_unit_id)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "gdis_link_delete", str(gdis_unit_id), request)
    return ok(row, "GDIS 對照已刪除")


@router.get("/power/units/{unit_id}/physical-units")
async def list_physical_units(unit_id: IdPath, user: dict = Depends(require_permission(_PERM))):
    return ok(await repo.alist_physical_units(unit_id=unit_id))


@router.post("/power/units/{unit_id}/physical-units")
async def create_physical_unit(
    unit_id: IdPath, body: PhysicalUnitBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await repo.acreate_physical_unit(unit_id, body.model_dump())
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "physical_unit_create", body.physical_code, request)
    return ok(row, "實體機組已建立")


@router.patch("/power/physical-units/{physical_unit_id}")
async def update_physical_unit(
    physical_unit_id: IdPath,
    body: PhysicalUnitBody,
    request: Request,
    user: dict = Depends(require_permission(_PERM)),
):
    try:
        row = await repo.aupdate_physical_unit(physical_unit_id, body.model_dump())
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "physical_unit_update", body.physical_code, request)
    return ok(row, "實體機組已更新")


@router.delete("/power/physical-units/{physical_unit_id}")
async def delete_physical_unit(
    physical_unit_id: IdPath, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await repo.adelete_physical_unit(physical_unit_id)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "physical_unit_delete", row["physical_code"], request)
    return ok(None, "實體機組已刪除")

