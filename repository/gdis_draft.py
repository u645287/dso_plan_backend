"""GDIS 建檔與合併規則。工作台同步與確認寫入沿用這裡的期間、電號與留下那一側。GDIS 只讀。"""
from __future__ import annotations

import asyncio
import re
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from database.manager import db_manager
from repository.gdis_query import _connect, gdis_status
from repository.gdis_roles import fetch_gdis_unit_meta, link_role_of
from repository.periods import as_date
from repository.regions import lock_regions, resolve_location

_CODE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_METER = re.compile(r"^[0-9A-Za-z_-]{1,32}$")
_UNIT_CODE = re.compile(r"^[A-Za-z0-9_#&-]{1,32}$")

PURCHASE = ("PURCHASE", "購電整合")
THERMAL = {
    "和平電廠": ("HOPING", "和平電廠"),
    "麥寮電廠": ("MAILIAO", "麥寮電廠"),
    "嘉惠電廠": ("JIAHUI", "嘉惠電廠"),
    "國光電廠": ("GUOGUANG", "國光電廠"),
    "新桃電廠": ("HSINTAO", "新桃電廠"),
    "星元電廠": ("XINGYUAN", "星元電廠"),
    "星彰電廠": ("XINGZHANG", "星彰電廠"),
    "豐德電廠": ("FONGDE", "豐德電廠"),
    "海湖電廠": ("HAIHU", "海湖電廠"),
}
THERMAL_TYPE3 = {26, 28}
LOAD_TYPE3 = 3023
GEN_BESS_TYPE3 = 3021
COGEN_TYPE3 = 25
OTHER_TYPE3 = 9999
PROVISIONAL_TYPE1 = 9999
WIND_ONSHORE = {4008, 4010, 4012, 4014, 4016, 4018, 9999111, 9999121}
WIND_OFFSHORE = {4009, 4011, 4013, 4015, 4017, 4019, 9999112, 9999122}
COGEN_FUEL = {4001: "coal", 4002: "oil", 4003: "biogas", 4004: "biogas", 10002: "gas"}
TYPE3_MAP = {
    26: ("coal", "ST", "ST"),
    28: ("gas", "CC", "CC"),
    25: (None, "COGEN", "ST"),
    32: ("biomass", "BIOMASS", "BIOMASS"),
    10010: ("waste", "WASTE", "WASTE"),
    27: ("wind", "WT", "WT"),
    29: ("wind", "WT", "WT"),
    3024: ("wind", "WT", "WT"),
    3025: ("wind", "WT", "WT"),
    3029: ("wind", "WT", "WT"),
    30: ("solar", "PV", "PV"),
    31: ("solar", "PV", "PV"),
    3026: ("solar", "PV", "PV"),
    3027: ("solar", "PV", "PV"),
    3031: ("solar", "PV", "PV"),
    15: ("hydro", "HY", "HY"),
    10009: ("hydro", "HY", "HY"),
    41: ("geothermal", "GEO", "GEO"),
    42: ("geothermal", "GEO", "GEO"),
    3032: ("geothermal", "GEO", "GEO"),
    3033: ("geothermal", "GEO", "GEO"),
    3035: ("geothermal", "GEO", "GEO"),
    3021: ("bess", "BESS", "BESS"),
    10006: ("bess", "BESS", "BESS"),
    10008: ("bess", "BESS", "BESS"),
    999911: ("wind", "WT", "WT"),
    999912: ("wind", "WT", "WT"),
    999921: ("solar", "PV", "PV"),
    999922: ("solar", "PV", "PV"),
    999931: ("hydro", "HY", "HY"),
    999932: ("hydro", "HY", "HY"),
    999941: ("geothermal", "GEO", "GEO"),
    999942: ("geothermal", "GEO", "GEO"),
    999951: ("biomass", "BIOMASS", "BIOMASS"),
    999952: ("biomass", "BIOMASS", "BIOMASS"),
    999961: ("waste", "WASTE", "WASTE"),
    999962: ("waste", "WASTE", "WASTE"),
}
FALLBACK_START = date(1964, 5, 1)


def _day(value) -> Optional[date]:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _truthy(value) -> bool:
    if value in (True, 1, "1", "True", "true"):
        return True
    return False


