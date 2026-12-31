from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request

from api_response import ApiError, ok
from config import get_settings
from dependencies.auth import require_permission
from repository import audit as audit_repo
from repository import gdis_sync
from repository import power_pages
from repository import power_units as repo
from repository import regions as regions_repo
from schemas.power_schemas import (
    CountyBody,
    CountyMoveBody,
    RegionBody,
    RegionScenarioBody,
    RegionScenarioUpdateBody,
    FuelBody,
    GdisLinkCreate,
    GdisLinkUpdate,
    GdisSyncConfirmBody,
    PhysicalUnitBody,
    ManagementBody,
    TechTypeBody,
    UnitBody,
    UnitWithPhysicalBody,
)

settings = get_settings()
router = APIRouter(prefix=settings.API_PREFIX, tags=["機組管理"])

_PERM = "power.unit.manage"
IdPath = Annotated[int, Path(ge=1)]

_ERRORS = {
    "FUEL_EXISTS": (400, "燃料代碼已存在"),
    "FUEL_NOT_FOUND": (404, "燃料不存在"),
    "FUEL_IN_USE": (400, "仍有機組使用此燃料，無法刪除"),
    "PLANT_EXISTS": (400, "管理單位代碼已存在"),
    "PLANT_NOT_FOUND": (404, "管理單位不存在"),
    "PLANT_IN_USE": (400, "管理單位底下仍有機組，無法刪除"),
    "PLANT_PURCHASE_LOCKED": (400, "購電整合由系統保留，無法刪除或改種類"),
    "PLANT_KIND_INVALID": (400, "管理單位種類只能是電廠或總管理處"),
    "UNIT_EXISTS": (400, "機組代碼已存在"),
    "UNIT_NOT_FOUND": (404, "機組不存在"),
    "UNIT_IN_USE": (400, "此機組已出現在大修排程版本中，無法刪除，請改為結束生效期間"),
    "UNIT_OUT_OF_PLANT": (400, "機組生效期間不正確"),
    "SECONDARY_SAME_AS_PRIMARY": (400, "次燃料不可與主燃料相同"),
    "PERIOD_FUEL_REQUIRED": (400, "每段生效期間都要填主燃料"),
    "UNIT_FUEL_REQUIRED": (400, "請先在虛擬機組填寫主燃料"),
    "METER_EXISTS": (400, "電號已被其他機組使用"),
    "METER_INVALID": (400, "電號格式不符"),
    "PERIOD_FROM_REQUIRED": (400, "生效期間必須填起日"),
    "PERIOD_RANGE_INVALID": (400, "生效迄日必須晚於起日（迄日不含當日）"),
    "PERIOD_OVERLAP": (400, "生效期間彼此不可重疊"),
    "INVALID_DATE": (400, "日期格式錯誤"),
    "PLANT_CODE_INVALID": (400, "管理單位代碼格式錯誤"),
    "PLANT_COUNTY_REQUIRED": (400, "請先選擇廠址縣市"),
    "PLANT_COUNTY_INVALID": (400, "廠址縣市或引接縣市不正確"),
    "PLANT_GRID_COUNTY_REASON_REQUIRED": (400, "引接縣市與廠址縣市不同時必須填寫原因"),
    "SCENARIO_EXISTS": (400, "情境名稱已存在"),
    "SCENARIO_NOT_FOUND": (404, "情境不存在"),
    "SCENARIO_LAST": (400, "至少要保留一個情境"),
    "SCENARIO_DEFAULT": (400, "預設情境無法刪除"),
    "REGION_SCENARIO_MISMATCH": (400, "目標區域不屬於目前情境"),
    "REGION_NAME_REQUIRED": (400, "請填寫名稱"),
    "REGION_EXISTS": (400, "區域名稱已存在"),
    "REGION_NOT_FOUND": (404, "區域不存在"),
    "REGION_IN_USE": (400, "此區域仍有縣市，無法刪除"),
    "COUNTY_EXISTS": (400, "此縣市已存在"),
    "COUNTY_NOT_FOUND": (404, "縣市不存在"),
    "COUNTY_IN_USE": (400, "仍有管理單位或機組使用此縣市，無法刪除"),
    "UNIT_CODE_INVALID": (400, "機組代碼格式錯誤"),
    "GDIS_UNIT_ID_INVALID": (400, "GDIS UnitID 格式錯誤"),
    "GDIS_UNIT_ID_EXISTS": (400, "GDIS UnitID 已存在"),
    "GDIS_LINK_NOT_FOUND": (404, "找不到這筆 GDIS 對照"),
    "UNIT_NUMBER_INVALID": (400, "UnitNumber 格式錯誤"),
    "UNIT_NUMBER_EXISTS": (400, "UnitNumber 已被其他對照使用"),
    "LINK_ROLE_INVALID": (400, "對照角色只能是發電、複循環組件、用電、轉直供或暫定"),
    "GDIS_UNIT_NOT_FOUND": (404, "GDIS 找不到這筆機組"),
    "TECH_TYPE_EXISTS": (400, "技術類別代碼已存在"),
    "TECH_TYPE_NOT_FOUND": (404, "技術類別不存在"),
    "TECH_TYPE_IN_USE": (400, "仍有機組使用此技術類別，無法刪除"),
    "WIND_SITE_REQUIRED": (400, "風力機組請選擇陸域或離岸"),
    "WIND_SITE_INVALID": (400, "只有風力機組需要標示陸域或離岸"),
    "PHYSICAL_EXISTS": (400, "實體機組代碼已存在"),
    "PHYSICAL_NOT_FOUND": (404, "實體機組不存在"),
    "PERIOD_CAPACITY_REQUIRED": (400, "實體機組每段生效期間都要填容量"),
    "GDIS_CONFIG_INVALID": (400, "GDIS 資料表或欄名設定無效"),
    "GDIS_DRIVER_MISSING": (500, "尚未安裝 GDIS SQL Server 驅動"),
    "GDIS_SNAPSHOT_EXPIRED": (410, "未註冊清單已過期，請再按「重查」"),
    "GDIS_NOT_CONFIGURED": (400, "尚未設定 GDIS 連線"),
    "GDIS_UNREACHABLE": (503, "連不上 GDIS"),
    "GDIS_SYNC_RUNNING": (409, "GDIS 同步正在執行，請稍後再試"),
    "GDIS_SYNC_FAILED": (500, "GDIS 同步失敗"),
    "GDIS_SYNC_EMPTY": (400, "請先選擇要確認的項目"),
    "GDIS_SYNC_LIST_ONLY": (400, "這筆只能列出，請到機組畫面處理"),
    "GDIS_SYNC_MOVED": (410, "未註冊清單與舊草案已改到「GDIS同步」"),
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


@router.get("/power/region-scenarios")
async def list_region_scenarios(user: dict = Depends(require_permission(_PERM))):
    return ok(await regions_repo.alist_scenarios())


@router.post("/power/region-scenarios")
async def create_region_scenario(
    body: RegionScenarioBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await regions_repo.acreate_scenario(body.scenario_name, body.copy_from)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "region_scenario_create", row["scenario_name"], request)
    return ok(row, "情境已建立")


@router.patch("/power/region-scenarios/{scenario_id}")
async def update_region_scenario(
    scenario_id: IdPath, body: RegionScenarioUpdateBody, request: Request,
    user: dict = Depends(require_permission(_PERM)),
):
    try:
        row = await regions_repo.aupdate_scenario(scenario_id, body.scenario_name)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "region_scenario_update", row["scenario_name"], request)
    return ok(row, "情境已更新")


