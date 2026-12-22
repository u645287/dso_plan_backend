from typing import Annotated, Optional

from fastapi import APIRouter, Depends, File, Path, Request, UploadFile

from api_response import ApiError, ok
from config import get_settings
from dependencies.auth import require_permission
from repository import audit as audit_repo
from repository import gdis_import as gdis_import
from repository import gdis_store
from repository import power_units as repo
from schemas.power_schemas import (
    FuelBody,
    GdisImportConfirm,
    GdisLinkCreate,
    GdisLinkUpdate,
    PlantBody,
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
    "XLSX_INVALID": (400, "無法讀取 Excel 檔"),
    "XLSX_EMPTY": (400, "Excel 沒有資料"),
    "XLSX_NO_SHEET": (400, "Excel 沒有工作表"),
    "JOIN_EMPTY": (400, "JOIN 檔沒有機組登錄"),
    "JOIN_COLUMNS": (400, "JOIN 檔缺少必要欄位"),
    "AID_COLUMNS": (400, "輔助清冊缺少必要欄位"),
    "BATCH_NOT_FOUND": (404, "找不到這次匯入預覽"),
    "BATCH_COMMITTED": (400, "這次預覽已經寫入"),
    "DEMO_IN_USE": (400, "示範機組已出現在大修排程中，無法自動清除"),
    "PLANT_CODE_INVALID": (400, "電廠代碼格式錯誤"),
    "UNIT_CODE_INVALID": (400, "機組代碼格式錯誤"),
    "GDIS_UNIT_ID_INVALID": (400, "GDIS UnitID 格式錯誤"),
    "GDIS_UNIT_ID_EXISTS": (400, "GDIS UnitID 已存在"),
    "GDIS_LINK_NOT_FOUND": (404, "找不到這筆 GDIS 對照"),
    "UNIT_NUMBER_INVALID": (400, "UNIT_NUMBER 格式錯誤"),
    "UNIT_NUMBER_EXISTS": (400, "UNIT_NUMBER 已被其他對照使用"),
    "LINK_ROLE_INVALID": (400, "對照角色只能是本體、複循環組件、用電或小額綠電"),
    "GDIS_LINK_LAST_BODY": (400, "不能刪除或移走該機組最後一筆本體對照"),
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


def _preview_summary(payload: dict) -> dict:
    return {
        "baseline": payload["baseline"],
        "join_count": payload["join_count"],
        "own_link_count": payload["own_link_count"],
        "plant_count": payload["plant_count"],
        "unit_count": payload["unit_count"],
        "review_count": payload["review_count"],
        "plants": payload["plants"],
        "units": [
            {
                "unit_code": u["unit_code"],
                "unit_name": u["unit_name"],
                "plant_code": u["plant_code"],
                "fuel_code": u["fuel_code"],
                "review_pending": u["review_pending"],
                "review_reasons": u["review_reasons"],
                "capacity_mw": u["capacity_mw"],
                "periods": u["periods"],
            }
            for u in payload["units"]
        ],
        "reviews": payload["reviews"],
        "unmatched": payload.get("unmatched") or [],
        "unmatched_count": payload.get("unmatched_count") or 0,
        "factory_maps": payload["factory_maps"],
    }


@router.post("/power/gdis/preview")
async def preview_gdis_import(
    request: Request,
    user: dict = Depends(require_permission(_PERM)),
    join_file: UploadFile = File(...),
    aid_file: Optional[UploadFile] = File(None),
):
    try:
        join_rows = gdis_import.parse_join_bytes(await join_file.read())
        aid = gdis_import.parse_aid_bytes(await aid_file.read()) if aid_file and aid_file.filename else {}
        payload = gdis_import.build_preview(join_rows, aid)
        await gdis_store.seed_catalog()
        batch_id = await gdis_store.save_preview(user["account"], payload)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "gdis_preview", batch_id, request)
    return ok({"batch_id": batch_id, **_preview_summary(payload)}, "已產生匯入預覽")


@router.post("/power/gdis/commit")
async def commit_gdis_import(
    body: GdisImportConfirm, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        result = await gdis_store.commit_preview(body.batch_id, body.clear_demo)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "gdis_commit", body.batch_id, request)
    return ok(result, "GDIS 機組主檔已寫入")

