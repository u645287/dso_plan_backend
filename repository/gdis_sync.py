"""GDIS 同步：只產生確認清單，確認後才寫入主檔。"""
from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from typing import Optional

from database.manager import db_manager
from repository.gdis_catalog import BESS_FUELS, DRE_FUELS
from repository.gdis_draft import (
    FALLBACK_START,
    PURCHASE,
    THERMAL_TYPE3,
    _cluster_purchase_leftovers,
    _county,
    _ensure_plant,
    _infer_other_mapping,
    _is_own_flag,
    _is_provisional,
    _kw_to_mw,
    _mapping,
    _masters,
    _meter_set,
    _period_key,
    _periods,
    _pick_keep_row,
    _plant_of,
    _site_name_key,
    _use_create_start,
    _wind_site,
    fetch_draft_source,
)
from repository.gdis_query import gdis_status
from repository.gdis_roles import link_role_of
from repository.periods import as_date
from repository.power_pages import page_bounds

KIND_LABEL = {
    "new": "新增",
    "attach": "掛對照",
    "diff": "差異",
    "merge": "合併",
    "plant": "電廠未對應",
    "manual": "待人工",
    "missing": "GDIS 已無此對照",
}
CONFIRMABLE = frozenset({"new", "attach", "diff", "merge"})
LIST_ONLY = frozenset({"plant", "manual", "missing"})
OWN_DRE_TYPE3 = frozenset({27, 30, 41, 3024, 3026, 3032})
OWN_BESS_TYPE3 = frozenset({10006, 10008})
IPP_BESS_LOAD = 3023
PUMP_LOAD = 16
_STORAGE_TAIL = re.compile(r"[_\-\s]*(用電|發電|負載)$")


def _iso(value) -> Optional[str]:
    day = as_date(value) if value not in (None, "") else None
    return day.isoformat() if day else None


def _storage_key(name) -> str:
    text = _STORAGE_TAIL.sub("", str(name or "").strip())
    return text.casefold()


def _payload_gdis_ids(payload: Optional[dict]) -> list[int]:
    ids: list[int] = []
    seen: set[int] = set()
    for link in (payload or {}).get("links") or []:
        if link.get("gdis_unit_id") is None:
            continue
        gid = int(link["gdis_unit_id"])
        if gid not in seen:
            seen.add(gid)
            ids.append(gid)
    attach = (payload or {}).get("attach_gdis_unit_id")
    if attach is not None:
        gid = int(attach)
        if gid not in seen:
            ids.append(gid)
    return ids


def _period_payload(periods: list[dict]) -> list[dict]:
    out = []
    for p in periods:
        out.append(
            {
                "effective_from": _iso(p.get("effective_from")),
                "effective_to": _iso(p.get("effective_to")),
                "status": p.get("status"),
                "capacity_mw": None if p.get("capacity_mw") is None else float(p["capacity_mw"]),
            }
        )
    return sorted(out, key=lambda p: (p["effective_from"] or "", p["effective_to"] or "", p["status"] or ""))


def _as_payload(value):
    if isinstance(value, str):
        import json

        return json.loads(value)
    return value


def _remote_payload(row: dict, extra: Optional[dict] = None) -> dict:
    bucket, code, name = scope_of(row)
    extra = extra or {}
    return {
        "unit_code": row.get("gdis_unit_number"),
        "unit_name": row.get("gdis_unit_name"),
        "county": row.get("area3_name"),
        "fuel_code": None,
        "capacity_mw": _kw_to_mw(row.get("unit_install"), row.get("unit_limit")),
        "periods": [],
        "meters": sorted(_meter_set(row)),
        "links": _link_payload([row]),
        "management_code": extra.get("management_code") or code or None,
        "management_name": extra.get("management_name") or name,
        "bucket": extra.get("bucket") or bucket,
        "unit_status": row.get("unit_status"),
    }


def _link_payload(rows: list[dict]) -> list[dict]:
    out = []
    for row in rows:
        out.append(
            {
                "gdis_unit_id": row.get("gdis_unit_id"),
                "gdis_unit_number": row.get("gdis_unit_number"),
                "gdis_unit_name": row.get("gdis_unit_name"),
                "link_role": row.get("link_role") or link_role_of(row),
            }
        )
    return sorted(out, key=lambda r: str(r.get("gdis_unit_number") or ""))


def scope_of(row: dict) -> tuple[str, str, str]:
    role = link_role_of(row)
    t3 = int(row["unit_type3"]) if row.get("unit_type3") not in (None, "") else None
    name = str(row.get("type3_name") or "")
    own = _is_own_flag(row)
    if role == "L" or t3 in (PUMP_LOAD, IPP_BESS_LOAD, 10008) or name in ("抽蓄負載", "電池購電負載", "電池自有負載"):
        if t3 == PUMP_LOAD or name == "抽蓄負載":
            return "plant", "", "電廠"
        if own or t3 == 10008 or name == "電池自有負載":
            return "office", "DPS", "供電處"
        return "purchase", PURCHASE[0], PURCHASE[1]
    fuel, vtech, _ptech, _notes = _mapping(row)
    if _is_provisional(row) and not fuel:
        fuel, vtech, _ptech = _infer_other_mapping(row)
    plant_code, plant_name = _plant_of(row)
    if t3 in THERMAL_TYPE3:
        if plant_code != PURCHASE[0]:
            return "plant", plant_code, plant_name
        return "plant", "", "電廠"
    if plant_code != PURCHASE[0]:
        return "plant", plant_code, plant_name
    if own:
        if t3 in OWN_DRE_TYPE3 or fuel in DRE_FUELS or vtech in ("WT", "PV", "GEO"):
            return "office", "DRE", "再生能源處"
        if t3 in OWN_BESS_TYPE3 or fuel in BESS_FUELS or vtech == "BESS":
            return "office", "DPS", "供電處"
        return "plant", "", "電廠"
    if _is_provisional(row):
        return "purchase", PURCHASE[0], PURCHASE[1]
    return "purchase", PURCHASE[0], PURCHASE[1]