@router.delete("/power/region-scenarios/{scenario_id}")
async def delete_region_scenario(
    scenario_id: IdPath, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await regions_repo.adelete_scenario(scenario_id)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "region_scenario_delete", row["scenario_name"], request)
    return ok(None, "情境已刪除")


@router.post("/power/regions")
async def create_region(body: RegionBody, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await regions_repo.acreate_region(body.region_name, body.scenario_id)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "region_create", row["region_name"], request)
    return ok(row, "區域已建立")


@router.patch("/power/regions/{region_code}")
async def update_region(
    region_code: str, body: RegionBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await regions_repo.aupdate_region(region_code, body.region_name)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "region_update", row["region_name"], request)
    return ok(row, "區域已更新")


@router.delete("/power/regions/{region_code}")
async def delete_region(region_code: str, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await regions_repo.adelete_region(region_code)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "region_delete", row["region_name"], request)
    return ok(None, "區域已刪除")


@router.post("/power/counties")
async def create_county(body: CountyBody, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await regions_repo.acreate_county(body.county_name)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "county_create", row["county_name"], request)
    return ok(row, "縣市已建立")


@router.put("/power/counties/{county_id}")
async def rename_county(
    county_id: IdPath, body: CountyBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await regions_repo.arename_county(county_id, body.county_name)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "county_update", row["county_name"], request)
    return ok(row, "縣市已更新")


