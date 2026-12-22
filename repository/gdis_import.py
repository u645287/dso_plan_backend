"""把 GDIS JOIN 列歸併成本系統電廠／機組預覽。不寫資料庫。"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Optional

from repository.gdis_catalog import (
    CONTRACT_TYPE3,
    LOAD_TYPE3,
    as_int,
    canonical_site,
    is_own_registration,
    lookup_path,
    grouped_codes,
    merge_storage_plant,
    resolve_manager,
    resolve_plant,
    resolve_unit_plant,
)
from repository.xlsx_table import read_xlsx_table

EXCEL_EPOCH = datetime(1899, 12, 30)
JOIN_REQUIRED = (
    "FactoryID",
    "FactoryName",
    "UnitID",
    "UnitName",
    "UnitInstall",
    "UnitLimit",
    "UnitStatus",
    "UnitType1",
    "UnitType2",
    "UnitType3",
    "UnitType4",
)
AID_REQUIRED = ("機組名稱", "機組代號", "併聯日期", "商轉日期", "退休日期", "機組狀態")

GT_ST = re.compile(r"^(?P<prefix>.*?)(?P<kind>GT|ST)#(?P<num>\d+)$")
CC_NAME = re.compile(r"^(?P<prefix>.*?)CC#(?P<num>\d+)(?P<retired>舊)?$")
PUMP_GEN = re.compile(r"^(?P<name>.+)\(發\)$")
PUMP_LOAD = re.compile(r"^(?P<name>.+)\(抽\)$")
STORE_GEN = re.compile(r"^(?P<name>.+)_發電$")
STORE_LOAD = re.compile(r"^(?P<name>.+)_用電$")
SMALL_GREEN = re.compile(r"_小額綠電$")


def _blank(value) -> bool:
    return value in (None, "", "NULL", "None")


def parse_excel_date(value) -> Optional[date]:
    if _blank(value):
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    text = str(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return date.fromisoformat(text)
    try:
        serial = float(text)
    except ValueError:
        return None
    return (EXCEL_EPOCH + timedelta(days=serial)).date()


def parse_number(value) -> Optional[float]:
    if _blank(value):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def kw_to_mw(kw: float) -> float:
    return round(kw / 1000.0, 2)


def _row_get(row: dict, *names):
    for name in names:
        if name in row:
            return row[name]
    # JOIN 可能有重複欄名，xlsx 讀取會以後出現的覆蓋；FactoryID 取得到即可
    return None


def normalize_join_row(row: dict) -> dict:
    factory_id = as_int(_row_get(row, "FactoryID"))
    return {
        "factory_id": factory_id,
        "factory_name": str(_row_get(row, "FactoryName") or "").strip(),
        "unit_id": as_int(_row_get(row, "UnitID")),
        "unit_number": None if _blank(_row_get(row, "UnitNumber")) else str(_row_get(row, "UnitNumber")).strip(),
        "unit_name": str(_row_get(row, "UnitName") or "").strip(),
        "install_kw": parse_number(_row_get(row, "UnitInstall")) or 0.0,
        "limit_kw": parse_number(_row_get(row, "UnitLimit")) or 0.0,
        "status": as_int(_row_get(row, "UnitStatus")) or 0,
        "commercial": parse_excel_date(_row_get(row, "UnitCommercialDate")),
        "merge": parse_excel_date(_row_get(row, "UnitMergeDate")),
        "retire": parse_excel_date(_row_get(row, "UnitRetireDate")),
        "type1": as_int(_row_get(row, "UnitType1")),
        "type2": as_int(_row_get(row, "UnitType2")),
        "type3": as_int(_row_get(row, "UnitType3")),
        "type4": as_int(_row_get(row, "UnitType4")),
        "meter": None if _blank(_row_get(row, "UnitElectricityNumber")) else str(_row_get(row, "UnitElectricityNumber")).strip(),
    }


def classify_role(row: dict) -> str:
    name = row["unit_name"]
    t1, t3 = row["type1"], row["type3"]
    if t1 == 9999:
        return "T"
    if SMALL_GREEN.search(name) or (t3 in CONTRACT_TYPE3):
        return "K"
    if t3 in LOAD_TYPE3 or PUMP_LOAD.match(name) or STORE_LOAD.match(name) or name.endswith("_用電"):
        return "L"
    if GT_ST.match(name):
        return "C"
    return "B"


def capacity_choice(install_kw: float, limit_kw: float) -> tuple[Optional[float], bool, Optional[str]]:
    if install_kw > 0:
        return install_kw, False, "install"
    if limit_kw > 0:
        return limit_kw, True, "limit"
    return None, True, None


def build_periods(
    merge: Optional[date],
    commercial: Optional[date],
    retire: Optional[date],
    active: bool,
    capacity_mw: Optional[float],
    baseline: date,
) -> tuple[list[dict], list[str]]:
    reasons: list[str] = []
    if capacity_mw is None or capacity_mw <= 0:
        reasons.append("容量未定")
        return [], reasons
    if merge and commercial and commercial < merge:
        reasons.append("商轉日早於併聯日")
        return [], reasons

    periods: list[dict] = []
    end = None
    if not active:
        if retire:
            end = retire.isoformat()
        else:
            end = baseline.isoformat()
            reasons.append("停用但無除役日")

    if merge and commercial and merge < commercial:
        periods.append(
            {
                "effective_from": merge.isoformat(),
                "effective_to": commercial.isoformat(),
                "status": "test",
                "capacity_mw": capacity_mw,
            }
        )
        periods.append(
            {
                "effective_from": commercial.isoformat(),
                "effective_to": end,
                "status": "commercial",
                "capacity_mw": capacity_mw,
            }
        )
    elif commercial:
        periods.append(
            {
                "effective_from": commercial.isoformat(),
                "effective_to": end,
                "status": "commercial",
                "capacity_mw": capacity_mw,
            }
        )
    elif merge:
        periods.append(
            {
                "effective_from": merge.isoformat(),
                "effective_to": end,
                "status": "test",
                "capacity_mw": capacity_mw,
            }
        )
        reasons.append("商轉日待補")
    else:
        periods.append(
            {
                "effective_from": baseline.isoformat(),
                "effective_to": end,
                "status": "commercial",
                "capacity_mw": capacity_mw,
            }
        )
        reasons.append("併聯日與商轉日皆缺")
    return periods, reasons


def _clean_unit_number(value) -> Optional[str]:
    if value in (None, ""):
        return None
    text = str(value).strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", text):
        return text
    return None


def _pick_unit_number(members: list[dict], kind: str) -> Optional[str]:
    bodies = [m for m in members if m.get("role") in ("B", "C")]
    if kind == "ccgt":
        for member in bodies:
            name = SMALL_GREEN.sub("", member.get("unit_name") or "")
            hit = GT_ST.match(name)
            if hit and hit.group("kind") == "GT":
                number = _clean_unit_number(member.get("unit_number"))
                if number:
                    return number
    gen = next((m for m in bodies if m.get("role") == "B"), None)
    src = gen or (bodies[0] if bodies else None)
    if not src:
        return None
    return _clean_unit_number(src.get("unit_number"))


def _canonical_unit_name(name: str, kind: str) -> str:
    if kind == "ccgt":
        m = GT_ST.match(name)
        if m:
            prefix = m.group("prefix") or ""
            return f"{prefix}CC#{int(m.group('num'))}"
        m = CC_NAME.match(name)
        if m:
            retired = m.group("retired") or ""
            return f"{m.group('prefix')}CC#{int(m.group('num'))}{retired}"
    if kind == "pumped":
        m = PUMP_GEN.match(name) or PUMP_LOAD.match(name)
        if m:
            return f"{m.group('name')}抽蓄"
    if kind == "storage":
        m = STORE_GEN.match(name) or STORE_LOAD.match(name)
        if m:
            return m.group("name")
        return name.replace("_發電", "").replace("_用電", "")
    return name


def _group_key(row: dict, role: str, plant_code: str) -> str:
    name = row["unit_name"]
    body = SMALL_GREEN.sub("", name)
    m = GT_ST.match(body)
    if m:
        return f"cc:{plant_code}:{m.group('prefix')}CC#{int(m.group('num'))}"
    m = CC_NAME.match(body)
    if m:
        retired = m.group("retired") or ""
        return f"cc:{plant_code}:{m.group('prefix')}CC#{int(m.group('num'))}{retired}"
    m = PUMP_GEN.match(body) or PUMP_LOAD.match(body)
    if m:
        return f"pump:{plant_code}:{m.group('name')}"
    m = STORE_GEN.match(body) or STORE_LOAD.match(body)
    if m:
        return f"bess:{m.group('name')}"
    return f"u:{plant_code}:{body}"


def parse_join_bytes(data: bytes) -> list[dict]:
    rows = read_xlsx_table(data)
    if not rows:
        raise ValueError("JOIN_EMPTY")
    missing = [c for c in JOIN_REQUIRED if c not in rows[0]]
    if missing:
        raise ValueError("JOIN_COLUMNS")
    out = []
    for raw in rows:
        item = normalize_join_row(raw)
        if item["unit_id"] is None:
            continue
        out.append(item)
    return out


def parse_aid_bytes(data: bytes) -> dict[str, dict]:
    rows = read_xlsx_table(data)
    if not rows:
        return {}
    missing = [c for c in AID_REQUIRED if c not in rows[0]]
    if missing:
        raise ValueError("AID_COLUMNS")
    out = {}
    for raw in rows:
        name = str(raw.get("機組名稱") or "").strip()
        if not name:
            continue
        out[name] = {
            "unit_number": None if _blank(raw.get("機組代號")) else str(raw.get("機組代號")).strip(),
            "merge": parse_excel_date(raw.get("併聯日期")),
            "commercial": parse_excel_date(raw.get("商轉日期")),
            "retire": parse_excel_date(raw.get("退休日期")),
            "status": as_int(raw.get("機組狀態")),
        }
    return out


def build_preview(join_rows: list[dict], aid: dict[str, dict], baseline: Optional[date] = None) -> dict:
    baseline = baseline or date.today()
    own_rows = [r for r in join_rows if is_own_registration(r["type3"])]
    plants: dict[str, dict] = {}
    factory_maps: list[dict] = []
    storage_sites: dict[str, list[int]] = defaultdict(list)

    classified = []
    body_by_name: dict[str, dict] = {}
    for row in own_rows:
        path = lookup_path(row["type1"], row["type2"], row["type3"], row["type4"])
        plant = resolve_plant(row["factory_id"] or 0, row["factory_name"])
        plant = merge_storage_plant(plant, row["factory_name"])
        store = STORE_GEN.match(row["unit_name"]) or STORE_LOAD.match(row["unit_name"])
        if store:
            plant = {**plant, "plant_name": store.group("name")[:64], "grouped": True, "storage_site": store.group("name")}
        plant = resolve_unit_plant(plant, row["unit_name"], row["factory_name"])
        fuel = path[2] if path else None
        plant = resolve_manager(plant, fuel, row["unit_name"], row["factory_name"])
        if plant.get("storage_site"):
            storage_sites[plant["storage_site"]].append(row["factory_id"] or 0)
        role = classify_role(row)
        item = {**row, "path": path, "plant": plant, "role": role}
        classified.append(item)
        if role in ("B", "C"):
            body_by_name[SMALL_GREEN.sub("", row["unit_name"])] = item

    storage_code = {}
    for site, ids in storage_sites.items():
        if not ids:
            continue
        found = canonical_site(site)
        storage_code[site] = found["plant_code"] if found else f"BESS{min(ids)}"
    for item in classified:
        if item["role"] == "K":
            body = body_by_name.get(SMALL_GREEN.sub("", item["unit_name"]))
            if body:
                item["plant"] = body["plant"]
            elif str(item["plant"]["plant_code"]).startswith("F"):
                found = canonical_site(item["factory_name"], item["unit_name"])
                if found:
                    item["plant"] = {**item["plant"], **found}
        plant = item["plant"]
        site = plant.get("storage_site")
        if site and site in storage_code:
            found = canonical_site(site)
            plant = {
                **plant,
                "plant_code": storage_code[site],
                "plant_name": (found["plant_name"] if found else plant["plant_name"]),
            }
            fuel = item["path"][2] if item["path"] else None
            plant = resolve_manager(plant, fuel, item["unit_name"], item["factory_name"])
            item["plant"] = plant
        factory_maps.append(
            {
                "factory_id": item["factory_id"],
                "factory_name": item["factory_name"],
                "plant_code": plant["plant_code"],
                "plant_name": plant["plant_name"],
            }
        )

    groups: dict[str, list[dict]] = defaultdict(list)
    links: list[dict] = []
    reviews: list[dict] = []
    for item in classified:
        path = item["path"]
        reasons = []
        if path is None:
            reasons.append("未知分類代碼")
            item["role"] = "R"
        aid_row = aid.get(item["unit_name"])
        if aid_row:
            if aid_row["status"] is not None and aid_row["status"] != item["status"]:
                reasons.append("輔助清冊狀態不一致")
            if aid_row["merge"] and item["merge"] and aid_row["merge"] != item["merge"]:
                reasons.append("輔助清冊併聯日不一致")
            if aid_row["commercial"] and item["commercial"] and aid_row["commercial"] != item["commercial"]:
                reasons.append("輔助清冊商轉日不一致")
        item["reasons"] = reasons
        key = _group_key(item, item["role"], item["plant"]["plant_code"])
        groups[key].append(item)

    units: list[dict] = []
    used_codes: set[str] = set()
    unmatched: list[dict] = []
    for key, members in groups.items():
        bodies = [m for m in members if m["role"] in ("B", "C")]
        if not bodies:
            for m in members:
                unmatched.append(
                    {
                        "gdis_unit_id": m["unit_id"],
                        "unit_name": m["unit_name"],
                        "link_role": m["role"] if m["role"] != "B" else "R",
                        "reasons": m["reasons"] or ["沒有對應的實體機組本體"],
                    }
                )
                links.append(
                    {
                        "gdis_unit_id": m["unit_id"],
                        "unit_code": None,
                        "link_role": "R" if m["role"] in ("B", "C") else m["role"],
                        "factory_id": m["factory_id"],
                        "unit_name": m["unit_name"],
                        "unit_number": m["unit_number"],
                        "unit_type1": m["type1"],
                        "unit_type2": m["type2"],
                        "unit_type3": m["type3"],
                        "unit_type4": m["type4"],
                        "electricity_no": m["meter"],
                    }
                )
            continue
        seen_body = False
        for m in members:
            if m["role"] == "B":
                if seen_body:
                    m["role"] = "D"
                    m["reasons"] = sorted(set(m["reasons"] + ["重複登錄"]))
                else:
                    seen_body = True
        primary = bodies[0]
        path = next((m["path"] for m in members if m["path"]), None)
        op = path[0] if path else None
        fuel = path[2] if path else None
        plant_code = primary["plant"]["plant_code"]
        kind = op or ""
        unit_name = _canonical_unit_name(SMALL_GREEN.sub("", primary["unit_name"]), kind)
        reasons = sorted({r for m in members for r in m["reasons"]})

        cap_kw = 0.0
        used_limit = False
        dates = []
        active = False
        retire_dates = []
        if kind == "ccgt" and any(GT_ST.match(SMALL_GREEN.sub("", m["unit_name"])) for m in members):
            comps = [m for m in members if m["role"] == "C"]
            for m in comps:
                kw, flag, _src = capacity_choice(m["install_kw"], m["limit_kw"])
                if kw:
                    cap_kw += kw
                used_limit = used_limit or flag
                dates.append((m["merge"], m["commercial"]))
                active = active or m["status"] == 1
                if m["retire"]:
                    retire_dates.append(m["retire"])
            if len({(d[0], d[1]) for d in dates}) > 1:
                reasons.append("GT／ST 日期不一致")
            dated = [m for m in comps if m["merge"] or m["commercial"]]
            anchor = min(dated, key=lambda m: m["merge"] or m["commercial"]) if dated else (comps[0] if comps else primary)
            merge, commercial = anchor["merge"], anchor["commercial"]
        else:
            src = next((m for m in members if m["role"] == "B"), primary)
            kw, flag, _src = capacity_choice(src["install_kw"], src["limit_kw"])
            cap_kw = kw or 0.0
            used_limit = flag
            merge, commercial = src["merge"], src["commercial"]
            active = src["status"] == 1
            if src["retire"]:
                retire_dates.append(src["retire"])
            # 抽蓄／儲能以發電側為準
            gen = next((m for m in members if m["role"] == "B"), None)
            if gen:
                kw, flag, _src = capacity_choice(gen["install_kw"], gen["limit_kw"])
                cap_kw = kw or 0.0
                used_limit = flag
                merge, commercial = gen["merge"], gen["commercial"]
                active = gen["status"] == 1
                retire_dates = [gen["retire"]] if gen["retire"] else []

        if used_limit and cap_kw:
            reasons.append("容量改用 UnitLimit")
        capacity_mw = kw_to_mw(cap_kw) if cap_kw else None
        retire = min(retire_dates) if retire_dates else None
        periods, period_reasons = build_periods(merge, commercial, retire, active, capacity_mw, baseline)
        reasons.extend(period_reasons)
        if not path or not fuel:
            reasons.append("無法對應燃料")
        code = _pick_unit_number(members, kind)
        if not code:
            reasons.append("機組代號待補")
            code = str(primary["unit_id"])
        if code in used_codes:
            reasons.append("機組代號重複")
        review = bool(reasons)
        base_code = code
        n = 2
        while code in used_codes:
            suffix = f"-{n}"
            code = (base_code[: 32 - len(suffix)] + suffix)
            n += 1
        used_codes.add(code)

        unit = {
            "unit_code": code,
            "unit_name": unit_name[:64],
            "plant_code": plant_code,
            "ownership": "own",
            "fuel_code": fuel,
            "review_pending": review,
            "review_reasons": reasons,
            "capacity_mw": capacity_mw,
            "periods": periods,
            "gdis_unit_ids": [m["unit_id"] for m in members],
        }
        units.append(unit)
        for m in members:
            links.append(
                {
                    "gdis_unit_id": m["unit_id"],
                    "unit_code": code,
                    "link_role": m["role"],
                    "factory_id": m["factory_id"],
                    "unit_name": m["unit_name"],
                    "unit_number": m["unit_number"],
                    "unit_type1": m["type1"],
                    "unit_type2": m["type2"],
                    "unit_type3": m["type3"],
                    "unit_type4": m["type4"],
                    "electricity_no": m["meter"],
                }
            )
        if review:
            reviews.append({"unit_code": code, "unit_name": unit_name, "reasons": reasons})

    for unit in units:
        plant_code = unit["plant_code"]
        plant_name = next(
            (m["plant"]["plant_name"] for m in classified if m["plant"]["plant_code"] == plant_code),
            plant_code,
        )
        grouped = plant_code in grouped_codes()
        plants.setdefault(
            plant_code,
            {
                "plant_code": plant_code,
                "plant_name": plant_name,
                "ownership": "own",
                "grouped": grouped,
                "factory_ids": [],
                "factory_names": [],
            },
        )
    for item in factory_maps:
        plant = plants.get(item["plant_code"])
        if not plant:
            continue
        if item["factory_id"] not in plant["factory_ids"]:
            plant["factory_ids"].append(item["factory_id"])
            plant["factory_names"].append(item["factory_name"])

    for plant in plants.values():
        starts = [
            p["effective_from"]
            for u in units
            if u["plant_code"] == plant["plant_code"]
            for p in u["periods"]
        ]
        plant["periods"] = [{"effective_from": min(starts) if starts else baseline.isoformat(), "effective_to": None}]
        plant["unit_count"] = sum(1 for u in units if u["plant_code"] == plant["plant_code"])
        plant["needs_confirm"] = (not plant["grouped"]) or plant["plant_code"].startswith("F")

    units.sort(key=lambda u: (u["plant_code"], u["unit_code"]))
    plant_list = sorted(plants.values(), key=lambda p: p["plant_code"])
    return {
        "baseline": baseline.isoformat(),
        "join_count": len(join_rows),
        "own_link_count": len(own_rows),
        "plant_count": len(plant_list),
        "unit_count": len(units),
        "review_count": len(reviews),
        "plants": plant_list,
        "units": units,
        "links": links,
        "factory_maps": factory_maps,
        "reviews": reviews,
        "unmatched": unmatched,
        "unmatched_count": len(unmatched),
    }