def _keep_members(members: list[dict]) -> list[dict]:
    rest = [row for row in members if link_role_of(row) != "L"]
    return rest or list(members)


def _expected(members: list[dict], masters: dict) -> dict:
    keep, _mixed, _blank = _pick_keep_row(_keep_members(members))
    fuel_code, vtech, ptech, _notes = _mapping(keep)
    fuel_id = masters["fuels"].get(fuel_code) if fuel_code else None
    capacity = _kw_to_mw(keep.get("unit_install"), keep.get("unit_limit"))
    periods, _period_notes = _periods(keep, capacity, fuel_id, create_start=_use_create_start(members))
    meters = sorted({meter for member in members for meter in _meter_set(member)})
    bucket, management_code, management_name = scope_of(keep)
    return {
        "keep": keep,
        "members": members,
        "unit_code": keep["gdis_unit_number"],
        "unit_name": str(keep.get("gdis_unit_name") or keep["gdis_unit_number"])[:64],
        "fuel_id": fuel_id,
        "fuel_code": fuel_code,
        "tech_type_id": masters["techs"].get(vtech) if vtech else None,
        "physical_tech_id": masters["techs"].get(ptech) if ptech else None,
        "wind_site": _wind_site(keep.get("unit_type4")) if vtech == "WT" else None,
        "county": _county(keep.get("area3_name"), masters["counties"]),
        "capacity_mw": capacity,
        "periods": periods,
        "meters": meters,
        "links": members,
        "bucket": bucket,
        "management_code": management_code or PURCHASE[0],
        "management_name": management_name or PURCHASE[1],
    }


def _proposed_payload(expect: dict) -> dict:
    return {
        "unit_code": expect["unit_code"],
        "unit_name": expect["unit_name"],
        "county": expect["county"],
        "fuel_code": expect["fuel_code"],
        "capacity_mw": expect["capacity_mw"],
        "periods": _period_payload(expect["periods"]),
        "meters": expect["meters"],
        "links": _link_payload(expect["links"]),
        "management_code": expect.get("management_code"),
        "management_name": expect.get("management_name"),
        "bucket": expect.get("bucket"),
    }


def _current_payload(unit: dict) -> dict:
    return {
        "unit_code": unit.get("unit_code"),
        "unit_name": unit.get("unit_name"),
        "county": unit.get("county"),
        "fuel_code": unit.get("fuel_code"),
        "capacity_mw": unit.get("capacity_mw"),
        "periods": _period_payload(unit.get("periods") or []),
        "meters": sorted(unit.get("meters") or []),
        "links": _link_payload(unit.get("links") or []),
        "management_code": unit.get("management_code"),
        "management_name": unit.get("management_name"),
        "management_kind": unit.get("management_kind"),
    }


def _diff_fields(current: Optional[dict], proposed: Optional[dict]) -> list[str]:
    if not current or not proposed:
        return []
    fields = []
    for key in ("unit_code", "unit_name", "county", "fuel_code", "capacity_mw"):
        if (current.get(key) or None) != (proposed.get(key) or None):
            fields.append(key)
    if _period_compare_key(current.get("periods") or []) != _period_compare_key(proposed.get("periods") or []):
        fields.append("periods")
    if sorted(current.get("meters") or []) != sorted(proposed.get("meters") or []):
        fields.append("meters")
    current_ids = {int(r["gdis_unit_id"]) for r in current.get("links") or [] if r.get("gdis_unit_id") is not None}
    proposed_ids = {int(r["gdis_unit_id"]) for r in proposed.get("links") or [] if r.get("gdis_unit_id") is not None}
    if current_ids != proposed_ids:
        fields.append("links")
    return fields


def _period_compare_key(periods: list[dict]) -> list[tuple]:
    normalized = []
    for p in periods:
        normalized.append(
            {
                "effective_from": _iso(p.get("effective_from")),
                "effective_to": _iso(p.get("effective_to")),
                "status": p.get("status"),
                "capacity_mw": p.get("capacity_mw"),
            }
        )
    return _period_key(normalized)


def _same_master(unit: dict, expect: dict) -> bool:
    if str(unit.get("unit_code") or "") != str(expect["unit_code"]):
        return False
    if str(unit.get("unit_name") or "") != str(expect["unit_name"]):
        return False
    if (unit.get("county") or None) != (expect.get("county") or None):
        return False
    if (unit.get("fuel_id") or None) != (expect.get("fuel_id") or None):
        return False
    if _period_compare_key(unit.get("periods") or []) != _period_compare_key(expect["periods"]):
        return False
    return True