def _kw_to_mw(install, limit) -> float:
    for raw in (install, limit):
        if raw in (None, ""):
            continue
        try:
            kw = Decimal(str(raw))
        except Exception:
            continue
        if kw > 0:
            mw = (kw / Decimal(1000)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
            return float(mw)
    return 0.0


def _county(name: Optional[str], known: set[str]) -> Optional[str]:
    text = str(name or "").strip()
    if not text or text == "未知":
        return None
    mapped = text.replace("台", "臺")
    return mapped if mapped in known else None


def _thermal_plant(factory_name: Optional[str]) -> Optional[tuple[str, str]]:
    text = str(factory_name or "")
    for key, plant in THERMAL.items():
        if key in text:
            return plant
    return None


def _plant_of(row: dict) -> tuple[str, str]:
    if int(row.get("unit_type3") or 0) in THERMAL_TYPE3:
        found = _thermal_plant(row.get("factory_name"))
        if found:
            return found
    return PURCHASE


def _wind_site(type4) -> Optional[str]:
    n = int(type4) if type4 not in (None, "") else None
    if n in WIND_ONSHORE:
        return "onshore"
    if n in WIND_OFFSHORE:
        return "offshore"
    return None


def _is_provisional(row: dict) -> bool:
    try:
        return int(row.get("unit_type1") or 0) == PROVISIONAL_TYPE1
    except (TypeError, ValueError):
        return False


def _is_own_flag(row: dict) -> bool:
    private = row.get("is_private")
    return private in (True, 1) or str(private).lower() in ("true", "1")


def _site_name_key(name) -> str:
    text = str(name or "").strip()
    if not text:
        return ""
    if text[-1] in ("w", "W"):
        text = text[:-1] + "W"
    return text.casefold()


def _keep_pool(rows: list[dict]) -> list[dict]:
    official = [row for row in rows if not _is_provisional(row)]
    return official or list(rows)


def _infer_other_mapping(row: dict) -> tuple[Optional[str], Optional[str], Optional[str]]:
    text = " ".join(
        str(row.get(key) or "")
        for key in ("type3_name", "factory_name", "gdis_unit_name")
    )
    name = str(row.get("gdis_unit_name") or "")
    if "風力" in text or name[-1:] in ("w", "W"):
        return "wind", "WT", "WT"
    if "太陽能" in text or "光電" in text or name.endswith("S"):
        return "solar", "PV", "PV"
    if "水力" in text:
        return "hydro", "HY", "HY"
    if "地熱" in text:
        return "geothermal", "GEO", "GEO"
    if "生質能" in text:
        return "biomass", "BIOMASS", "BIOMASS"
    if "廢棄物" in text:
        return "waste", "WASTE", "WASTE"
    return None, None, None


def _mapping(row: dict) -> tuple[Optional[str], Optional[str], Optional[str], list[str]]:
    notes: list[str] = []
    t3 = int(row["unit_type3"]) if row.get("unit_type3") not in (None, "") else None
    t4 = int(row["unit_type4"]) if row.get("unit_type4") not in (None, "") else None
    fuel, vtech, ptech = TYPE3_MAP.get(t3, (None, None, None))
    if t3 == OTHER_TYPE3 or (vtech is None and _is_provisional(row)):
        fuel, vtech, ptech = _infer_other_mapping(row)
    if t3 == COGEN_TYPE3:
        fuel = COGEN_FUEL.get(t4)
    if t3 == 28:
        notes.append("民營燃氣暫定複循環")
    if vtech == "WT" and not _wind_site(t4) and not _is_provisional(row):
        vtech = None
        ptech = None
    return fuel, vtech, ptech, notes


def _periods(
    row: dict,
    capacity: Optional[float],
    fuel_id: Optional[int],
    *,
    create_start: bool = False,
) -> tuple[list[dict], list[str]]:
    notes: list[str] = []
    merge = _day(row.get("merge_date"))
    commercial = _day(row.get("commercial_date"))
    retire = _day(row.get("retire_date"))
    active = _truthy(row.get("unit_status"))
    cap = 0.0 if capacity is None else float(capacity)
    end_day = retire or (None if active else _day(row.get("update_date")))
    start = merge or commercial
    if not start and active and create_start:
        start = _day(row.get("create_date"))
    if end_day and start and end_day <= start and not retire:
        end_day = None
    if merge and commercial and merge > commercial:
        start = commercial

    periods: list[dict] = []
    end = end_day.isoformat() if end_day else None
    if merge and commercial and merge < commercial:
        periods.append(
            {
                "effective_from": merge.isoformat(),
                "effective_to": commercial.isoformat(),
                "status": "test",
                "capacity_mw": cap,
                "primary_fuel_id": fuel_id,
            }
        )
        periods.append(
            {
                "effective_from": commercial.isoformat(),
                "effective_to": end,
                "status": "commercial",
                "capacity_mw": cap,
                "primary_fuel_id": fuel_id,
            }
        )
    elif start:
        periods.append(
            {
                "effective_from": start.isoformat(),
                "effective_to": end,
                "status": "commercial",
                "capacity_mw": cap,
                "primary_fuel_id": fuel_id,
            }
        )
    elif active:
        periods.append(
            {
                "effective_from": None,
                "effective_to": None,
                "status": "commercial",
                "capacity_mw": cap,
                "primary_fuel_id": fuel_id,
            }
        )
    elif end_day:
        periods.append(
            {
                "effective_from": None,
                "effective_to": end_day.isoformat(),
                "status": "commercial",
                "capacity_mw": cap,
                "primary_fuel_id": fuel_id,
            }
        )
    cleaned = []
    for p in periods:
        if p["effective_to"] and p["effective_from"] and p["effective_to"] <= p["effective_from"]:
            continue
        cleaned.append(p)
    return cleaned, notes


def fetch_draft_source(gdis_unit_ids: Optional[list[int]] = None) -> tuple[list[dict], dict[int, list[str]]]:
    wanted = None if gdis_unit_ids is None else sorted({int(x) for x in gdis_unit_ids})
    if wanted is not None and not wanted:
        return [], {}
    conn = _connect()
    cur = conn.cursor(as_dict=True)
    unit_sql = """
        SELECT u.UnitID AS gdis_unit_id, u.UnitNumber AS gdis_unit_number, u.UnitName AS gdis_unit_name,
               u.UnitStatus AS unit_status, u.UnitInstall AS unit_install, u.UnitLimit AS unit_limit,
               u.UnitCommercialDate AS commercial_date, u.UnitMergeDate AS merge_date,
               u.UnitRetireDate AS retire_date, u.CreateDate AS create_date, u.UpdateDate AS update_date,
               u.UnitType1 AS unit_type1, u.UnitType2 AS unit_type2,
               u.UnitType3 AS unit_type3, u.UnitType4 AS unit_type4,
               u.UnitElectricityNumber AS meter, u.FactoryID AS factory_id,
               f.FactoryName AS factory_name, a2.Name AS area2_name, a3.Name AS area3_name,
               t3.UnitTypeName AS type3_name, t3.IsPrivate AS is_private
        FROM T_Units u
        LEFT JOIN T_Factories f ON f.FactoryID = u.FactoryID
        LEFT JOIN T_Area2 a2 ON a2.SN = f.Area2
        LEFT JOIN T_Area3 a3 ON a3.SN = f.Area3
        LEFT JOIN T_UnitTypes3 t3 ON t3.UnitTypeID = u.UnitType3
        WHERE u.UnitNumber IS NOT NULL
    """
    meter_sql = "SELECT UnitID, ElectricityNumber FROM T_UnitElectricities WHERE ElectricityNumber IS NOT NULL"
    rows: list[dict] = []
    meter_rows: list[dict] = []
    if wanted is None:
        cur.execute(unit_sql)
        rows = cur.fetchall() or []
        cur.execute(meter_sql)
        meter_rows = cur.fetchall() or []
    else:
        for start in range(0, len(wanted), 500):
            chunk = wanted[start : start + 500]
            marks = ",".join(["%s"] * len(chunk))
            cur.execute(unit_sql + f" AND u.UnitID IN ({marks})", tuple(chunk))
            rows.extend(cur.fetchall() or [])
            cur.execute(meter_sql + f" AND UnitID IN ({marks})", tuple(chunk))
            meter_rows.extend(cur.fetchall() or [])
    meters: dict[int, list[str]] = defaultdict(list)
    for item in meter_rows:
        uid = item.get("UnitID")
        meter = None if item.get("ElectricityNumber") in (None, "") else str(item.get("ElectricityNumber")).strip()
        if uid is None or not meter:
            continue
        meters[int(uid)].append(meter)
    out = []
    for row in rows:
        number = row.get("gdis_unit_number")
        number = None if number in (None, "") else str(number).strip()
        if not number:
            continue
        gid = int(row["gdis_unit_id"]) if row.get("gdis_unit_id") is not None else None
        meter = None if row.get("meter") in (None, "") else str(row.get("meter")).strip()
        found = list(meters.get(gid, []))
        if meter and meter not in found:
            found.append(meter)
        out.append({**row, "gdis_unit_number": number, "gdis_unit_id": gid, "meters": found})
    return out, meters


def _in_scope(row: dict) -> bool:
    private = row.get("is_private")
    if private not in (False, 0) and str(private).lower() not in ("false", "0"):
        return False
    t3 = int(row["unit_type3"]) if row.get("unit_type3") not in (None, "") else None
    name = str(row.get("type3_name") or "")
    if t3 == OTHER_TYPE3 or name == "其他":
        return False
    if t3 == LOAD_TYPE3:
        return False
    return True


def _note(notes: list[str]) -> Optional[str]:
    text = "；".join(dict.fromkeys(n for n in notes if n))
    return text[:500] or None


def _gdis_unit_number_key(value) -> tuple:
    text = str(value or "").strip()
    return (0, int(text)) if text.isdigit() else (1, text)


def _effective_day(row: dict) -> Optional[date]:
    return _day(row.get("commercial_date")) or _day(row.get("merge_date"))


def _create_stamp(row: dict):
    value = row.get("create_date")
    if isinstance(value, datetime):
        return value
    day = _day(value)
    return datetime.combine(day, datetime.min.time()) if day else datetime.min


def _all_active(rows: list[dict]) -> bool:
    return bool(rows) and all(_truthy(row.get("unit_status")) for row in rows)


def _use_create_start(rows: list[dict]) -> bool:
    pool = _keep_pool(rows)
    return len(pool) >= 2 and _all_active(pool)


def _date_tuple(row: dict) -> tuple[str, str, str]:
    return (
        str(_day(row.get("merge_date")) or ""),
        str(_day(row.get("commercial_date")) or ""),
        str(_day(row.get("retire_date")) or ""),
    )


def _fmt_day(value) -> str:
    day = _day(value)
    return day.isoformat() if day else "空白"


def _fmt_cap(row: dict) -> str:
    return f"{_kw_to_mw(row.get('unit_install'), row.get('unit_limit')):g} MW"


def _meter_set(row: dict) -> set[str]:
    return {meter for meter in (row.get("meters") or []) if _METER.fullmatch(meter)}


def _cluster_rows(rows: list[dict]) -> list[list[dict]]:
    parent: dict[int, int] = {}

    def find(item: int) -> int:
        parent.setdefault(item, item)
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    def union(left: int, right: int) -> None:
        root_l, root_r = find(left), find(right)
        if root_l != root_r:
            parent[root_r] = root_l

    by_id = {int(row["gdis_unit_id"]): row for row in rows if row.get("gdis_unit_id") is not None}
    meter_owners: dict[str, list[int]] = defaultdict(list)
    for gid, row in by_id.items():
        find(gid)
        for meter in _meter_set(row):
            meter_owners[meter].append(gid)
    for gids in meter_owners.values():
        for gid in gids[1:]:
            union(gids[0], gid)
    groups: dict[int, list[dict]] = defaultdict(list)
    for gid, row in by_id.items():
        groups[find(gid)].append(row)
    return list(groups.values())


def _cluster_purchase_leftovers(rows: list[dict]) -> list[list[dict]]:
    clusters = _cluster_rows(rows)
    if len(clusters) <= 1:
        return clusters
    parent = list(range(len(clusters)))

    def find(item: int) -> int:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    def union(left: int, right: int) -> None:
        root_l, root_r = find(left), find(right)
        if root_l != root_r:
            parent[root_r] = root_l

    name_owner: dict[str, int] = {}
    for index, members in enumerate(clusters):
        provisional = any(_is_provisional(row) for row in members)
        if not provisional:
            continue
        for row in members:
            key = _site_name_key(row.get("gdis_unit_name"))
            if not key:
                continue
            found = name_owner.get(key)
            if found is None:
                name_owner[key] = index
            else:
                union(found, index)
    grouped: dict[int, list[dict]] = defaultdict(list)
    for index, members in enumerate(clusters):
        grouped[find(index)].extend(members)
    return list(grouped.values())


def _pick_keep_row(rows: list[dict]) -> tuple[dict, bool, bool]:
    rows = _keep_pool(rows)
    actives = [row for row in rows if _truthy(row.get("unit_status"))]
    mixed = bool(actives) and len(actives) != len(rows)
    both_blank = all(_effective_day(row) is None for row in rows)
    if len(rows) >= 2 and _all_active(rows):
        keep = max(rows, key=lambda row: (_create_stamp(row), _gdis_unit_number_key(row.get("gdis_unit_number"))))
        return keep, False, both_blank
    pool = actives if mixed else rows
    dated = [row for row in pool if _effective_day(row)]
    if dated:
        keep = max(dated, key=lambda row: (_effective_day(row), _gdis_unit_number_key(row.get("gdis_unit_number"))))
        both_blank = False
    else:
        keep = max(pool, key=lambda row: _gdis_unit_number_key(row.get("gdis_unit_number")))
    return keep, mixed, both_blank


def _merge_notes(rows: list[dict], mixed: bool, both_blank: bool) -> list[str]:
    del rows, mixed, both_blank
    return []


def _strip_dup_notes(note: Optional[str]) -> list[str]:
    parts = []
    for raw in str(note or "").split("；"):
        text = raw.strip()
        if not text or text.startswith("重複電號"):
            continue
        parts.append(text)
    return parts


async def _masters(tx, *, full: bool = True) -> dict:
    fuels = {r["fuel_code"]: r["fuel_id"] for r in await tx.query("SELECT fuel_id, fuel_code FROM fuel")}
    techs = {r["type_code"]: r["tech_type_id"] for r in await tx.query("SELECT tech_type_id, type_code FROM unit_tech_type")}
    counties = {r["county_name"] for r in await tx.query("SELECT county_name FROM county")}
    plants = {r["management_code"]: r for r in await tx.query("SELECT management_id, management_code, management_name FROM management")}
    out = {
        "fuels": fuels,
        "techs": techs,
        "counties": counties,
        "plants": plants,
    }
    if not full:
        return out
    codes = {r["unit_code"] for r in await tx.query("SELECT unit_code FROM unit")}
    physical = {r["physical_code"] for r in await tx.query("SELECT physical_code FROM physical_unit")}
    links = await tx.query("SELECT gdis_unit_id, gdis_unit_number FROM gdis_unit_link")
    known_ids = {int(r["gdis_unit_id"]) for r in links if r.get("gdis_unit_id") is not None}
    known_numbers = {str(r["gdis_unit_number"]).strip() for r in links if r.get("gdis_unit_number")}
    meters = {r["elec_id"] for r in await tx.query("SELECT elec_id FROM unit_meter")}
    out.update(
        {
            "codes": codes,
            "physical": physical,
            "known_ids": known_ids,
            "known_numbers": known_numbers,
            "meters": meters,
        }
    )
    return out


def _build_candidates(rows: list[dict], masters: dict) -> tuple[list[dict], dict]:
    loads = [r for r in rows if int(r.get("unit_type3") or 0) == LOAD_TYPE3]
    scoped = []
    for row in rows:
        if not _in_scope(row):
            continue
        if row.get("gdis_unit_id") in masters["known_ids"] or row["gdis_unit_number"] in masters["known_numbers"]:
            continue
        if not _UNIT_CODE.fullmatch(row["gdis_unit_number"]) or not _CODE.fullmatch(row["gdis_unit_number"]):
            continue
        if row["gdis_unit_number"] in masters["codes"] or row["gdis_unit_number"] in masters["physical"]:
            continue
        scoped.append(row)
    number_counts = Counter(row["gdis_unit_number"] for row in scoped)
    id_counts = Counter(row["gdis_unit_id"] for row in scoped)
    scoped = [
        row
        for row in scoped
        if number_counts[row["gdis_unit_number"]] == 1 and id_counts[row["gdis_unit_id"]] == 1
    ]

    load_index: dict[tuple, list[dict]] = defaultdict(list)
    for load in loads:
        for meter in load.get("meters") or []:
            if meter:
                load_index[(load.get("factory_id"), meter)].append(load)

    purchase_rows = []
    other_rows = []
    for row in scoped:
        management_code, _management_name = _plant_of(row)
        if management_code == PURCHASE[0]:
            purchase_rows.append(row)
        else:
            other_rows.append(row)
    clusters = _cluster_rows(purchase_rows) + [[row] for row in other_rows]

    drafts = []
    for members in clusters:
        keep, mixed, both_blank = _pick_keep_row(members)
        fuel_code, vtech, ptech, notes = _mapping(keep)
        fuel_id = masters["fuels"].get(fuel_code) if fuel_code else None
        capacity = _kw_to_mw(keep.get("unit_install"), keep.get("unit_limit"))
        periods, period_notes = _periods(keep, capacity, fuel_id, create_start=_use_create_start(members))
        notes.extend(period_notes)
        notes.extend(_merge_notes(members, mixed, both_blank))
        county = _county(keep.get("area3_name"), masters["counties"])
        grid = "isolated" if str(keep.get("area2_name") or "") == "離島" else "main"
        meters = []
        cluster_meters = set()
        attach_ids = set()
        for member in members:
            cluster_meters.update(_meter_set(member))
        for meter in sorted(cluster_meters):
            owner = (masters.get("purchase_meters") or {}).get(meter)
            if owner:
                attach_ids.add(int(owner))
                continue
            if meter in masters["meters"]:
                notes.append("重複電號")
                continue
            meters.append(meter)
        attach_unit_id = next(iter(attach_ids)) if len(attach_ids) == 1 else None
        if len(attach_ids) > 1:
            notes.append("重複電號")
        management_code, management_name = _plant_of(keep)
        wind_site = _wind_site(keep.get("unit_type4")) if vtech == "WT" else None
        load_links = []
        if int(keep.get("unit_type3") or 0) == GEN_BESS_TYPE3:
            for meter in keep.get("meters") or []:
                for load in load_index.get((keep.get("factory_id"), meter), []):
                    if load.get("gdis_unit_id") and _CODE.fullmatch(str(load.get("gdis_unit_number") or "")):
                        load_links.append(load)
        drafts.append(
            {
                "row": keep,
                "members": members,
                "management_code": management_code,
                "management_name": management_name,
                "fuel_id": fuel_id,
                "virtual_tech_id": masters["techs"].get(vtech) if vtech else None,
                "physical_tech_id": masters["techs"].get(ptech) if ptech else None,
                "wind_site": wind_site,
                "capacity": capacity,
                "periods": periods,
                "county": county,
                "grid": grid,
                "meters": meters,
                "notes": notes,
                "load_links": load_links,
                "attach_unit_id": attach_unit_id,
            }
        )
    return drafts, {"scoped": len(scoped), "loads": len(loads)}


def _dated_starts(drafts: list[dict]) -> dict[str, date]:
    starts: dict[str, list[date]] = defaultdict(list)
    for item in drafts:
        for p in item["periods"]:
            d = as_date(p.get("effective_from"))
            if d:
                starts[item["management_code"]].append(d)
        for key in ("merge_date", "commercial_date"):
            d = _day(item["row"].get(key))
            if d:
                starts[item["management_code"]].append(d)
    return {code: min(days) for code, days in starts.items() if days}


async def _ensure_plant(tx, masters: dict, code: str, name: str, start: date, county: Optional[str], grid: str) -> dict:
    del start
    found = masters["plants"].get(code)
    if found:
        return found
    location = await resolve_location(
        tx,
        {"county": county, "grid_county": county, "grid_county_reason": None},
    )
    if code == PURCHASE[0]:
        kind, ownership = "purchase", "ipp"
    elif code in ("DRE", "DPS"):
        kind, ownership = "office", "own"
    else:
        kind, ownership = "plant", "ipp"
    row = await tx.execute_returning(
        """
        INSERT INTO management (management_code, management_name, ownership, management_kind, sort_order, county, grid_county, grid_county_reason, grid_connection)
        VALUES (:c, :n, :ownership, :management_kind, 900, :county, :grid_county, :grid_county_reason, :g)
        RETURNING management_id, management_code, management_name
        """,
        {
            "c": code,
            "n": name,
            "g": grid,
            "ownership": ownership,
            "management_kind": kind,
            **location,
        },
    )
    masters["plants"][code] = row
    return row


async def agenerate_ipp_draft() -> dict:
    status = gdis_status()
    if not status["configured"]:
        raise ValueError("GDIS_NOT_CONFIGURED")
    rows, _meters = await asyncio.to_thread(fetch_draft_source)
    created = 0
    pending = 0
    skipped = 0
    plants_created = []
    async with db_manager.atransaction() as tx:
        await lock_regions(tx)
        masters = await _masters(tx)
        masters["purchase_meters"] = await _purchase_meter_owners(tx, rows)
        drafts, _meta = _build_candidates(rows, masters)
        drafts = [item for item in drafts if item["management_code"] != PURCHASE[0]]
        starts = _dated_starts(drafts)
        management_county: dict[str, Optional[str]] = {}
        plant_grid: dict[str, str] = {}
        for item in drafts:
            if item["management_code"] != PURCHASE[0] and item["management_code"] not in management_county:
                management_county[item["management_code"]] = item["county"]
                plant_grid[item["management_code"]] = item["grid"]
        needed = {PURCHASE[0]: PURCHASE[1]}
        for item in drafts:
            needed[item["management_code"]] = item["management_name"]
        for code, name in needed.items():
            before = code in masters["plants"]
            start = starts.get(code) or FALLBACK_START
            county = None if code == PURCHASE[0] else management_county.get(code)
            grid = "main" if code == PURCHASE[0] else plant_grid.get(code, "main")
            await _ensure_plant(tx, masters, code, name, start, county, grid)
            if not before:
                plants_created.append(code)

        used_meters = set(masters["meters"])
        period_batch: list[dict] = []
        link_batch: list[dict] = []
        meter_batch: list[dict] = []
        for item in drafts:
            if item.get("attach_unit_id"):
                await _attach_purchase_members(tx, masters, item, rows)
                created += 1
                if item["notes"]:
                    pending += 1
                continue
            plant = masters["plants"][item["management_code"]]
            periods = item["periods"]
            note = _note(item["notes"])
            pending_flag = bool(note)
            unit = await tx.execute_returning(
                """
                INSERT INTO unit (
                    management_id, unit_code, unit_name, review_pending, review_note, sort_order, tech_type_id, wind_site,
                    county, grid_county, grid_connection, primary_fuel_id
                )
                VALUES (:management_id, :code, :name, :pending, :note, 0, :tech, :wind, :county, :county, :grid, :fuel)
                RETURNING unit_id
                """,
                {
                    "management_id": plant["management_id"],
                    "code": item["row"]["gdis_unit_number"],
                    "name": str(item["row"].get("gdis_unit_name") or item["row"]["gdis_unit_number"])[:64],
                    "pending": pending_flag,
                    "note": note,
                    "tech": item["virtual_tech_id"],
                    "wind": item["wind_site"],
                    "county": item["county"],
                    "grid": item["grid"],
                    "fuel": item["fuel_id"],
                },
            )
            physical = await tx.execute_returning(
                """
                INSERT INTO physical_unit (unit_id, physical_code, physical_name, tech_type_id, sort_order)
                VALUES (:u, :c, :n, :t, 0)
                RETURNING physical_unit_id
                """,
                {
                    "u": unit["unit_id"],
                    "c": item["row"]["gdis_unit_number"],
                    "n": str(item["row"].get("gdis_unit_name") or item["row"]["gdis_unit_number"])[:64],
                    "t": item["physical_tech_id"],
                },
            )
            for p in periods:
                period_batch.append(
                    {
                        "u": physical["physical_unit_id"],
                        "f": as_date(p.get("effective_from")),
                        "t": as_date(p.get("effective_to")),
                        "s": p["status"],
                        "c": p["capacity_mw"],
                        "pf": p["primary_fuel_id"],
                    }
                )
            for member in item.get("members") or [item["row"]]:
                link_batch.append(
                    {
                        "gid": member["gdis_unit_id"],
                        "uid": unit["unit_id"],
                        "n": member.get("gdis_unit_name"),
                        "num": member["gdis_unit_number"],
                        "role": link_role_of(member),
                    }
                )
                masters["known_ids"].add(member["gdis_unit_id"])
                masters["known_numbers"].add(member["gdis_unit_number"])
            for load in item["load_links"]:
                if load["gdis_unit_id"] in masters["known_ids"] or load["gdis_unit_number"] in masters["known_numbers"]:
                    continue
                link_batch.append(
                    {
                        "gid": load["gdis_unit_id"],
                        "uid": unit["unit_id"],
                        "n": load.get("gdis_unit_name"),
                        "num": load["gdis_unit_number"],
                        "role": link_role_of(load),
                    }
                )
                masters["known_ids"].add(load["gdis_unit_id"])
                masters["known_numbers"].add(load["gdis_unit_number"])
            for meter in item["meters"]:
                if meter in used_meters:
                    continue
                meter_batch.append({"u": unit["unit_id"], "m": meter})
                used_meters.add(meter)
            created += 1
            if pending_flag:
                pending += 1
            masters["codes"].add(item["row"]["gdis_unit_number"])
        await tx.execute_many(
            """
            INSERT INTO physical_unit_period (
                physical_unit_id, effective_from, effective_to, status, capacity_mw, primary_fuel_id, secondary_fuel_id
            )
            VALUES (:u, :f, :t, :s, :c, :pf, NULL)
            """,
            period_batch,
        )
        await tx.execute_many(
            """
            INSERT INTO gdis_unit_link (gdis_unit_id, unit_id, link_role, gdis_unit_name, gdis_unit_number)
            VALUES (:gid, :uid, :role, :n, :num)
            """,
            link_batch,
        )
        await tx.execute_many(
            "INSERT INTO unit_meter (unit_id, elec_id) VALUES (:u, :m)",
            meter_batch,
        )
        skipped = max(0, len(drafts) - created)
    return {
        "created": created,
        "pending": pending,
        "skipped": skipped,
        "plants": plants_created,
    }


def _period_key(periods: list[dict]) -> list[tuple]:
    out = []
    for p in periods:
        out.append(
            (
                str(p.get("effective_from") or ""),
                str(p.get("effective_to") or ""),
                p.get("status"),
                None if p.get("capacity_mw") is None else round(float(p["capacity_mw"]), 6),
            )
        )
    return sorted(out)


async def async_ipp_diff() -> dict:
    status = gdis_status()
    if not status["configured"]:
        raise ValueError("GDIS_NOT_CONFIGURED")
    rows, _ = await asyncio.to_thread(fetch_draft_source)
    by_id = {r["gdis_unit_id"]: r for r in rows if r.get("gdis_unit_id") is not None}
    marked = 0
    missing = 0
    checked = 0
    async with db_manager.atransaction() as tx:
        masters = await _masters(tx)
        links = await tx.query(
            """
            SELECT l.gdis_unit_id, l.unit_id, l.gdis_unit_number, l.link_role, u.unit_code, u.unit_name,
                   u.review_pending, u.review_note, p.ownership, p.management_code, p.management_kind
            FROM gdis_unit_link l
            JOIN unit u ON u.unit_id = l.unit_id
            JOIN management p ON p.management_id = u.management_id
            WHERE l.link_role IN ('B', 'C', 'K') AND p.ownership = 'ipp' AND p.management_kind = 'plant'
            """
        )
        unit_ids = [int(link["unit_id"]) for link in links]
        physical_rows = []
        period_rows = []
        if unit_ids:
            physical_rows = await tx.query(
                """
                SELECT unit_id, physical_unit_id
                FROM physical_unit
                WHERE unit_id = ANY(CAST(string_to_array(:ids, ',') AS bigint[]))
                ORDER BY unit_id, physical_unit_id
                """,
                {"ids": ",".join(str(i) for i in unit_ids)},
            )
            physical_ids = [int(r["physical_unit_id"]) for r in physical_rows]
            if physical_ids:
                period_rows = await tx.query(
                    """
                    SELECT physical_unit_id, effective_from, effective_to, status, capacity_mw
                    FROM physical_unit_period
                    WHERE physical_unit_id = ANY(CAST(string_to_array(:ids, ',') AS bigint[]))
                    """,
                    {"ids": ",".join(str(i) for i in physical_ids)},
                )
        first_physical: dict[int, int] = {}
        for row in physical_rows:
            first_physical.setdefault(int(row["unit_id"]), int(row["physical_unit_id"]))
        periods_by_physical: dict[int, list[dict]] = {}
        for row in period_rows:
            periods_by_physical.setdefault(int(row["physical_unit_id"]), []).append(row)
        body_counts: dict[int, int] = defaultdict(int)
        for link in links:
            body_counts[int(link["unit_id"])] += 1
        updates: list[dict] = []
        for link in links:
            checked += 1
            gid = int(link["gdis_unit_id"])
            remote = by_id.get(gid)
            reasons = []
            merged_extra = (
                link.get("management_kind") == "purchase"
                and body_counts[int(link["unit_id"])] > 1
                and str(link.get("gdis_unit_number") or "") != str(link.get("unit_code") or "")
            )
            if remote is None:
                reasons.append("GDIS 已無此對照")
                missing += 1
            elif not merged_extra:
                remote_name = str(remote.get("gdis_unit_name") or "")[:64]
                if remote_name and remote_name != str(link.get("unit_name") or ""):
                    reasons.append("名稱與 GDIS 不同")
                fuel_code, _v, _p, _n = _mapping(remote)
                fuel_id = masters["fuels"].get(fuel_code) if fuel_code else None
                capacity = _kw_to_mw(remote.get("unit_install"), remote.get("unit_limit"))
                create_start = False
                if link.get("management_kind") == "purchase" and body_counts[int(link["unit_id"])] > 1:
                    siblings = [
                        by_id.get(int(item["gdis_unit_id"]))
                        for item in links
                        if int(item["unit_id"]) == int(link["unit_id"]) and item.get("link_role") in ("B", "C", "K")
                    ]
                    create_start = _use_create_start([row for row in siblings if row])
                expect, _notes = _periods(remote, capacity, fuel_id, create_start=create_start)
                pid = first_physical.get(int(link["unit_id"]))
                current = periods_by_physical.get(pid, []) if pid else []
                if _period_key(current) != _period_key(expect):
                    reasons.append("容量、日期或狀態與 GDIS 不同")
            if not reasons:
                continue
            note = _note(([link.get("review_note")] if link.get("review_note") else []) + reasons)
            updates.append({"n": note, "id": link["unit_id"]})
            marked += 1
        await tx.execute_many(
            """
            UPDATE unit SET review_pending = TRUE, review_note = :n, updated_at = now()
            WHERE unit_id = :id
            """,
            updates,
        )
    return {"checked": checked, "marked": marked, "missing": missing}


async def _purchase_meter_owners(tx, rows: list[dict]) -> dict[str, int]:
    owners: dict[str, int] = {}
    local = await tx.query(
        """
        SELECT um.elec_id, um.unit_id
        FROM unit_meter um
        JOIN unit u ON u.unit_id = um.unit_id
        JOIN management m ON m.management_id = u.management_id
        WHERE m.management_kind = 'purchase'
        """
    )
    for row in local:
        owners[str(row["elec_id"])] = int(row["unit_id"])
    links = await tx.query(
        """
        SELECT l.gdis_unit_id, l.unit_id
        FROM gdis_unit_link l
        JOIN unit u ON u.unit_id = l.unit_id
        JOIN management m ON m.management_id = u.management_id
        WHERE m.management_kind = 'purchase'
        """
    )
    by_gid = {int(r["gdis_unit_id"]): r for r in rows if r.get("gdis_unit_id") is not None}
    for link in links:
        remote = by_gid.get(int(link["gdis_unit_id"]))
        if not remote:
            continue
        for meter in _meter_set(remote):
            owners.setdefault(meter, int(link["unit_id"]))
    return owners


async def _rewrite_unit_from_keep(
    tx,
    masters: dict,
    unit_id: int,
    keep: dict,
    notes: list[str],
    members: Optional[list[dict]] = None,
) -> None:
    fuel_code, vtech, ptech, base_notes = _mapping(keep)
    fuel_id = masters["fuels"].get(fuel_code) if fuel_code else None
    capacity = _kw_to_mw(keep.get("unit_install"), keep.get("unit_limit"))
    periods, period_notes = _periods(keep, capacity, fuel_id, create_start=_use_create_start(members or [keep]))
    all_notes = list(dict.fromkeys([*base_notes, *period_notes, *notes]))
    county = _county(keep.get("area3_name"), masters["counties"])
    note = _note(all_notes)
    wind_site = _wind_site(keep.get("unit_type4")) if vtech == "WT" else None
    name = str(keep.get("gdis_unit_name") or keep["gdis_unit_number"])[:64]
    await tx.execute(
        """
        UPDATE unit
        SET unit_code = :code, unit_name = :name, review_pending = :pending, review_note = :note,
            tech_type_id = :tech, wind_site = :wind, primary_fuel_id = :fuel, secondary_fuel_id = NULL,
            county = :county, grid_county = :county, grid_county_reason = NULL, updated_at = now()
        WHERE unit_id = :id
        """,
        {
            "code": keep["gdis_unit_number"],
            "name": name,
            "pending": bool(note),
            "note": note,
            "tech": masters["techs"].get(vtech) if vtech else None,
            "wind": wind_site,
            "fuel": fuel_id,
            "county": county,
            "id": unit_id,
        },
    )
    physical = await tx.query(
        """
        SELECT physical_unit_id
        FROM physical_unit
        WHERE unit_id = :id
        ORDER BY physical_unit_id
        LIMIT 1
        """,
        {"id": unit_id},
    )
    if not physical:
        created = await tx.execute_returning(
            """
            INSERT INTO physical_unit (unit_id, physical_code, physical_name, tech_type_id, sort_order)
            VALUES (:u, :c, :n, :t, 0)
            RETURNING physical_unit_id
            """,
            {
                "u": unit_id,
                "c": keep["gdis_unit_number"],
                "n": name,
                "t": masters["techs"].get(ptech) if ptech else None,
            },
        )
        physical_id = int(created["physical_unit_id"])
    else:
        physical_id = int(physical[0]["physical_unit_id"])
        await tx.execute(
            """
            UPDATE physical_unit
            SET physical_code = :c, physical_name = :n, tech_type_id = :t, updated_at = now()
            WHERE physical_unit_id = :id
            """,
            {
                "c": keep["gdis_unit_number"],
                "n": name,
                "t": masters["techs"].get(ptech) if ptech else None,
                "id": physical_id,
            },
        )
    await tx.execute("DELETE FROM physical_unit_period WHERE physical_unit_id = :id", {"id": physical_id})
    if periods:
        await tx.execute_many(
            """
            INSERT INTO physical_unit_period (
                physical_unit_id, effective_from, effective_to, status, capacity_mw, primary_fuel_id, secondary_fuel_id
            )
            VALUES (:u, :f, :t, :s, :c, :pf, NULL)
            """,
            [
                {
                    "u": physical_id,
                    "f": as_date(p.get("effective_from")),
                    "t": as_date(p.get("effective_to")),
                    "s": p["status"],
                    "c": p["capacity_mw"],
                    "pf": p["primary_fuel_id"],
                }
                for p in periods
            ],
        )


async def _move_links_and_meters(tx, keep_id: int, drop_id: int, meters: list[str]) -> None:
    await tx.execute(
        "UPDATE gdis_unit_link SET unit_id = :keep, updated_at = now() WHERE unit_id = :drop",
        {"keep": keep_id, "drop": drop_id},
    )
    await tx.execute("DELETE FROM unit_meter WHERE unit_id = :id", {"id": drop_id})
    existing = {
        r["elec_id"]
        for r in await tx.query("SELECT elec_id FROM unit_meter WHERE unit_id = :id", {"id": keep_id})
    }
    for meter in meters:
        if meter in existing:
            continue
        taken = await tx.query("SELECT unit_id FROM unit_meter WHERE elec_id = :m", {"m": meter})
        if taken:
            continue
        await tx.execute(
            "INSERT INTO unit_meter (unit_id, elec_id) VALUES (:u, :m)",
            {"u": keep_id, "m": meter},
        )
        existing.add(meter)


async def _attach_purchase_members(tx, masters: dict, item: dict, rows: list[dict]) -> None:
    unit_id = int(item["attach_unit_id"])
    by_gid = {int(r["gdis_unit_id"]): r for r in rows if r.get("gdis_unit_id") is not None}
    links = await tx.query(
        "SELECT gdis_unit_id FROM gdis_unit_link WHERE unit_id = :id",
        {"id": unit_id},
    )
    members = []
    seen = set()
    for link in links:
        remote = by_gid.get(int(link["gdis_unit_id"]))
        if remote and int(remote["gdis_unit_id"]) not in seen:
            members.append(remote)
            seen.add(int(remote["gdis_unit_id"]))
    for member in item.get("members") or [item["row"]]:
        gid = int(member["gdis_unit_id"])
        if gid in seen:
            continue
        members.append(member)
        seen.add(gid)
        await tx.execute(
            """
            INSERT INTO gdis_unit_link (gdis_unit_id, unit_id, link_role, gdis_unit_name, gdis_unit_number)
            VALUES (:gid, :uid, :role, :n, :num)
            """,
            {
                "gid": gid,
                "uid": unit_id,
                "role": link_role_of(member),
                "n": member.get("gdis_unit_name"),
                "num": member["gdis_unit_number"],
            },
        )
    keep, mixed, both_blank = _pick_keep_row(members)
    notes = _merge_notes(members, mixed, both_blank)
    await _rewrite_unit_from_keep(tx, masters, unit_id, keep, notes, members)
    meters = sorted({meter for member in members for meter in _meter_set(member)})
    await _move_links_and_meters(tx, unit_id, unit_id, meters)


async def arewrite_purchase_pending() -> dict:
    status = gdis_status()
    if not status["configured"]:
        raise ValueError("GDIS_NOT_CONFIGURED")
    rows, _ = await asyncio.to_thread(fetch_draft_source)
    by_gid = {int(r["gdis_unit_id"]): r for r in rows if r.get("gdis_unit_id") is not None}
    rewritten = 0
    skipped = 0
    async with db_manager.atransaction() as tx:
        masters = await _masters(tx)
        pending = await tx.query(
            """
            SELECT u.unit_id
            FROM unit u
            JOIN management m ON m.management_id = u.management_id
            WHERE m.management_kind = 'purchase'
              AND (
                u.review_pending = TRUE
                OR NOT EXISTS (
                    SELECT 1
                    FROM physical_unit pu
                    JOIN physical_unit_period pup ON pup.physical_unit_id = pu.physical_unit_id
                    WHERE pu.unit_id = u.unit_id
                )
              )
            """
        )
        for item in pending:
            unit_id = int(item["unit_id"])
            links = await tx.query(
                """
                SELECT gdis_unit_id, link_role
                FROM gdis_unit_link
                WHERE unit_id = :id
                """,
                {"id": unit_id},
            )
            members = []
            seen = set()
            for link in links:
                if link.get("link_role") == "L":
                    continue
                remote = by_gid.get(int(link["gdis_unit_id"])) if link.get("gdis_unit_id") is not None else None
                if not remote or int(remote["gdis_unit_id"]) in seen:
                    continue
                members.append(remote)
                seen.add(int(remote["gdis_unit_id"]))
            if not members:
                skipped += 1
                continue
            keep, mixed, both_blank = _pick_keep_row(members)
            notes = _merge_notes(members, mixed, both_blank)
            await _rewrite_unit_from_keep(tx, masters, unit_id, keep, notes, members)
            rewritten += 1
    leftover = await db_manager.aquery(
        """
        SELECT COUNT(*) AS n
        FROM unit u
        JOIN management m ON m.management_id = u.management_id
        WHERE m.management_kind = 'purchase' AND u.review_pending = TRUE
        """
    )
    return {"rewritten": rewritten, "skipped": skipped, "pending": int(leftover[0]["n"]) if leftover else 0}


async def amerge_purchase_duplicate_meters() -> dict:
    status = gdis_status()
    if not status["configured"]:
        raise ValueError("GDIS_NOT_CONFIGURED")
    rows, _ = await asyncio.to_thread(fetch_draft_source)
    by_gid = {int(r["gdis_unit_id"]): r for r in rows if r.get("gdis_unit_id") is not None}
    merged = 0
    skipped = 0
    async with db_manager.atransaction() as tx:
        masters = await _masters(tx)
        links = await tx.query(
            """
            SELECT u.unit_id, u.review_note, l.gdis_unit_id, l.link_role
            FROM unit u
            JOIN management m ON m.management_id = u.management_id
            JOIN gdis_unit_link l ON l.unit_id = u.unit_id
            WHERE m.management_kind = 'purchase'
            """
        )
        unit_members: dict[int, list[dict]] = defaultdict(list)
        meter_units: dict[str, set[int]] = defaultdict(set)
        for link in links:
            uid = int(link["unit_id"])
            remote = by_gid.get(int(link["gdis_unit_id"]))
            if not remote:
                continue
            unit_members[uid].append(remote)
            if link.get("link_role") == "L":
                continue
            for meter in _meter_set(remote):
                meter_units[meter].add(uid)
        parent: dict[int, int] = {}

        def find(item: int) -> int:
            parent.setdefault(item, item)
            while parent[item] != item:
                parent[item] = parent[parent[item]]
                item = parent[item]
            return item

        def union(left: int, right: int) -> None:
            root_l, root_r = find(left), find(right)
            if root_l != root_r:
                parent[root_r] = root_l

        for uids in meter_units.values():
            ids = list(uids)
            if len(ids) < 2:
                continue
            for uid in ids[1:]:
                union(ids[0], uid)
        groups: dict[int, set[int]] = defaultdict(set)
        for uid in unit_members:
            groups[find(uid)].add(uid)
        for members_units in groups.values():
            if len(members_units) < 2:
                continue
            gdis_rows = []
            seen = set()
            meters: set[str] = set()
            for uid in members_units:
                for remote in unit_members.get(uid, []):
                    gid = int(remote["gdis_unit_id"])
                    if gid in seen:
                        continue
                    seen.add(gid)
                    if link_role_of(remote) == "L":
                        continue
                    gdis_rows.append(remote)
                    meters.update(_meter_set(remote))
            if len(gdis_rows) < 2:
                skipped += 1
                continue
            keep, mixed, both_blank = _pick_keep_row(gdis_rows)
            keep_unit = None
            for uid in members_units:
                if any(int(r["gdis_unit_id"]) == int(keep["gdis_unit_id"]) for r in unit_members.get(uid, [])):
                    keep_unit = uid
                    break
            if keep_unit is None:
                skipped += 1
                continue
            drop_ids = [uid for uid in members_units if uid != keep_unit]
            merge_notes = _merge_notes(gdis_rows, mixed, both_blank)
            await _rewrite_unit_from_keep(tx, masters, keep_unit, keep, merge_notes, gdis_rows)
            for drop_id in drop_ids:
                await _move_links_and_meters(tx, keep_unit, drop_id, sorted(meters))
                await tx.execute("DELETE FROM unit WHERE unit_id = :id", {"id": drop_id})
            await _move_links_and_meters(tx, keep_unit, keep_unit, sorted(meters))
            merged += 1
    return {"merged": merged, "skipped": skipped}


async def aremap_gdis_roles() -> dict:
    status = gdis_status()
    if not status["configured"]:
        raise ValueError("GDIS_NOT_CONFIGURED")
    rows, _ = await asyncio.to_thread(fetch_draft_source)
    by_gid = {int(r["gdis_unit_id"]): r for r in rows if r.get("gdis_unit_id") is not None}
    updated = 0
    missing = 0
    async with db_manager.atransaction() as tx:
        links = await tx.query("SELECT gdis_unit_id, link_role FROM gdis_unit_link")
        batch = []
        for link in links:
            remote = by_gid.get(int(link["gdis_unit_id"]))
            if not remote:
                missing += 1
                continue
            role = link_role_of(remote)
            if role == link.get("link_role"):
                continue
            batch.append({"gid": int(link["gdis_unit_id"]), "role": role})
        if batch:
            await tx.execute_many(
                """
                UPDATE gdis_unit_link
                SET link_role = :role, updated_at = now()
                WHERE gdis_unit_id = :gid
                """,
                batch,
            )
            updated = len(batch)
    return {"updated": updated, "missing": missing}


def purchase_scope_rows(rows: list[dict]) -> list[dict]:
    out = []
    for row in rows:
        if _is_provisional(row):
            if _is_own_flag(row):
                continue
            out.append(row)
            continue
        if not _in_scope(row):
            continue
        if int(row.get("unit_type3") or 0) == LOAD_TYPE3:
            continue
        if link_role_of(row) == "L":
            continue
        if _plant_of(row)[0] != PURCHASE[0]:
            continue
        out.append(row)
    return out


async def aresolve_link_role(gdis_unit_id: int) -> str:
    row = await asyncio.to_thread(fetch_gdis_unit_meta, gdis_unit_id)
    if not row:
        raise ValueError("GDIS_UNIT_NOT_FOUND")
    return link_role_of(row)