@router.patch("/power/counties/{county_id}")
async def move_county(
    county_id: IdPath, body: CountyMoveBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await regions_repo.amove_county(county_id, body.scenario_id, body.region_code)
    except ValueError as exc:
        _raise(exc)
    await audit_repo.awrite_audit(
        user["account"],
        "county_move",
        target=row["county_name"],
        detail={
            "from": row["previous_region_code"],
            "to": row["region_code"],
            "scenario_id": row["scenario_id"],
        },
        ip=_ip(request),
    )
    return ok(row, "縣市所屬區域已調整")


@router.delete("/power/counties/{county_id}")
async def delete_county(county_id: IdPath, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await regions_repo.adelete_county(county_id)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "county_delete", row["county_name"], request)
    return ok(None, "縣市已刪除")


def _management_data(body: ManagementBody) -> dict:
    data = body.model_dump()
    for key in ("county", "grid_county", "grid_county_reason", "grid_connection"):
        if key not in body.model_fields_set:
            data.pop(key, None)
    return data


async def _audit_management(user: dict, action: str, row: dict, request: Request) -> None:
    await audit_repo.awrite_audit(
        user["account"],
        action,
        target=row["management_code"],
        detail={k: row.get(k) for k in ("county", "grid_county", "grid_county_reason", "grid_connection")},
        ip=_ip(request),
    )


PageNumber = Annotated[int, Query(ge=1, le=1000000)]
PageSize = Annotated[int, Query(ge=1, le=100)]
SearchText = Annotated[str, Query(max_length=200)]
StatusFilter = Literal["test", "commercial", "not_online", "retired"] | None
GridFilter = Literal["main", "isolated"] | None


@router.get("/power/pages/management")
async def list_management_page(
    page: PageNumber = 1,
    page_size: PageSize = 20,
    q: SearchText = "",
    status: StatusFilter = None,
    grid_connection: GridFilter = None,
    day: date | None = None,
    ownership: Literal["own", "ipp"] | None = None,
    management_kind: Literal["plant", "office", "purchase"] | None = None,
    county: Annotated[str | None, Query(max_length=16)] = None,
    user: dict = Depends(require_permission(_PERM)),
):
    return ok(await power_pages.alist_management_page(
        page=page, page_size=page_size, q=q, status=status,
        grid_connection=grid_connection, day=day, ownership=ownership,
        management_kind=management_kind, county=county,
    ))


@router.get("/power/pages/units")
async def list_units_page(
    page: PageNumber = 1,
    page_size: PageSize = 20,
    q: SearchText = "",
    status: StatusFilter = None,
    grid_connection: GridFilter = None,
    management_id: Annotated[int | None, Query(ge=1)] = None,
    pending_only: bool = False,
    day: date | None = None,
    management_kind: Literal["plant", "office", "purchase"] | None = None,
    ownership: Literal["own", "ipp"] | None = None,
    tech_type_id: Annotated[int | None, Query(ge=1)] = None,
    primary_fuel_id: Annotated[int | None, Query(ge=1)] = None,
    county: Annotated[str | None, Query(max_length=16)] = None,
    wind_site: Literal["onshore", "offshore"] | None = None,
    user: dict = Depends(require_permission(_PERM)),
):
    return ok(await power_pages.alist_units_page(
        page=page, page_size=page_size, q=q, status=status,
        grid_connection=grid_connection, management_id=management_id,
        pending_only=pending_only, day=day, management_kind=management_kind,
        ownership=ownership, tech_type_id=tech_type_id, primary_fuel_id=primary_fuel_id,
        county=county, wind_site=wind_site,
    ))


@router.get("/power/options/management")
async def list_management_options(user: dict = Depends(require_permission(_PERM))):
    return ok(await repo.alist_management(include_counts=False))


@router.get("/power/options/units")
async def list_unit_options(
    q: SearchText = "",
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    unit_id: Annotated[int | None, Query(ge=1)] = None,
    user: dict = Depends(require_permission(_PERM)),
):
    return ok(await power_pages.alist_unit_options(q=q, limit=limit, unit_id=unit_id))


@router.get("/power/units/{unit_id}")
async def get_unit(unit_id: IdPath, user: dict = Depends(require_permission(_PERM))):
    rows = await repo.alist_units(str(unit_id))
    if not rows:
        _raise(ValueError("UNIT_NOT_FOUND"))
    return ok(rows[0])


@router.post("/power/pages/unregistered/refresh")
async def refresh_unregistered_page(user: dict = Depends(require_permission(_PERM))):
    del user
    _raise(ValueError("GDIS_SYNC_MOVED"))


@router.get("/power/pages/unregistered")
async def list_unregistered_page(user: dict = Depends(require_permission(_PERM))):
    del user
    _raise(ValueError("GDIS_SYNC_MOVED"))


@router.get("/power/management")
async def list_management_units(
    page: PageNumber = 1,
    page_size: PageSize = 20,
    q: SearchText = "",
    status: StatusFilter = None,
    grid_connection: GridFilter = None,
    day: date | None = None,
    ownership: Literal["own", "ipp"] | None = None,
    management_kind: Literal["plant", "office", "purchase"] | None = None,
    county: Annotated[str | None, Query(max_length=16)] = None,
    user: dict = Depends(require_permission(_PERM)),
):
    return ok(await power_pages.alist_management_page(
        page=page, page_size=page_size, q=q, status=status,
        grid_connection=grid_connection, day=day, ownership=ownership,
        management_kind=management_kind, county=county,
    ))


@router.post("/power/management")
async def create_management(body: ManagementBody, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await repo.acreate_management(_management_data(body))
    except ValueError as exc:
        _raise(exc)
    await _audit_management(user, "plant_create", row, request)
    return ok(row, "管理單位已建立")


@router.patch("/power/management/{management_id}")
async def update_management(
    management_id: IdPath, body: ManagementBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await repo.aupdate_management(management_id, _management_data(body))
    except ValueError as exc:
        _raise(exc)
    await _audit_management(user, "plant_update", row, request)
    return ok(row, "管理單位已更新")


@router.delete("/power/management/{management_id}")
async def delete_management(management_id: IdPath, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await repo.adelete_management(management_id)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "plant_delete", row["management_code"], request)
    return ok(None, "管理單位已刪除")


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


@router.post("/power/gdis/ipp-draft")
async def generate_ipp_draft(user: dict = Depends(require_permission(_PERM))):
    del user
    _raise(ValueError("GDIS_SYNC_MOVED"))


@router.post("/power/gdis/ipp-sync")
async def sync_ipp_diff(user: dict = Depends(require_permission(_PERM))):
    del user
    _raise(ValueError("GDIS_SYNC_MOVED"))


@router.get("/power/gdis/purchase-sync")
async def purchase_sync_summary(user: dict = Depends(require_permission(_PERM))):
    data = await gdis_sync.alatest_sync_summary()
    return ok(data)


@router.post("/power/gdis/purchase-sync")
async def run_purchase_sync(request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        data = await gdis_sync.ascan_gdis_sync()
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "gdis_purchase_sync", str(data.get("total") or 0), request)
    return ok(data, "已產生 GDIS 同步清單")


@router.get("/power/pages/gdis-sync")
async def purchase_sync_page(
    page: PageNumber = 1,
    page_size: PageSize = 20,
    q: SearchText = "",
    kind: str = "",
    user: dict = Depends(require_permission(_PERM)),
):
    data = await gdis_sync.alist_sync_items(page, page_size, q, kind)
    return ok(data)


@router.post("/power/gdis/purchase-sync/confirm")
async def confirm_purchase_sync(
    body: GdisSyncConfirmBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        data = await gdis_sync.aconfirm_sync_items(body.item_ids)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "gdis_purchase_sync_confirm", str(data.get("confirmed") or 0), request)
    return ok(data, "已確認 GDIS 同步項目")


@router.get("/power/gdis/unregistered")
async def gdis_unregistered_status(user: dict = Depends(require_permission(_PERM))):
    del user
    _raise(ValueError("GDIS_SYNC_MOVED"))


@router.post("/power/gdis/unregistered/refresh")
async def gdis_unregistered_refresh(user: dict = Depends(require_permission(_PERM))):
    del user
    _raise(ValueError("GDIS_SYNC_MOVED"))


@router.get("/power/units")
async def list_units(
    page: PageNumber = 1,
    page_size: PageSize = 20,
    q: SearchText = "",
    status: StatusFilter = None,
    grid_connection: GridFilter = None,
    management_id: Annotated[int | None, Query(ge=1)] = None,
    pending_only: bool = False,
    day: date | None = None,
    management_kind: Literal["plant", "office", "purchase"] | None = None,
    ownership: Literal["own", "ipp"] | None = None,
    tech_type_id: Annotated[int | None, Query(ge=1)] = None,
    primary_fuel_id: Annotated[int | None, Query(ge=1)] = None,
    county: Annotated[str | None, Query(max_length=16)] = None,
    wind_site: Literal["onshore", "offshore"] | None = None,
    user: dict = Depends(require_permission(_PERM)),
):
    return ok(await power_pages.alist_units_page(
        page=page, page_size=page_size, q=q, status=status,
        grid_connection=grid_connection, management_id=management_id,
        pending_only=pending_only, day=day, management_kind=management_kind,
        ownership=ownership, tech_type_id=tech_type_id, primary_fuel_id=primary_fuel_id,
        county=county, wind_site=wind_site,
    ))


def _unit_data(body: UnitBody) -> dict:
    data = body.model_dump()
    for key in (
        "county", "grid_county", "grid_county_reason", "grid_connection", "wind_site",
        "primary_fuel_id", "secondary_fuel_id",
    ):
        if key not in body.model_fields_set:
            data.pop(key, None)
    return data


@router.post("/power/units")
async def create_unit(body: UnitBody, request: Request, user: dict = Depends(require_permission(_PERM))):
    try:
        row = await repo.acreate_unit(_unit_data(body))
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "unit_create", body.unit_code, request)
    return ok(row, "機組已建立")


async def _save_unit_with_physical(
    unit_id: int | None, body: UnitWithPhysicalBody, request: Request, user: dict
):
    try:
        row = await repo.asave_unit_with_physical(
            unit_id,
            _unit_data(body.unit),
            [p.model_dump() for p in body.physical_units],
            body.delete_physical_unit_ids,
        )
    except ValueError as exc:
        _raise(exc)
    await _audit(
        user,
        "unit_create" if unit_id is None else "unit_update",
        row["unit_code"],
        request,
    )
    for physical in body.physical_units:
        await _audit(
            user,
            "physical_unit_update" if physical.physical_unit_id else "physical_unit_create",
            physical.physical_code,
            request,
        )
    for physical_id in body.delete_physical_unit_ids:
        await _audit(user, "physical_unit_delete", str(physical_id), request)
    return ok(row, "機組已建立" if unit_id is None else "機組已儲存")


@router.post("/power/units/with-physical")
async def create_unit_with_physical(
    body: UnitWithPhysicalBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    return await _save_unit_with_physical(None, body, request, user)


@router.patch("/power/units/{unit_id}/with-physical")
async def update_unit_with_physical(
    unit_id: IdPath,
    body: UnitWithPhysicalBody,
    request: Request,
    user: dict = Depends(require_permission(_PERM)),
):
    return await _save_unit_with_physical(unit_id, body, request, user)


@router.patch("/power/units/{unit_id}")
async def update_unit(
    unit_id: IdPath, body: UnitBody, request: Request, user: dict = Depends(require_permission(_PERM))
):
    try:
        row = await repo.aupdate_unit(unit_id, _unit_data(body))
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