async def _load_units(tx) -> dict[int, dict]:
    units = await tx.query(
        """
        SELECT u.unit_id, u.unit_code, u.unit_name, u.county, u.primary_fuel_id AS fuel_id,
               f.fuel_code, u.tech_type_id, u.wind_site,
               m.management_code, m.management_name, m.management_kind
        FROM unit u
        JOIN management m ON m.management_id = u.management_id
        LEFT JOIN fuel f ON f.fuel_id = u.primary_fuel_id
        """
    )
    by_id = {
        int(row["unit_id"]): {
            **row,
            "unit_id": int(row["unit_id"]),
            "meters": [],
            "links": [],
            "periods": [],
            "capacity_mw": None,
        }
        for row in units
    }
    if not by_id:
        return by_id
    ids = ",".join(str(i) for i in by_id)
    meters = await tx.query(
        f"SELECT unit_id, elec_id FROM unit_meter WHERE unit_id = ANY(CAST(string_to_array(:ids, ',') AS bigint[]))",
        {"ids": ids},
    )
    for row in meters:
        by_id[int(row["unit_id"])]["meters"].append(str(row["elec_id"]))
    links = await tx.query(
        f"""
        SELECT unit_id, gdis_unit_id, gdis_unit_number, gdis_unit_name, link_role
        FROM gdis_unit_link
        WHERE unit_id = ANY(CAST(string_to_array(:ids, ',') AS bigint[]))
        """,
        {"ids": ids},
    )
    for row in links:
        by_id[int(row["unit_id"])]["links"].append(row)
    first_physical = {}
    physicals = await tx.query(
        f"""
        SELECT unit_id, physical_unit_id
        FROM physical_unit
        WHERE unit_id = ANY(CAST(string_to_array(:ids, ',') AS bigint[]))
        ORDER BY unit_id, physical_unit_id
        """,
        {"ids": ids},
    )
    for row in physicals:
        first_physical.setdefault(int(row["unit_id"]), int(row["physical_unit_id"]))
    period_by_physical = defaultdict(list)
    raw_periods = await tx.query(
        f"""
        SELECT physical_unit_id, effective_from, effective_to, status, capacity_mw
        FROM physical_unit_period
        WHERE physical_unit_id = ANY(CAST(string_to_array(:ids, ',') AS bigint[]))
        """,
        {"ids": ",".join(str(i) for i in first_physical.values()) or "0"},
    ) if first_physical else []
    for row in raw_periods:
        period_by_physical[int(row["physical_unit_id"])].append(row)
    for uid, unit in by_id.items():
        pid = first_physical.get(uid)
        unit["periods"] = period_by_physical.get(pid, []) if pid else []
        caps = [p.get("capacity_mw") for p in unit["periods"] if p.get("capacity_mw") is not None]
        unit["capacity_mw"] = float(caps[0]) if caps else None
    return by_id


def _item(
    kind: str,
    expect: Optional[dict],
    unit: Optional[dict],
    summary: str,
    extra: Optional[dict] = None,
    remote: Optional[dict] = None,
) -> dict:
    keep = (expect or {}).get("keep") or remote or {}
    proposed = None if expect is None else _proposed_payload(expect)
    if proposed is None and remote is not None:
        proposed = _remote_payload(remote, extra)
    current = None if unit is None else _current_payload(unit)
    payload_extra = {
        "confirmable": kind in CONFIRMABLE,
        "action": KIND_LABEL.get(kind, kind),
        "diffs": _diff_fields(current, proposed),
        "management_name": (expect or {}).get("management_name")
        or (unit or {}).get("management_name")
        or (extra or {}).get("management_name"),
        "bucket": (expect or {}).get("bucket") or (extra or {}).get("bucket"),
    }
    if extra:
        payload_extra.update(extra)
    if proposed is None:
        proposed = payload_extra
    else:
        proposed = {**proposed, **payload_extra}
    return {
        "item_kind": kind,
        "unit_id": None if unit is None else unit.get("unit_id"),
        "gdis_unit_id": keep.get("gdis_unit_id")
        or (((unit or {}).get("links") or [{}])[0].get("gdis_unit_id") if unit else None),
        "gdis_unit_number": (remote or {}).get("gdis_unit_number")
        or (expect or {}).get("unit_code")
        or (unit or {}).get("unit_code"),
        "unit_name": (remote or {}).get("gdis_unit_name")
        or (expect or {}).get("unit_name")
        or (unit or {}).get("unit_name"),
        "summary": summary[:500],
        "current_payload": current,
        "proposed_payload": proposed,
    }


def _match_owners(row: dict, units: dict[int, dict], meter_units: dict[str, set[int]], name_units: dict[str, set[int]]) -> set[int]:
    owners: set[int] = set()
    for meter in _meter_set(row):
        owners.update(meter_units.get(meter) or set())
    if owners:
        return owners
    bucket, code, _name = scope_of(row)
    if bucket == "office" and code == "DPS":
        key = _storage_key(row.get("gdis_unit_name"))
        if key:
            return set(name_units.get(key) or set())
    if bucket == "purchase" and _is_provisional(row):
        key = _site_name_key(row.get("gdis_unit_name"))
        if key:
            return set(name_units.get(f"purchase:{key}") or set())
    return set()


def _cluster_office_leftovers(rows: list[dict]) -> list[list[dict]]:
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
    name_owners: dict[str, list[int]] = defaultdict(list)
    for gid, row in by_id.items():
        find(gid)
        for meter in _meter_set(row):
            meter_owners[meter].append(gid)
        _bucket, code, _name = scope_of(row)
        if code == "DPS" and not _meter_set(row):
            key = _storage_key(row.get("gdis_unit_name"))
            if key:
                name_owners[key].append(gid)
    for gids in list(meter_owners.values()) + list(name_owners.values()):
        for gid in gids[1:]:
            union(gids[0], gid)
    groups: dict[int, list[dict]] = defaultdict(list)
    for gid, row in by_id.items():
        groups[find(gid)].append(row)
    return list(groups.values())


def _cluster_purchase_with_loads(rows: list[dict]) -> tuple[list[list[dict]], list[dict]]:
    loads = [row for row in rows if link_role_of(row) == "L"]
    body = [row for row in rows if link_role_of(row) != "L"]
    clusters = _cluster_purchase_leftovers(body) if body else []
    meter_cluster: dict[str, int] = {}
    for index, members in enumerate(clusters):
        for row in members:
            for meter in _meter_set(row):
                meter_cluster.setdefault(meter, index)
    unmatched_loads = []
    for load in loads:
        hit = None
        meters = _meter_set(load)
        owners = {meter_cluster[meter] for meter in meters if meter in meter_cluster}
        if len(owners) == 1:
            hit = next(iter(owners))
        if hit is None:
            unmatched_loads.append(load)
        else:
            clusters[hit].append(load)
    return clusters, unmatched_loads


async def ascan_gdis_sync() -> dict:
    status = gdis_status()
    if not status["configured"]:
        raise ValueError("GDIS_NOT_CONFIGURED")
    running = await db_manager.aquery(
        "SELECT batch_id FROM gdis_sync_batch WHERE status = 'running' LIMIT 1"
    )
    if running:
        raise ValueError("GDIS_SYNC_RUNNING")
    batch = await db_manager.aexecute_returning(
        """
        INSERT INTO gdis_sync_batch (status)
        VALUES ('running')
        RETURNING batch_id
        """
    )
    batch_id = int(batch["batch_id"]) if batch else None
    if batch_id is None:
        raise ValueError("GDIS_SYNC_FAILED")
    try:
        rows, _ = await asyncio.to_thread(fetch_draft_source)
        by_gid = {int(r["gdis_unit_id"]): r for r in rows if r.get("gdis_unit_id") is not None}
        items: list[dict] = []
        async with db_manager.atransaction() as tx:
            masters = await _masters(tx)
            units = await _load_units(tx)
            linked_ids = set()
            linked_numbers = set()
            work_units = {
                uid: unit
                for uid, unit in units.items()
                if unit.get("management_kind") in ("purchase", "office")
            }
            plant_units = {
                uid: unit
                for uid, unit in units.items()
                if unit.get("management_kind") == "plant"
            }
            meter_units: dict[str, set[int]] = defaultdict(set)
            name_units: dict[str, set[int]] = defaultdict(set)
            gid_unit: dict[int, int] = {}
            for unit in units.values():
                for link in unit["links"]:
                    if link.get("gdis_unit_id") is not None:
                        linked_ids.add(int(link["gdis_unit_id"]))
                        gid_unit[int(link["gdis_unit_id"])] = unit["unit_id"]
                    if link.get("gdis_unit_number"):
                        linked_numbers.add(str(link["gdis_unit_number"]).strip())
            for unit in work_units.values():
                for meter in unit["meters"]:
                    meter_units[meter].add(unit["unit_id"])
                if unit.get("management_code") == "DPS":
                    key = _storage_key(unit.get("unit_name"))
                    if key:
                        name_units[key].add(unit["unit_id"])
                if unit.get("management_kind") == "purchase":
                    key = _site_name_key(unit.get("unit_name"))
                    if key:
                        name_units[f"purchase:{key}"].add(unit["unit_id"])
                for link in unit["links"]:
                    remote = by_gid.get(int(link["gdis_unit_id"])) if link.get("gdis_unit_id") is not None else None
                    if remote:
                        for meter in _meter_set(remote):
                            meter_units[meter].add(unit["unit_id"])
                        if unit.get("management_code") == "DPS":
                            key = _storage_key(remote.get("gdis_unit_name") or link.get("gdis_unit_name"))
                            if key:
                                name_units[key].add(unit["unit_id"])
                    if unit.get("management_kind") == "purchase":
                        link_key = _site_name_key(link.get("gdis_unit_name"))
                        if link_key:
                            name_units[f"purchase:{link_key}"].add(unit["unit_id"])

            assigned: dict[int, int] = {}
            leftovers: list[dict] = []
            for row in rows:
                gid = row.get("gdis_unit_id")
                number = str(row.get("gdis_unit_number") or "").strip()
                if gid is None or not number:
                    continue
                gid = int(gid)
                if gid in linked_ids or number in linked_numbers:
                    continue
                bucket, code, label = scope_of(row)
                if bucket == "plant":
                    items.append(
                        _item(
                            "plant",
                            None,
                            None,
                            f"{number} {row.get('gdis_unit_name') or ''}：電廠未對應，請到機組畫面手動建檔或掛對照",
                            {"management_name": label or "電廠", "bucket": "plant", "unit_status": row.get("unit_status")},
                            remote=row,
                        )
                    )
                    continue
                owners = _match_owners(row, work_units, meter_units, name_units)
                if len(owners) > 1:
                    items.append(
                        _item(
                            "manual",
                            None,
                            None,
                            f"{number} {row.get('gdis_unit_name') or ''}：對到多部機組，請到機組畫面人工處理",
                            {
                                "management_name": label,
                                "bucket": bucket,
                                "candidates": [
                                    {"unit_id": uid, "unit_code": work_units[uid]["unit_code"], "unit_name": work_units[uid]["unit_name"]}
                                    for uid in sorted(owners)
                                ],
                            },
                            remote=row,
                        )
                    )
                    continue
                if len(owners) == 1:
                    assigned[gid] = next(iter(owners))
                    continue
                leftovers.append(row)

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

            for owners in meter_units.values():
                ids = [uid for uid in owners if uid in work_units]
                for uid in ids[1:]:
                    union(ids[0], uid)
            grouped_units: dict[int, set[int]] = defaultdict(set)
            for uid in work_units:
                grouped_units[find(uid)].add(uid)

            handled_gids: set[int] = set()
            for member_ids in grouped_units.values():
                member_units = [work_units[uid] for uid in member_ids]
                remotes = []
                seen = set()
                missing_by_unit: dict[int, list[dict]] = defaultdict(list)
                for unit in member_units:
                    for link in unit["links"]:
                        if link.get("gdis_unit_id") is None:
                            continue
                        gid = int(link["gdis_unit_id"])
                        remote = by_gid.get(gid)
                        if remote is None:
                            missing_by_unit[unit["unit_id"]].append(link)
                            continue
                        if gid not in seen:
                            remotes.append(remote)
                            seen.add(gid)
                            handled_gids.add(gid)
                attach_rows = []
                for gid, uid in assigned.items():
                    if uid in member_ids and gid not in seen:
                        attach_rows.append(by_gid[gid])
                        seen.add(gid)
                        handled_gids.add(gid)
                for uid, links in missing_by_unit.items():
                    unit = work_units[uid]
                    numbers = "、".join(str(link.get("gdis_unit_number") or link.get("gdis_unit_id")) for link in links)
                    items.append(
                        _item(
                            "missing",
                            None,
                            unit,
                            f"{unit['unit_code']} {unit['unit_name']}：GDIS 已無此對照（{numbers}），請到機組畫面人工刪除",
                            {"management_name": unit.get("management_name"), "bucket": unit.get("management_kind")},
                        )
                    )
                if len(member_units) > 1 and remotes:
                    expect = _expected(remotes + attach_rows, masters)
                    keep_unit = None
                    keep_gid = int(expect["keep"]["gdis_unit_id"])
                    for unit in member_units:
                        if any(int(link["gdis_unit_id"]) == keep_gid for link in unit["links"] if link.get("gdis_unit_id") is not None):
                            keep_unit = unit
                            break
                    if keep_unit is None:
                        keep_unit = member_units[0]
                    drop_codes = [u["unit_code"] for u in member_units if u["unit_id"] != keep_unit["unit_id"]]
                    items.append(
                        _item(
                            "merge",
                            expect,
                            keep_unit,
                            f"合併為 {expect['unit_code']} {expect['unit_name']}，併入 {'、'.join(drop_codes)}",
                            {"keep_unit_id": keep_unit["unit_id"], "unit_ids": [u["unit_id"] for u in member_units]},
                        )
                    )
                    continue
                if not member_units:
                    continue
                unit = member_units[0]
                if remotes:
                    expect = _expected(remotes, masters)
                    if not _same_master(unit, expect):
                        items.append(
                            _item(
                                "diff",
                                expect,
                                unit,
                                f"{unit['unit_code']} 與 GDIS 不同，確認後改為 {expect['unit_code']} {expect['unit_name']}",
                            )
                        )
                for remote in attach_rows:
                    role = link_role_of(remote)
                    provisional = "暫定" if _is_provisional(remote) else ""
                    action = f"掛上{ {'B': '發電', 'L': '用電', 'K': '轉直供', 'T': '暫定', 'C': '複循環組件'}.get(role, '對照') }"
                    attached = [by_gid[int(link["gdis_unit_id"])] for link in unit["links"] if link.get("gdis_unit_id") in by_gid] + [remote]
                    attach_expect = _expected(attached, masters)
                    attach_expect = {
                        **attach_expect,
                        "unit_code": unit["unit_code"],
                        "unit_name": unit["unit_name"],
                        "county": unit.get("county"),
                        "fuel_id": unit.get("fuel_id"),
                        "fuel_code": unit.get("fuel_code"),
                        "capacity_mw": unit.get("capacity_mw"),
                        "periods": unit.get("periods") or [],
                        "meters": sorted(set(unit.get("meters") or []) | set(_meter_set(remote))),
                    }
                    items.append(
                        _item(
                            "attach",
                            attach_expect,
                            unit,
                            f"{remote.get('gdis_unit_number')} {remote.get('gdis_unit_name') or ''}：{provisional}{action}到 {unit['unit_code']} {unit['unit_name']}",
                            {"rewrite_master": False, "attach_gdis_unit_id": remote.get("gdis_unit_id")},
                            remote=remote,
                        )
                    )

            for unit in plant_units.values():
                missing_links = [
                    link
                    for link in unit["links"]
                    if link.get("gdis_unit_id") is not None and int(link["gdis_unit_id"]) not in by_gid
                ]
                if missing_links:
                    items.append(
                        _item(
                            "missing",
                            None,
                            unit,
                            f"{unit['unit_code']} {unit['unit_name']}：GDIS 已無此對照，請到機組畫面人工刪除",
                            {"management_name": unit.get("management_name"), "bucket": "plant"},
                        )
                    )

            office_left = [row for row in leftovers if scope_of(row)[0] == "office" and int(row["gdis_unit_id"]) not in handled_gids]
            purchase_left = [row for row in leftovers if scope_of(row)[0] == "purchase" and int(row["gdis_unit_id"]) not in handled_gids]
            for members in _cluster_office_leftovers(office_left):
                loads_only = members and all(link_role_of(row) == "L" for row in members)
                if loads_only:
                    for row in members:
                        items.append(
                            _item(
                                "manual",
                                None,
                                None,
                                f"{row.get('gdis_unit_number')} {row.get('gdis_unit_name') or ''}：用電號對不到既有機組，請到機組畫面人工處理",
                                {"management_name": scope_of(row)[2], "bucket": "office"},
                                remote=row,
                            )
                        )
                    continue
                expect = _expected(members, masters)
                provisional = any(_is_provisional(row) for row in members)
                items.append(
                    _item(
                        "new",
                        expect,
                        None,
                        f"{'暫定' if provisional else '新增'} {expect['unit_code']} {expect['unit_name']}",
                    )
                )
            purchase_clusters, unmatched_loads = _cluster_purchase_with_loads(purchase_left)
            for members in purchase_clusters:
                expect = _expected(members, masters)
                provisional = any(_is_provisional(row) for row in members)
                items.append(
                    _item(
                        "new",
                        expect,
                        None,
                        f"{'暫定' if provisional else '新增'} {expect['unit_code']} {expect['unit_name']}",
                    )
                )
            for row in unmatched_loads:
                items.append(
                    _item(
                        "manual",
                        None,
                        None,
                        f"{row.get('gdis_unit_number')} {row.get('gdis_unit_name') or ''}：用電號對不到既有機組，請到機組畫面人工處理",
                        {"management_name": PURCHASE[1], "bucket": "purchase"},
                        remote=row,
                    )
                )

            await tx.execute(
                """
                UPDATE gdis_sync_item
                SET status = 'superseded'
                WHERE status = 'pending'
                """
            )
            if items:
                await tx.execute_many(
                    """
                    INSERT INTO gdis_sync_item (
                        batch_id, item_kind, status, unit_id, gdis_unit_id, gdis_unit_number, unit_name,
                        summary, current_payload, proposed_payload
                    )
                    VALUES (
                        :batch_id, :item_kind, 'pending', :unit_id, :gdis_unit_id, :gdis_unit_number, :unit_name,
                        :summary, :current_payload, :proposed_payload
                    )
                    """,
                    [{**item, "batch_id": batch_id} for item in items],
                )
            counts = defaultdict(int)
            for item in items:
                counts[item["item_kind"]] += 1
            message = "、".join(f"{KIND_LABEL[kind]} {counts[kind]}" for kind in KIND_LABEL)
            await tx.execute(
                """
                UPDATE gdis_sync_batch
                SET finished_at = now(), status = 'done',
                    new_count = :n, diff_count = :d, merge_count = :m, missing_count = :x,
                    attach_count = :a, plant_count = :p, manual_count = :u,
                    message = :msg
                WHERE batch_id = :id
                """,
                {
                    "n": counts["new"],
                    "d": counts["diff"],
                    "m": counts["merge"],
                    "x": counts["missing"],
                    "a": counts["attach"],
                    "p": counts["plant"],
                    "u": counts["manual"],
                    "msg": message,
                    "id": batch_id,
                },
            )
        return {
            "batch_id": batch_id,
            "new": counts["new"],
            "attach": counts["attach"],
            "diff": counts["diff"],
            "merge": counts["merge"],
            "plant": counts["plant"],
            "manual": counts["manual"],
            "missing": counts["missing"],
            "total": len(items),
        }
    except Exception as exc:
        await db_manager.aexecute(
            """
            UPDATE gdis_sync_batch
            SET finished_at = now(), status = 'failed', message = :msg
            WHERE batch_id = :id
            """,
            {"msg": str(exc)[:500], "id": batch_id},
        )
        raise


async def ascan_purchase_sync() -> dict:
    return await ascan_gdis_sync()


async def alatest_sync_summary() -> dict:
    rows = await db_manager.aquery(
        """
        SELECT batch_id, started_at, finished_at, status, new_count, diff_count, merge_count, missing_count,
               attach_count, plant_count, manual_count, message
        FROM gdis_sync_batch
        ORDER BY batch_id DESC
        LIMIT 1
        """
    )
    pending = await db_manager.aquery(
        "SELECT COUNT(*) AS n FROM gdis_sync_item WHERE status = 'pending'"
    )
    kind_rows = await db_manager.aquery(
        """
        SELECT item_kind, COUNT(*) AS n
        FROM gdis_sync_item
        WHERE status = 'pending'
        GROUP BY item_kind
        """
    )
    latest = rows[0] if rows else None
    pending_by_kind = {kind: 0 for kind in KIND_LABEL}
    for row in kind_rows:
        pending_by_kind[str(row["item_kind"])] = int(row["n"])
    return {
        "batch": latest,
        "pending": int(pending[0]["n"]) if pending else 0,
        "pending_by_kind": pending_by_kind,
        "configured": gdis_status()["configured"],
    }


async def alist_sync_items(page: int, page_size: int, q: str = "", kind: str = "") -> dict:
    conditions = ["status = 'pending'"]
    params: dict = {}
    if kind in KIND_LABEL:
        conditions.append("item_kind = :kind")
        params["kind"] = kind
    text = q.strip()
    if text:
        conditions.append(
            "(lower(COALESCE(gdis_unit_number, '')) LIKE :like OR lower(COALESCE(unit_name, '')) LIKE :like OR lower(COALESCE(summary, '')) LIKE :like OR CAST(gdis_unit_id AS text) LIKE :like)"
        )
        params["like"] = "%" + text.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    where = " AND ".join(conditions)
    total = int((await db_manager.aquery(f"SELECT COUNT(*) AS n FROM gdis_sync_item WHERE {where}", params))[0]["n"])
    page, offset = page_bounds(total, page, page_size)
    rows = await db_manager.aquery(
        f"""
        SELECT item_id, batch_id, item_kind, status, unit_id, gdis_unit_id, gdis_unit_number, unit_name,
               summary, current_payload, proposed_payload, error_message, created_at
        FROM gdis_sync_item
        WHERE {where}
        ORDER BY item_kind, gdis_unit_number, item_id
        LIMIT :limit OFFSET :offset
        """,
        {**params, "limit": page_size, "offset": offset},
    )
    for row in rows:
        row["item_kind_label"] = KIND_LABEL.get(row["item_kind"], row["item_kind"])
        row["current_payload"] = _as_payload(row.get("current_payload"))
        payload = _as_payload(row.get("proposed_payload")) or {}
        row["proposed_payload"] = payload
        row["management_name"] = payload.get("management_name")
        row["confirmable"] = bool(payload.get("confirmable", row["item_kind"] in CONFIRMABLE))
    summary = await alatest_sync_summary()
    return {
        "items": rows,
        "page": page,
        "page_size": page_size,
        "total": total,
        "overall": summary["pending"],
        "summary": summary,
    }


async def _stored_link_number(tx, unit_id: int, gid: int, number) -> Optional[str]:
    text = None if number in (None, "") else str(number).strip() or None
    if not text:
        return None
    taken = await tx.query(
        """
        SELECT unit_id
        FROM gdis_unit_link
        WHERE gdis_unit_number = :n AND gdis_unit_id <> :gid
        LIMIT 1
        """,
        {"n": text, "gid": gid},
    )
    if not taken:
        return text
    other_unit = taken[0].get("unit_id")
    if other_unit is not None and int(other_unit) == int(unit_id):
        return None
    raise ValueError("UNIT_NUMBER_TAKEN")


def _members_keep_first(expect: dict) -> list[dict]:
    keep_gid = int(expect["keep"]["gdis_unit_id"])
    members = list(expect["members"])
    members.sort(key=lambda row: 0 if int(row["gdis_unit_id"]) == keep_gid else 1)
    return members


async def _apply_links_and_meters(tx, unit_id: int, expect: dict, *, replace_meters: bool = True) -> None:
    existing_links = {
        int(r["gdis_unit_id"]): r
        for r in await tx.query(
            "SELECT gdis_unit_id, unit_id, link_role FROM gdis_unit_link WHERE unit_id = :id",
            {"id": unit_id},
        )
        if r.get("gdis_unit_id") is not None
    }
    for member in _members_keep_first(expect):
        gid = int(member["gdis_unit_id"])
        role = link_role_of(member)
        num = await _stored_link_number(tx, unit_id, gid, member.get("gdis_unit_number"))
        taken = await tx.query("SELECT unit_id FROM gdis_unit_link WHERE gdis_unit_id = :gid", {"gid": gid})
        if taken and taken[0].get("unit_id") not in (None, unit_id):
            await tx.execute(
                "UPDATE gdis_unit_link SET unit_id = :uid, link_role = :role, gdis_unit_name = :n, gdis_unit_number = :num, updated_at = now() WHERE gdis_unit_id = :gid",
                {"uid": unit_id, "role": role, "n": member.get("gdis_unit_name"), "num": num, "gid": gid},
            )
        elif gid in existing_links or taken:
            await tx.execute(
                """
                UPDATE gdis_unit_link
                SET unit_id = :uid, link_role = :role, gdis_unit_name = :n, gdis_unit_number = :num, updated_at = now()
                WHERE gdis_unit_id = :gid
                """,
                {"uid": unit_id, "role": role, "n": member.get("gdis_unit_name"), "num": num, "gid": gid},
            )
        else:
            await tx.execute(
                """
                INSERT INTO gdis_unit_link (gdis_unit_id, unit_id, link_role, gdis_unit_name, gdis_unit_number)
                VALUES (:gid, :uid, :role, :n, :num)
                """,
                {"gid": gid, "uid": unit_id, "role": role, "n": member.get("gdis_unit_name"), "num": num},
            )
    current_meters = {r["elec_id"] for r in await tx.query("SELECT elec_id FROM unit_meter WHERE unit_id = :id", {"id": unit_id})}
    if replace_meters:
        for meter in list(current_meters):
            if meter not in expect["meters"]:
                await tx.execute("DELETE FROM unit_meter WHERE unit_id = :id AND elec_id = :m", {"id": unit_id, "m": meter})
    for meter in expect["meters"]:
        taken = await tx.query("SELECT unit_id FROM unit_meter WHERE elec_id = :m", {"m": meter})
        if taken and int(taken[0]["unit_id"]) != unit_id:
            continue
        if meter not in current_meters:
            await tx.execute("INSERT INTO unit_meter (unit_id, elec_id) VALUES (:u, :m)", {"u": unit_id, "m": meter})


async def _create_unit(tx, masters: dict, expect: dict) -> int:
    code = expect.get("management_code") or PURCHASE[0]
    name = expect.get("management_name") or PURCHASE[1]
    plant = masters["plants"].get(code)
    if not plant:
        plant = await _ensure_plant(tx, masters, code, name, FALLBACK_START, expect.get("county"), "main")
        masters["plants"][code] = plant
    unit = await tx.execute_returning(
        """
        INSERT INTO unit (
            management_id, unit_code, unit_name, review_pending, review_note, sort_order, tech_type_id, wind_site,
            county, grid_county, grid_connection, primary_fuel_id
        )
        VALUES (:management_id, :code, :name, FALSE, NULL, 0, :tech, :wind, :county, :county, :grid, :fuel)
        RETURNING unit_id
        """,
        {
            "management_id": plant["management_id"],
            "code": expect["unit_code"],
            "name": expect["unit_name"],
            "tech": expect["tech_type_id"],
            "wind": expect["wind_site"],
            "county": expect["county"],
            "grid": "isolated" if str(expect["keep"].get("area2_name") or "") == "離島" else "main",
            "fuel": expect["fuel_id"],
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
            "c": expect["unit_code"],
            "n": expect["unit_name"],
            "t": expect["physical_tech_id"],
        },
    )
    if expect["periods"]:
        await tx.execute_many(
            """
            INSERT INTO physical_unit_period (
                physical_unit_id, effective_from, effective_to, status, capacity_mw, primary_fuel_id, secondary_fuel_id
            )
            VALUES (:u, :f, :t, :s, :c, :pf, NULL)
            """,
            [
                {
                    "u": physical["physical_unit_id"],
                    "f": as_date(p.get("effective_from")),
                    "t": as_date(p.get("effective_to")),
                    "s": p["status"],
                    "c": p["capacity_mw"],
                    "pf": p.get("primary_fuel_id"),
                }
                for p in expect["periods"]
            ],
        )
    await _apply_links_and_meters(tx, int(unit["unit_id"]), expect)
    return int(unit["unit_id"])


async def _confirm_one(tx, masters: dict, item: dict, rows_by_gid: dict[int, dict]) -> None:
    kind = item["item_kind"]
    payload = item.get("proposed_payload") or {}
    if kind in LIST_ONLY:
        raise ValueError("GDIS_SYNC_LIST_ONLY")
    members = []
    for link in payload.get("links") or []:
        remote = rows_by_gid.get(int(link["gdis_unit_id"])) if link.get("gdis_unit_id") is not None else None
        if remote:
            members.append(remote)
    if not members:
        raise ValueError("GDIS_UNIT_NOT_FOUND")
    expect = _expected(members, masters)
    expect["management_code"] = payload.get("management_code") or expect["management_code"]
    expect["management_name"] = payload.get("management_name") or expect["management_name"]
    if kind == "new":
        await _create_unit(tx, masters, expect)
        return
    unit_id = int(item["unit_id"])
    if kind == "attach":
        attach_gid = payload.get("attach_gdis_unit_id")
        attach_members = [rows_by_gid[int(attach_gid)]] if attach_gid and int(attach_gid) in rows_by_gid else members
        attach_expect = _expected(attach_members, masters)
        await _apply_links_and_meters(tx, unit_id, attach_expect, replace_meters=False)
        return
    if kind == "merge":
        unit_ids = [int(x) for x in (payload.get("unit_ids") or [])]
        keep_id = int(payload.get("keep_unit_id") or unit_id)
        for drop_id in unit_ids:
            if drop_id == keep_id:
                continue
            await tx.execute("UPDATE gdis_unit_link SET unit_id = :keep, updated_at = now() WHERE unit_id = :drop", {"keep": keep_id, "drop": drop_id})
            await tx.execute("DELETE FROM unit_meter WHERE unit_id = :id", {"id": drop_id})
            await tx.execute("DELETE FROM unit WHERE unit_id = :id", {"id": drop_id})
        unit_id = keep_id
    from repository.gdis_draft import _rewrite_unit_from_keep

    await _rewrite_unit_from_keep(tx, masters, unit_id, expect["keep"], [], members)
    await _apply_links_and_meters(tx, unit_id, expect)


async def aconfirm_sync_items(item_ids: list[int]) -> dict:
    if not item_ids:
        raise ValueError("GDIS_SYNC_EMPTY")
    status = gdis_status()
    if not status["configured"]:
        raise ValueError("GDIS_NOT_CONFIGURED")
    gids: list[int] = []
    seen: set[int] = set()
    placeholders = []
    params: dict = {}
    for i, item_id in enumerate(item_ids):
        key = f"id{i}"
        placeholders.append(f":{key}")
        params[key] = int(item_id)
    pending = await db_manager.aquery(
        f"""
        SELECT proposed_payload
        FROM gdis_sync_item
        WHERE status = 'pending' AND item_id IN ({", ".join(placeholders)})
        """,
        params,
    )
    for row in pending:
        payload = _as_payload(row.get("proposed_payload")) or {}
        for gid in _payload_gdis_ids(payload):
            if gid not in seen:
                seen.add(gid)
                gids.append(gid)
    rows, _ = await asyncio.to_thread(fetch_draft_source, gids)
    by_gid = {int(r["gdis_unit_id"]): r for r in rows if r.get("gdis_unit_id") is not None}
    confirmed = 0
    failed = 0
    async with db_manager.atransaction() as tx:
        masters = await _masters(tx, full=False)
        for item_id in item_ids:
            found = await tx.query(
                """
                SELECT item_id, item_kind, status, unit_id, proposed_payload
                FROM gdis_sync_item
                WHERE item_id = :id
                FOR UPDATE
                """,
                {"id": item_id},
            )
            if found:
                found[0]["proposed_payload"] = _as_payload(found[0].get("proposed_payload"))
            if not found or found[0]["status"] != "pending":
                failed += 1
                continue
            await tx.execute("SAVEPOINT gdis_confirm_item")
            try:
                await _confirm_one(tx, masters, found[0], by_gid)
                await tx.execute(
                    """
                    UPDATE gdis_sync_item
                    SET status = 'applied', applied_at = now(), error_message = NULL
                    WHERE item_id = :id
                    """,
                    {"id": item_id},
                )
                await tx.execute("RELEASE SAVEPOINT gdis_confirm_item")
                confirmed += 1
            except Exception as exc:
                await tx.execute("ROLLBACK TO SAVEPOINT gdis_confirm_item")
                failed += 1
                code = str(exc)
                message = {
                    "UNIT_NOT_FOUND": "機組不存在",
                    "GDIS_UNIT_NOT_FOUND": "GDIS 找不到這筆機組",
                    "PLANT_NOT_FOUND": "找不到管理單位",
                    "UNIT_NUMBER_TAKEN": "UnitNumber 已被其他機組使用",
                    "GDIS_SYNC_LIST_ONLY": "這筆只能列出，請到機組畫面處理",
                }.get(code, "確認失敗，這筆尚未寫入主檔")
                if "UniqueViolation" in code or "ux_gdis_unit_link_gdis_unit_number" in code:
                    message = "GDIS 對照號碼衝突，這筆尚未寫入主檔"
                await tx.execute(
                    "UPDATE gdis_sync_item SET error_message = :m WHERE item_id = :id",
                    {"m": message, "id": item_id},
                )
                await tx.execute("RELEASE SAVEPOINT gdis_confirm_item")
    return {"confirmed": confirmed, "failed": failed}
