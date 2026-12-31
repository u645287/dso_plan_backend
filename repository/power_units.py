"""電源課機組管理：燃料、管理單位、虛擬機組，以及實體機組多段生效期間。"""
from __future__ import annotations

import asyncio
import re
import time
from datetime import date
from uuid import uuid4
from typing import Any, Optional

from sqlalchemy.exc import IntegrityError

from database.manager import db_manager
from repository.periods import (
    FAR_FUTURE,
    as_date,
    check_physical_periods,
    resolve_physical_periods,
)
from repository.regions import lock_regions, resolve_location

_METER = re.compile(r"^[0-9A-Za-z_-]{1,32}$")
_GDIS_UNIT_NUMBER = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
LINK_ROLES = ("B", "C", "L", "K", "T")
BODY_ROLES = ("B", "C", "K")

_FUEL_COLS = """
    fuel_id, fuel_code, fuel_name, category, stack_order, outage_exempt,
    light_color, dark_color, light_opacity, dark_opacity, hatched
"""


def _period_out(row: dict) -> dict:
    out = {
        "effective_from": str(row["effective_from"]) if row.get("effective_from") else None,
        "effective_to": str(row["effective_to"]) if row.get("effective_to") else None,
    }
    if "status" in row:
        out["status"] = row["status"]
        if row.get("capacity_mw") is not None:
            out["capacity_mw"] = float(row["capacity_mw"])
    if "primary_fuel_id" in row:
        out["primary_fuel_id"] = row["primary_fuel_id"]
        out["secondary_fuel_id"] = row.get("secondary_fuel_id")
        out["primary_fuel_code"] = row.get("primary_fuel_code")
        out["primary_fuel_name"] = row.get("primary_fuel_name")
        out["secondary_fuel_name"] = row.get("secondary_fuel_name")
        out["stack_order"] = int(row["stack_order"]) if row.get("stack_order") is not None else 0
        out["light_color"] = row.get("light_color")
        out["light_opacity"] = int(row["light_opacity"]) if row.get("light_opacity") is not None else 100
        out["hatched"] = bool(row.get("hatched"))
        out["outage_exempt"] = bool(row.get("outage_exempt"))
    return out


def _covers(period: dict, day: date) -> bool:
    start = as_date(period.get("effective_from"))
    end = as_date(period.get("effective_to")) or FAR_FUTURE
    return (start is None or start <= day) and day < end


def display_period(periods: list[dict], day: date, management_periods: Optional[list[dict]] = None) -> Optional[dict]:
    """優先取涵蓋當日的那段；否則取下一段，再否則取最近一段。起日空白從最早開始。"""
    del management_periods
    resolved = resolve_physical_periods(periods)
    for period in resolved:
        if _covers(period, day):
            return period
    future = [p for p in resolved if as_date(p.get("effective_from")) and as_date(p["effective_from"]) > day]
    if future:
        return min(future, key=lambda p: as_date(p["effective_from"]))
    past = [
        p
        for p in resolved
        if as_date(p.get("effective_from")) is None or as_date(p["effective_from"]) <= day
    ]
    if past:
        return max(past, key=lambda p: as_date(p.get("effective_from")) or date.min)
    return None


_EMPTY_FUEL = {
    "primary_fuel_id": None,
    "primary_fuel_code": None,
    "primary_fuel_name": None,
    "secondary_fuel_id": None,
    "secondary_fuel_name": None,
    "stack_order": 9999,
    "light_color": "#D6CFBD",
    "light_opacity": 100,
    "hatched": False,
    "outage_exempt": False,
}


def apply_fuel_snapshot(unit: dict, period: Optional[dict]) -> None:
    if not period:
        unit.update(_EMPTY_FUEL)
        return
    unit["primary_fuel_id"] = period.get("primary_fuel_id")
    unit["primary_fuel_code"] = period.get("primary_fuel_code")
    unit["primary_fuel_name"] = period.get("primary_fuel_name")
    unit["secondary_fuel_id"] = period.get("secondary_fuel_id")
    unit["secondary_fuel_name"] = period.get("secondary_fuel_name")
    unit["stack_order"] = int(period["stack_order"]) if period.get("stack_order") is not None else 9999
    unit["light_color"] = period.get("light_color") or "#D6CFBD"
    unit["light_opacity"] = int(period.get("light_opacity") or 100)
    unit["hatched"] = bool(period.get("hatched"))
    unit["outage_exempt"] = bool(period.get("outage_exempt"))


# ---------- 燃料 ----------

_MASTER_TTL = 30.0
_master_cache: dict[str, tuple[float, list[dict]]] = {}


def _bust_master(key: str) -> None:
    _master_cache.pop(key, None)


def _cached_master(key: str) -> list[dict] | None:
    hit = _master_cache.get(key)
    if hit and time.monotonic() - hit[0] < _MASTER_TTL:
        return [dict(row) for row in hit[1]]
    return None


async def alist_fuels() -> list[dict]:
    cached = _cached_master("fuels")
    if cached is not None:
        return cached
    rows = await db_manager.aquery(
        f"""
        SELECT {_FUEL_COLS},
               (SELECT count(*) FROM unit u
                WHERE u.primary_fuel_id = f.fuel_id OR u.secondary_fuel_id = f.fuel_id) AS unit_count
        FROM fuel f
        ORDER BY stack_order, fuel_code
        """
    )
    for r in rows:
        r["unit_count"] = int(r["unit_count"])
    _master_cache["fuels"] = (time.monotonic(), rows)
    return rows


async def acreate_fuel(data: dict) -> dict:
    exists = await db_manager.aquery("SELECT 1 FROM fuel WHERE fuel_code = :code", {"code": data["fuel_code"]})
    if exists:
        raise ValueError("FUEL_EXISTS")
    _bust_master("fuels")
    return await db_manager.aexecute_returning(
        f"""
        INSERT INTO fuel (
            fuel_code, fuel_name, category, stack_order, outage_exempt,
            light_color, dark_color, light_opacity, dark_opacity, hatched
        )
        VALUES (:fuel_code, :fuel_name, :category, :stack_order, :outage_exempt,
                :light_color, :dark_color, :light_opacity, :dark_opacity, :hatched)
        RETURNING {_FUEL_COLS}
        """,
        data,
    )


async def aupdate_fuel(fuel_id: str, data: dict) -> dict:
    async with db_manager.atransaction() as tx:
        rows = await tx.query("SELECT 1 FROM fuel WHERE fuel_id = :id FOR UPDATE", {"id": fuel_id})
        if not rows:
            raise ValueError("FUEL_NOT_FOUND")
        exists = await tx.query(
            "SELECT 1 FROM fuel WHERE fuel_code = :code AND fuel_id <> :id",
            {"code": data["fuel_code"], "id": fuel_id},
        )
        if exists:
            raise ValueError("FUEL_EXISTS")
        row = await tx.execute_returning(
            f"""
            UPDATE fuel SET
                fuel_code = :fuel_code, fuel_name = :fuel_name, category = :category, stack_order = :stack_order,
                outage_exempt = :outage_exempt, light_color = :light_color, dark_color = :dark_color,
                light_opacity = :light_opacity, dark_opacity = :dark_opacity, hatched = :hatched,
                updated_at = now()
            WHERE fuel_id = :fuel_id
            RETURNING {_FUEL_COLS}
            """,
            {**data, "fuel_id": fuel_id},
        )
    _bust_master("fuels")
    return row


async def adelete_fuel(fuel_id: str) -> dict:
    async with db_manager.atransaction() as tx:
        rows = await tx.query("SELECT fuel_code FROM fuel WHERE fuel_id = :id FOR UPDATE", {"id": fuel_id})
        if not rows:
            raise ValueError("FUEL_NOT_FOUND")
        used = await tx.query(
            """
            SELECT 1 FROM unit
            WHERE primary_fuel_id = :id OR secondary_fuel_id = :id
            UNION ALL
            SELECT 1 FROM physical_unit_period
            WHERE primary_fuel_id = :id OR secondary_fuel_id = :id
            LIMIT 1
            """,
            {"id": fuel_id},
        )
        if used:
            raise ValueError("FUEL_IN_USE")
        await tx.execute("DELETE FROM fuel WHERE fuel_id = :id", {"id": fuel_id})
        deleted = rows[0]
    _bust_master("fuels")
    return deleted


# ---------- 管理單位 ----------


def _id_list(ids: list) -> str:
    return ",".join(str(int(i)) for i in ids)


async def alist_management(management_ids: Optional[list[int]] = None, include_counts: bool = True) -> list[dict]:
    if management_ids is not None and not management_ids:
        return []
    params = {"ids": _id_list(management_ids)} if management_ids is not None else None
    where = "WHERE p.management_id = ANY(CAST(string_to_array(:ids, ',') AS bigint[]))" if params else ""
    if include_counts:
        count_filter = "WHERE management_id = ANY(CAST(string_to_array(:ids, ',') AS bigint[]))" if params else ""
        count_sql = "COALESCE(c.unit_count, 0)"
        count_join = f"""LEFT JOIN (
            SELECT management_id, count(*) AS unit_count FROM unit {count_filter} GROUP BY management_id
        ) c ON c.management_id = p.management_id"""
    else:
        count_sql = "0"
        count_join = ""
    plants = await db_manager.aquery(
        f"""
        SELECT p.management_id, p.management_code, p.management_name, p.ownership, p.management_kind, p.sort_order,
               p.county, p.grid_county, p.grid_county_reason, p.grid_connection,
               {count_sql} AS unit_count
        FROM management p
        {count_join}
        {where}
        ORDER BY p.sort_order, p.management_code
        """,
        params,
    )
    for p in plants:
        p["unit_count"] = int(p["unit_count"])
    return plants


def _normalize_kind_ownership(kind: str, ownership: Optional[str], *, creating: bool) -> tuple[str, str]:
    kind = str(kind or "plant")
    if kind == "purchase" or creating and kind not in ("plant", "office"):
        raise ValueError("PLANT_PURCHASE_LOCKED" if kind == "purchase" else "PLANT_KIND_INVALID")
    if kind not in ("plant", "office"):
        raise ValueError("PLANT_KIND_INVALID")
    if kind == "office":
        return kind, "own"
    return kind, ownership if ownership in ("own", "ipp") else "own"


async def acreate_management(data: dict) -> dict:
    async with db_manager.atransaction() as tx:
        await lock_regions(tx)
        location = await resolve_location(tx, data)
        if str(data.get("management_code") or "").upper() == "PURCHASE":
            raise ValueError("PLANT_PURCHASE_LOCKED")
        kind, ownership = _normalize_kind_ownership(
            data.get("management_kind") or "plant", data.get("ownership"), creating=True
        )
        exists = await tx.query("SELECT 1 FROM management WHERE management_code = :c", {"c": data["management_code"]})
        if exists:
            raise ValueError("PLANT_EXISTS")
        row = await tx.execute_returning(
            """
            INSERT INTO management (management_code, management_name, ownership, management_kind, sort_order, county, grid_county, grid_county_reason, grid_connection)
            VALUES (:management_code, :management_name, :ownership, :management_kind, :sort_order, :county, :grid_county, :grid_county_reason, :grid_connection)
            RETURNING management_id, management_code, management_name, ownership, management_kind, sort_order, county, grid_county, grid_county_reason, grid_connection
            """,
            {**{k: data[k] for k in ("management_code", "management_name", "sort_order")},
             "ownership": ownership, "management_kind": kind, **location,
             "grid_connection": data.get("grid_connection") or "main"},
        )
        return row


async def aupdate_management(management_id: str, data: dict) -> dict:
    async with db_manager.atransaction() as tx:
        await lock_regions(tx)
        found = await tx.query(
            """
            SELECT management_code, county, grid_county, grid_county_reason, grid_connection, management_kind, ownership
            FROM management WHERE management_id = :id FOR UPDATE
            """,
            {"id": management_id},
        )
        if not found:
            raise ValueError("PLANT_NOT_FOUND")
        management_code = data.get("management_code") or found[0]["management_code"]
        purchase = found[0]["management_kind"] == "purchase"
        if purchase:
            management_code = found[0]["management_code"]
            kind, ownership = "purchase", "ipp"
        else:
            requested = data.get("management_kind") or found[0]["management_kind"]
            if requested == "purchase":
                raise ValueError("PLANT_PURCHASE_LOCKED")
            kind, ownership = _normalize_kind_ownership(
                requested, data.get("ownership") or found[0]["ownership"], creating=False
            )
        duplicate = await tx.query(
            "SELECT 1 FROM management WHERE management_code = :c AND management_id <> :id",
            {"c": management_code, "id": management_id},
        )
        if duplicate:
            raise ValueError("PLANT_EXISTS")
        location = await resolve_location(tx, data, found[0])
        try:
            row = await tx.execute_returning(
                """
                UPDATE management SET management_code = :management_code, management_name = :management_name, ownership = :ownership,
                    management_kind = :management_kind, sort_order = :sort_order, county = :county, grid_county = :grid_county,
                    grid_county_reason = :grid_county_reason, grid_connection = :grid_connection, updated_at = now()
                WHERE management_id = :management_id
                RETURNING management_id, management_code, management_name, ownership, management_kind, sort_order,
                          county, grid_county, grid_county_reason, grid_connection
                """,
                {
                    "management_name": data["management_name"],
                    "ownership": ownership,
                    "management_kind": kind,
                    "sort_order": data["sort_order"],
                    **location,
                    "grid_connection": data.get("grid_connection") or found[0]["grid_connection"],
                    "management_code": management_code,
                    "management_id": management_id,
                },
            )
        except IntegrityError as exc:
            diag = getattr(getattr(exc, "orig", None), "diag", None)
            if getattr(diag, "constraint_name", None) in (
                "management_management_code_key",
                "plant_plant_code_key",
            ):
                raise ValueError("PLANT_EXISTS") from exc
            raise
        return row


async def adelete_management(management_id: str) -> dict:
    async with db_manager.atransaction() as tx:
        rows = await tx.query(
            "SELECT management_code, management_kind FROM management WHERE management_id = :id FOR UPDATE",
            {"id": management_id},
        )
        if not rows:
            raise ValueError("PLANT_NOT_FOUND")
        if rows[0]["management_kind"] == "purchase":
            raise ValueError("PLANT_PURCHASE_LOCKED")
        used = await tx.query("SELECT 1 FROM unit WHERE management_id = :id LIMIT 1", {"id": management_id})
        if used:
            raise ValueError("PLANT_IN_USE")
        await tx.execute("DELETE FROM management WHERE management_id = :id", {"id": management_id})
        return rows[0]


# ---------- 機組 ----------


class PeriodConflict(ValueError):
    def __init__(self, code: str, items: list[str]):
        super().__init__(code)
        self.items = items


_UNIT_SQL = """
SELECT u.unit_id, u.unit_code, u.unit_name, u.sort_order, u.management_id,
       u.review_pending, u.review_note, u.tech_type_id,
       u.county, u.grid_county, u.grid_county_reason, u.grid_connection, u.wind_site,
       u.primary_fuel_id, u.secondary_fuel_id,
       pf.fuel_code AS primary_fuel_code, pf.fuel_name AS primary_fuel_name, pf.stack_order,
       pf.light_color, pf.light_opacity, pf.hatched, pf.outage_exempt,
       sf.fuel_name AS secondary_fuel_name,
       tt.type_code AS tech_type_code, tt.type_name AS tech_type_name,
       p.management_code, p.management_name, p.ownership AS management_ownership, p.management_kind AS management_kind, p.sort_order AS management_sort
FROM unit u
JOIN management p ON p.management_id = u.management_id
LEFT JOIN unit_tech_type tt ON tt.tech_type_id = u.tech_type_id
LEFT JOIN fuel pf ON pf.fuel_id = u.primary_fuel_id
LEFT JOIN fuel sf ON sf.fuel_id = u.secondary_fuel_id
"""

async def alist_units(unit_id: Optional[str] = None, unit_ids: Optional[list[int]] = None) -> list[dict]:
    if unit_ids is not None and not unit_ids:
        return []
    where = "WHERE u.unit_id = :id" if unit_id else ""
    params = {"id": unit_id} if unit_id else None
    if unit_ids is not None:
        where = "WHERE u.unit_id = ANY(CAST(string_to_array(:ids, ',') AS bigint[]))"
        params = {"ids": _id_list(unit_ids)}
    units = await db_manager.aquery(
        f"{_UNIT_SQL} {where} ORDER BY p.sort_order, p.management_code, u.sort_order, u.unit_code", params
    )
    filtered = bool(unit_id) or unit_ids is not None
    if filtered and not units:
        return []
    child_params = {"ids": _id_list([u["unit_id"] for u in units])} if filtered else None
    child_filter = "unit_id = ANY(CAST(string_to_array(:ids, ',') AS bigint[]))" if filtered else "TRUE"
    today = date.today()
    meters, links, physical = await asyncio.gather(
        db_manager.aquery(
            f"SELECT unit_id, elec_id FROM unit_meter WHERE {child_filter} ORDER BY elec_id", child_params
        ),
        db_manager.aquery(
            f"""
            SELECT unit_id, gdis_unit_id, gdis_unit_number, link_role, gdis_unit_name
            FROM gdis_unit_link
            WHERE unit_id IS NOT NULL AND {child_filter}
            ORDER BY link_role, gdis_unit_id
            """,
            child_params,
        ),
        alist_physical_units(unit_ids=[u["unit_id"] for u in units]) if filtered else alist_physical_units(),
    )
    meters_by: dict[str, list[str]] = {}
    for r in meters:
        meters_by.setdefault(r["unit_id"], []).append(r["elec_id"])
    links_by: dict[Any, list[dict]] = {}
    for r in links:
        links_by.setdefault(r["unit_id"], []).append(
            {
                "gdis_unit_id": r["gdis_unit_id"],
                "gdis_unit_number": r["gdis_unit_number"],
                "link_role": r["link_role"],
                "gdis_unit_name": r["gdis_unit_name"],
            }
        )
    for u in units:
        u["periods"] = []
        u["elec_ids"] = meters_by.get(u["unit_id"], [])
        u["gdis_links"] = links_by.get(u["unit_id"], [])
        apply_fuel_snapshot(u, u if u.get("primary_fuel_id") else None)
    _attach_physical_rows(units, physical, today)
    return units


def _clean_link(data: dict) -> dict:
    try:
        gdis_unit_id = int(data["gdis_unit_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("GDIS_UNIT_ID_INVALID") from exc
    if gdis_unit_id < 1:
        raise ValueError("GDIS_UNIT_ID_INVALID")
    gdis_unit_number = str(data.get("gdis_unit_number") or "").strip()
    if not _GDIS_UNIT_NUMBER.fullmatch(gdis_unit_number):
        raise ValueError("UNIT_NUMBER_INVALID")
    role = str(data.get("link_role") or "").strip()
    if role not in LINK_ROLES:
        raise ValueError("LINK_ROLE_INVALID")
    name = data.get("gdis_unit_name")
    name = None if name in (None, "") else str(name).strip()[:128] or None
    unit_id = data.get("unit_id")
    return {
        "gdis_unit_id": gdis_unit_id,
        "gdis_unit_number": gdis_unit_number,
        "link_role": role,
        "gdis_unit_name": name,
        "unit_id": int(unit_id) if unit_id not in (None, "") else None,
    }


async def _ensure_unit(tx, unit_id: int) -> None:
    found = await tx.query("SELECT 1 FROM unit WHERE unit_id = :id", {"id": unit_id})
    if not found:
        raise ValueError("UNIT_NOT_FOUND")


async def _assert_link_unique(tx, gdis_unit_id: int, gdis_unit_number: str, *, creating: bool) -> None:
    taken_id = await tx.query(
        "SELECT unit_id FROM gdis_unit_link WHERE gdis_unit_id = :id",
        {"id": gdis_unit_id},
    )
    if creating and taken_id:
        raise ValueError("GDIS_UNIT_ID_EXISTS")
    if not creating and not taken_id:
        raise ValueError("GDIS_LINK_NOT_FOUND")
    taken_number = await tx.query(
        """
        SELECT gdis_unit_id FROM gdis_unit_link
        WHERE gdis_unit_number = :n AND gdis_unit_id <> :id
        """,
        {"n": gdis_unit_number, "id": gdis_unit_id},
    )
    if taken_number:
        raise ValueError("UNIT_NUMBER_EXISTS")


async def _body_link_count(tx, unit_id: int, exclude_gdis_unit_id: int) -> int:
    rows = await tx.query(
        """
        SELECT count(*) AS n
        FROM gdis_unit_link
        WHERE unit_id = :u
          AND link_role = ANY(CAST(string_to_array(:roles, ',') AS text[]))
          AND gdis_unit_id <> :x
        """,
        {"u": unit_id, "x": exclude_gdis_unit_id, "roles": ",".join(BODY_ROLES)},
    )
    return int(rows[0]["n"])


async def acreate_gdis_link(unit_id: int, data: dict) -> dict:
    from repository.gdis_draft import aresolve_link_role

    payload = _clean_link({**data, "unit_id": unit_id, "link_role": data.get("link_role") or "B"})
    payload["link_role"] = await aresolve_link_role(payload["gdis_unit_id"])
    async with db_manager.atransaction() as tx:
        await _ensure_unit(tx, unit_id)
        await _assert_link_unique(tx, payload["gdis_unit_id"], payload["gdis_unit_number"], creating=True)
        await tx.execute(
            """
            INSERT INTO gdis_unit_link (
                gdis_unit_id, unit_id, link_role, gdis_unit_name, gdis_unit_number
            )
            VALUES (:gid, :uid, :role, :n, :num)
            """,
            {
                "gid": payload["gdis_unit_id"],
                "uid": unit_id,
                "role": payload["link_role"],
                "n": payload["gdis_unit_name"],
                "num": payload["gdis_unit_number"],
            },
        )
    return (await alist_units(unit_id))[0]


async def aupdate_gdis_link(gdis_unit_id: int, data: dict) -> dict:
    from repository.gdis_draft import aresolve_link_role

    payload = _clean_link({**data, "gdis_unit_id": gdis_unit_id, "link_role": data.get("link_role") or "B"})
    payload["link_role"] = await aresolve_link_role(gdis_unit_id)
    if not payload["unit_id"]:
        raise ValueError("UNIT_NOT_FOUND")
    async with db_manager.atransaction() as tx:
        current = await tx.query(
            """
            SELECT gdis_unit_id, unit_id, link_role
            FROM gdis_unit_link WHERE gdis_unit_id = :id FOR UPDATE
            """,
            {"id": gdis_unit_id},
        )
        if not current:
            raise ValueError("GDIS_LINK_NOT_FOUND")
        await _ensure_unit(tx, payload["unit_id"])
        await _assert_link_unique(tx, gdis_unit_id, payload["gdis_unit_number"], creating=False)
        old_unit_id = current[0]["unit_id"]
        await tx.execute(
            """
            UPDATE gdis_unit_link
            SET unit_id = :uid, gdis_unit_number = :num, link_role = :role,
                gdis_unit_name = :n, updated_at = now()
            WHERE gdis_unit_id = :gid
            """,
            {
                "uid": payload["unit_id"],
                "num": payload["gdis_unit_number"],
                "role": payload["link_role"],
                "n": payload["gdis_unit_name"],
                "gid": gdis_unit_id,
            },
        )
    return (await alist_units(payload["unit_id"]))[0]


async def adelete_gdis_link(gdis_unit_id: int) -> dict:
    async with db_manager.atransaction() as tx:
        current = await tx.query(
            """
            SELECT gdis_unit_id, unit_id, link_role, gdis_unit_number
            FROM gdis_unit_link WHERE gdis_unit_id = :id FOR UPDATE
            """,
            {"id": gdis_unit_id},
        )
        if not current:
            raise ValueError("GDIS_LINK_NOT_FOUND")
        row = current[0]
        await tx.execute("DELETE FROM gdis_unit_link WHERE gdis_unit_id = :id", {"id": gdis_unit_id})
        unit_id = row["unit_id"]
    if unit_id:
        found = await alist_units(unit_id)
        return found[0] if found else {"unit_id": unit_id, "gdis_links": []}
    return {"gdis_unit_id": gdis_unit_id}


def clean_meters(values: Optional[list]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in values or []:
        text = str(raw).strip()
        if not text:
            continue
        if not _METER.fullmatch(text):
            raise ValueError("METER_INVALID")
        if text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


async def _replace_unit_meters(tx, unit_id: str, meters: list[str]) -> None:
    await tx.execute("DELETE FROM unit_meter WHERE unit_id = :id", {"id": unit_id})
    for meter in meters:
        taken = await tx.query(
            "SELECT unit_id FROM unit_meter WHERE elec_id = :m",
            {"m": meter},
        )
        if taken:
            raise ValueError("METER_EXISTS")
        await tx.execute(
            "INSERT INTO unit_meter (unit_id, elec_id) VALUES (:u, :m)",
            {"u": unit_id, "m": meter},
        )


def clean_wind_site(value: Optional[str]) -> Optional[str]:
    text = str(value or "").strip()
    return text or None


async def _validate_unit(tx, data: dict) -> None:
    tech_code = None
    if data.get("tech_type_id"):
        found = await tx.query(
            "SELECT type_code FROM unit_tech_type WHERE tech_type_id = :id",
            {"id": data["tech_type_id"]},
        )
        if not found:
            raise ValueError("TECH_TYPE_NOT_FOUND")
        tech_code = found[0]["type_code"]
    site = clean_wind_site(data.get("wind_site"))
    if tech_code == "WT":
        if site not in ("onshore", "offshore"):
            raise ValueError("WIND_SITE_REQUIRED")
    elif site:
        raise ValueError("WIND_SITE_INVALID")
    data["wind_site"] = site if tech_code == "WT" else None
    plant = await tx.query("SELECT 1 FROM management WHERE management_id = :id FOR UPDATE", {"id": data["management_id"]})
    if not plant:
        raise ValueError("PLANT_NOT_FOUND")
    primary = data.get("primary_fuel_id") or None
    secondary = data.get("secondary_fuel_id") or None
    if secondary and not primary:
        raise ValueError("UNIT_FUEL_REQUIRED")
    if secondary and secondary == primary:
        raise ValueError("SECONDARY_SAME_AS_PRIMARY")
    fuel_ids = [fid for fid in (primary, secondary) if fid]
    if fuel_ids:
        rows = await tx.query(
            "SELECT fuel_id FROM fuel WHERE fuel_id = ANY(string_to_array(:ids, ',')::bigint[])",
            {"ids": ",".join(str(x) for x in fuel_ids)},
        )
        if len(rows) != len(fuel_ids):
            raise ValueError("FUEL_NOT_FOUND")
    data["primary_fuel_id"] = primary
    data["secondary_fuel_id"] = secondary


def clean_review_note(pending: bool, note: Optional[str]) -> Optional[str]:
    if not pending:
        return None
    text = str(note or "").strip()
    return text[:500] or None


_UNIT_FIELDS = (
    "management_id",
    "unit_code",
    "unit_name",
    "review_pending",
    "review_note",
    "sort_order",
    "tech_type_id",
    "wind_site",
    "primary_fuel_id",
    "secondary_fuel_id",
)


_LOCATION_FIELDS = ("county", "grid_county", "grid_county_reason")


def _has_unit_location(data: dict) -> bool:
    return any(k in data for k in _LOCATION_FIELDS)


async def _save_unit_location(tx, unit_id, data: dict, *, creating: bool = False) -> None:
    if not creating and not _has_unit_location(data):
        return
    rows = await tx.query(
        """
        SELECT u.county, u.grid_county, u.grid_county_reason,
               p.county AS management_county, p.grid_county AS plant_grid_county,
               p.grid_county_reason AS plant_grid_county_reason
        FROM unit u JOIN management p ON p.management_id = u.management_id
        WHERE u.unit_id = :id
        """,
        {"id": unit_id},
    )
    row = rows[0]
    previous = {k: row[k] for k in _LOCATION_FIELDS}
    if creating:
        previous = {
            "county": row["management_county"],
            "grid_county": (row["plant_grid_county"] or row["management_county"]) if row["management_county"] else None,
            "grid_county_reason": row["plant_grid_county_reason"],
        }
    location = await resolve_location(tx, data, previous)
    await tx.execute(
        """
        UPDATE unit SET county = :county, grid_county = :grid_county,
            grid_county_reason = :grid_county_reason
        WHERE unit_id = :id
        """,
        {**location, "id": unit_id},
    )


async def acreate_unit(data: dict) -> dict:
    async with db_manager.atransaction() as tx:
        await lock_regions(tx)
        exists = await tx.query("SELECT 1 FROM unit WHERE unit_code = :c", {"c": data["unit_code"]})
        if exists:
            raise ValueError("UNIT_EXISTS")
        await _validate_unit(tx, data)
        data = {**data, "review_note": clean_review_note(bool(data.get("review_pending")), data.get("review_note"))}
        row = await tx.execute_returning(
            """
            INSERT INTO unit (
                management_id, unit_code, unit_name, review_pending, review_note, sort_order, tech_type_id, wind_site,
                primary_fuel_id, secondary_fuel_id
            )
            VALUES (
                :management_id, :unit_code, :unit_name, :review_pending, :review_note, :sort_order, :tech_type_id, :wind_site,
                :primary_fuel_id, :secondary_fuel_id
            )
            RETURNING unit_id
            """,
            {k: data.get(k) for k in _UNIT_FIELDS},
        )
        await _save_unit_location(tx, row["unit_id"], data, creating=True)
        connection = data.get("grid_connection")
        if not connection:
            connection = (await tx.query(
                "SELECT grid_connection FROM management WHERE management_id = :id", {"id": data["management_id"]}
            ))[0]["grid_connection"]
        await tx.execute(
            "UPDATE unit SET grid_connection = :connection WHERE unit_id = :id",
            {"connection": connection, "id": row["unit_id"]},
        )
        await _replace_unit_meters(tx, row["unit_id"], clean_meters(data.get("elec_ids")))
    return (await alist_units(row["unit_id"]))[0]


async def aupdate_unit(unit_id: str, data: dict) -> dict:
    async with db_manager.atransaction() as tx:
        if _has_unit_location(data):
            await lock_regions(tx)
        found = await tx.query(
            "SELECT wind_site, primary_fuel_id, secondary_fuel_id FROM unit WHERE unit_id = :id FOR UPDATE",
            {"id": unit_id},
        )
        if not found:
            raise ValueError("UNIT_NOT_FOUND")
        duplicate = await tx.query(
            "SELECT 1 FROM unit WHERE unit_code = :c AND unit_id <> :id",
            {"c": data["unit_code"], "id": unit_id},
        )
        if duplicate:
            raise ValueError("UNIT_EXISTS")
        if "wind_site" not in data:
            data = {**data, "wind_site": found[0]["wind_site"]}
        if "primary_fuel_id" not in data:
            data = {**data, "primary_fuel_id": found[0]["primary_fuel_id"]}
        if "secondary_fuel_id" not in data:
            data = {**data, "secondary_fuel_id": found[0]["secondary_fuel_id"]}
        await _validate_unit(tx, data)
        data = {**data, "review_note": clean_review_note(bool(data.get("review_pending")), data.get("review_note"))}
        await tx.execute(
            """
            UPDATE unit SET management_id = :management_id, unit_code = :unit_code, unit_name = :unit_name,
                review_pending = :review_pending, review_note = :review_note,
                sort_order = :sort_order, tech_type_id = :tech_type_id, wind_site = :wind_site,
                primary_fuel_id = :primary_fuel_id, secondary_fuel_id = :secondary_fuel_id,
                updated_at = now()
            WHERE unit_id = :unit_id
            """,
            {**{k: data.get(k) for k in _UNIT_FIELDS}, "unit_id": unit_id},
        )
        await _sync_unit_fuel(tx, int(unit_id))
        await _save_unit_location(tx, unit_id, data)
        if data.get("grid_connection"):
            await tx.execute(
                "UPDATE unit SET grid_connection = :connection WHERE unit_id = :id",
                {"connection": data["grid_connection"], "id": unit_id},
            )
        await _replace_unit_meters(tx, unit_id, clean_meters(data.get("elec_ids")))
    return (await alist_units(unit_id))[0]


async def adelete_unit(unit_id: str) -> dict[str, Any]:
    async with db_manager.atransaction() as tx:
        rows = await tx.query("SELECT unit_code FROM unit WHERE unit_id = :id FOR UPDATE", {"id": unit_id})
        if not rows:
            raise ValueError("UNIT_NOT_FOUND")
        physical_ids = await tx.query(
            "SELECT physical_unit_id FROM physical_unit WHERE unit_id = :id",
            {"id": unit_id},
        )
        probes = [[{"unit_id": unit_id}]] + [[{"unit_id": r["physical_unit_id"]}] for r in physical_ids]
        used = None
        for probe in probes:
            used = await tx.query(
                """
                SELECT 1 FROM outage_commit WHERE snapshot->'blocks' @> :probe::jsonb
                UNION ALL
                SELECT 1 FROM outage_workspace WHERE blocks @> :probe::jsonb
                LIMIT 1
                """,
                {"probe": probe},
            )
            if used:
                break
        if used:
            raise ValueError("UNIT_IN_USE")
        await tx.execute("DELETE FROM unit WHERE unit_id = :id", {"id": unit_id})
        return rows[0]


# ---------- 技術類別 ----------


async def alist_tech_types() -> list[dict]:
    cached = _cached_master("tech")
    if cached is not None:
        return cached
    rows = await db_manager.aquery(
        """
        SELECT tech_type_id, type_code, type_name, sort_order,
               (SELECT count(*) FROM unit u WHERE u.tech_type_id = t.tech_type_id)
             + (SELECT count(*) FROM physical_unit p WHERE p.tech_type_id = t.tech_type_id) AS use_count
        FROM unit_tech_type t
        ORDER BY sort_order, type_code
        """
    )
    for r in rows:
        r["use_count"] = int(r["use_count"])
    _master_cache["tech"] = (time.monotonic(), rows)
    return rows


async def acreate_tech_type(data: dict) -> dict:
    exists = await db_manager.aquery(
        "SELECT 1 FROM unit_tech_type WHERE type_code = :c", {"c": data["type_code"]}
    )
    if exists:
        raise ValueError("TECH_TYPE_EXISTS")
    _bust_master("tech")
    return await db_manager.aexecute_returning(
        """
        INSERT INTO unit_tech_type (type_code, type_name, sort_order)
        VALUES (:type_code, :type_name, :sort_order)
        RETURNING tech_type_id, type_code, type_name, sort_order
        """,
        data,
    )


async def aupdate_tech_type(tech_type_id: int, data: dict) -> dict:
    async with db_manager.atransaction() as tx:
        rows = await tx.query(
            "SELECT 1 FROM unit_tech_type WHERE tech_type_id = :id FOR UPDATE",
            {"id": tech_type_id},
        )
        if not rows:
            raise ValueError("TECH_TYPE_NOT_FOUND")
        exists = await tx.query(
            "SELECT 1 FROM unit_tech_type WHERE type_code = :c AND tech_type_id <> :id",
            {"c": data["type_code"], "id": tech_type_id},
        )
        if exists:
            raise ValueError("TECH_TYPE_EXISTS")
        row = await tx.execute_returning(
            """
            UPDATE unit_tech_type
            SET type_code = :type_code, type_name = :type_name, sort_order = :sort_order, updated_at = now()
            WHERE tech_type_id = :id
            RETURNING tech_type_id, type_code, type_name, sort_order
            """,
            {**data, "id": tech_type_id},
        )
    _bust_master("tech")
    return row


async def adelete_tech_type(tech_type_id: int) -> dict:
    async with db_manager.atransaction() as tx:
        rows = await tx.query(
            "SELECT type_code FROM unit_tech_type WHERE tech_type_id = :id FOR UPDATE",
            {"id": tech_type_id},
        )
        if not rows:
            raise ValueError("TECH_TYPE_NOT_FOUND")
        used = await tx.query(
            """
            SELECT 1 FROM unit WHERE tech_type_id = :id
            UNION ALL
            SELECT 1 FROM physical_unit WHERE tech_type_id = :id
            LIMIT 1
            """,
            {"id": tech_type_id},
        )
        if used:
            raise ValueError("TECH_TYPE_IN_USE")
        await tx.execute("DELETE FROM unit_tech_type WHERE tech_type_id = :id", {"id": tech_type_id})
        deleted = rows[0]
    _bust_master("tech")
    return deleted


# ---------- 實體機組 ----------


_PHYSICAL_SQL = """
SELECT pu.physical_unit_id, pu.unit_id, pu.physical_code, pu.physical_name, pu.sort_order,
       pu.tech_type_id, tt.type_code AS tech_type_code, tt.type_name AS tech_type_name,
       u.unit_code, u.unit_name, u.review_pending, u.management_id,
       p.management_code, p.management_name, p.sort_order AS management_sort,
       p.management_kind, p.ownership AS management_ownership
FROM physical_unit pu
JOIN unit u ON u.unit_id = pu.unit_id
JOIN management p ON p.management_id = u.management_id
LEFT JOIN unit_tech_type tt ON tt.tech_type_id = pu.tech_type_id
"""

_PHYSICAL_PERIOD_SQL = """
SELECT pup.physical_unit_id, pup.effective_from, pup.effective_to, pup.status, pup.capacity_mw,
       pup.primary_fuel_id, pup.secondary_fuel_id,
       f.fuel_code AS primary_fuel_code, f.fuel_name AS primary_fuel_name, f.stack_order,
       f.light_color, f.light_opacity, f.hatched, f.outage_exempt,
       sf.fuel_name AS secondary_fuel_name
FROM physical_unit_period pup
LEFT JOIN fuel f ON f.fuel_id = pup.primary_fuel_id
LEFT JOIN fuel sf ON sf.fuel_id = pup.secondary_fuel_id
"""


def _sum_capacity(physical_units: list[dict], day: date) -> Optional[float]:
    total = 0.0
    found = False
    for pu in physical_units:
        period = display_period(pu.get("periods") or [], day)
        if period and period.get("capacity_mw") is not None and _covers(period, day):
            total += float(period["capacity_mw"])
            found = True
    return round(total, 6) if found else None


async def alist_physical_units(
    unit_id: Optional[int] = None,
    physical_unit_id: Optional[int] = None,
    unit_ids: Optional[list[int]] = None,
) -> list[dict]:
    if unit_ids is not None and not unit_ids:
        return []
    where = []
    params: dict = {}
    if unit_id:
        where.append("pu.unit_id = :uid")
        params["uid"] = unit_id
    if physical_unit_id:
        where.append("pu.physical_unit_id = :pid")
        params["pid"] = physical_unit_id
    if unit_ids is not None:
        where.append("pu.unit_id = ANY(CAST(string_to_array(:ids, ',') AS bigint[]))")
        params["ids"] = _id_list(unit_ids)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    rows = await db_manager.aquery(
        f"{_PHYSICAL_SQL} {clause} ORDER BY p.sort_order, u.unit_code, pu.sort_order, pu.physical_code",
        params or None,
    )
    if where:
        if not rows:
            return []
        periods = await db_manager.aquery(
            f"""{_PHYSICAL_PERIOD_SQL}
            WHERE pup.physical_unit_id = ANY(CAST(string_to_array(:physical_ids, ',') AS bigint[]))
            ORDER BY pup.effective_from NULLS FIRST""",
            {"physical_ids": _id_list([r["physical_unit_id"] for r in rows])},
        )
    else:
        periods = await db_manager.aquery(f"{_PHYSICAL_PERIOD_SQL} ORDER BY pup.effective_from NULLS FIRST")
    by: dict = {}
    for r in periods:
        by.setdefault(r["physical_unit_id"], []).append(_period_out(r))
    today = date.today()
    for row in rows:
        row["periods"] = by.get(row["physical_unit_id"], [])
        period = display_period(row["periods"], today)
        apply_fuel_snapshot(row, period)
        row["capacity_mw"] = float(period["capacity_mw"]) if period and period.get("capacity_mw") is not None and _covers(period, today) else None
    return rows


def _attach_physical_rows(units: list[dict], physical: list[dict], today: date) -> None:
    by: dict = {}
    for row in physical:
        by.setdefault(row["unit_id"], []).append(row)
    for unit in units:
        kids = by.get(unit["unit_id"], [])
        unit["physical_units"] = kids
        unit["capacity_mw"] = _sum_capacity(kids, today)


async def _attach_physical_units(units: list[dict], today: date, filtered: bool = False) -> None:
    physical = await alist_physical_units(unit_ids=[u["unit_id"] for u in units]) if filtered else await alist_physical_units()
    _attach_physical_rows(units, physical, today)


async def alookup_units(text: str, limit: int = 50) -> list[dict]:
    needle = (text or "").strip().lower()
    if not needle:
        return []
    like = "%" + needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return await db_manager.aquery(
        """
        SELECT u.unit_id, u.unit_code, u.unit_name, u.management_id, u.review_pending, u.review_note,
               u.tech_type_id, u.wind_site, u.sort_order, p.management_name
        FROM unit u
        JOIN management p ON p.management_id = u.management_id
        WHERE lower(u.unit_code) = :exact
           OR lower(u.unit_name) = :exact
           OR lower(u.unit_code) LIKE :like ESCAPE '\\'
           OR lower(u.unit_name) LIKE :like ESCAPE '\\'
        ORDER BY CASE WHEN lower(u.unit_code) = :exact OR lower(u.unit_name) = :exact THEN 0 ELSE 1 END,
                 p.sort_order, p.management_code, u.sort_order, u.unit_code
        LIMIT :limit
        """,
        {"exact": needle, "like": like, "limit": max(int(limit), 1)},
    )


async def alookup_management(text: str, limit: int = 20) -> list[dict]:
    needle = (text or "").strip().lower()
    if not needle:
        return []
    like = "%" + needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = await db_manager.aquery(
        """
        SELECT management_id, management_code, management_name, ownership, management_kind, sort_order
        FROM management
        WHERE lower(management_code) = :exact
           OR lower(management_name) = :exact
           OR lower(management_code) LIKE :like ESCAPE '\\'
           OR lower(management_name) LIKE :like ESCAPE '\\'
        ORDER BY CASE WHEN lower(management_code) = :exact OR lower(management_name) = :exact THEN 0 ELSE 1 END,
                 sort_order, management_code
        LIMIT :limit
        """,
        {"exact": needle, "like": like, "limit": max(int(limit), 1)},
    )
    return await alist_management(management_ids=[int(r["management_id"]) for r in rows]) if rows else []


async def amanagement_code_owner(code: str) -> Optional[dict]:
    rows = await db_manager.aquery(
        "SELECT management_id, management_code, management_name FROM management WHERE management_code = :code",
        {"code": code},
    )
    return rows[0] if rows else None


async def aunit_code_owner(code: str) -> Optional[dict]:
    rows = await db_manager.aquery(
        "SELECT unit_id, unit_code, unit_name FROM unit WHERE unit_code = :code",
        {"code": code},
    )
    return rows[0] if rows else None


async def _sync_unit_fuel(tx, unit_id: int) -> None:
    await tx.execute(
        """
        UPDATE physical_unit_period pup
        SET primary_fuel_id = u.primary_fuel_id,
            secondary_fuel_id = u.secondary_fuel_id
        FROM physical_unit pu
        JOIN unit u ON u.unit_id = pu.unit_id
        WHERE pup.physical_unit_id = pu.physical_unit_id
          AND u.unit_id = :id
          AND u.primary_fuel_id IS NOT NULL
        """,
        {"id": unit_id},
    )


async def _validate_physical(tx, unit_id: int, data: dict) -> None:
    await _ensure_unit(tx, unit_id)
    check_physical_periods(data["periods"])
    if data.get("tech_type_id"):
        found = await tx.query(
            "SELECT 1 FROM unit_tech_type WHERE tech_type_id = :id",
            {"id": data["tech_type_id"]},
        )
        if not found:
            raise ValueError("TECH_TYPE_NOT_FOUND")
    unit = await tx.query(
        "SELECT primary_fuel_id, secondary_fuel_id FROM unit WHERE unit_id = :id",
        {"id": unit_id},
    )
    primary = unit[0]["primary_fuel_id"] if unit else None
    secondary = unit[0]["secondary_fuel_id"] if unit else None
    for period in data["periods"]:
        if period.get("capacity_mw") is None:
            raise ValueError("PERIOD_CAPACITY_REQUIRED")
        period["primary_fuel_id"] = primary
        period["secondary_fuel_id"] = secondary


async def _replace_physical_periods(tx, physical_unit_id: int, data: dict) -> None:
    await tx.execute(
        "DELETE FROM physical_unit_period WHERE physical_unit_id = :id",
        {"id": physical_unit_id},
    )
    for p in data["periods"]:
        await tx.execute(
            """
            INSERT INTO physical_unit_period (
                physical_unit_id, effective_from, effective_to, status, capacity_mw,
                primary_fuel_id, secondary_fuel_id
            )
            VALUES (:u, :f, :t, :s, :c, :pf, :sf)
            """,
            {
                "u": physical_unit_id,
                "f": as_date(p.get("effective_from")),
                "t": as_date(p.get("effective_to")),
                "s": p["status"],
                "c": p["capacity_mw"],
                "pf": p["primary_fuel_id"],
                "sf": p.get("secondary_fuel_id"),
            },
        )


async def acreate_physical_unit(unit_id: int, data: dict) -> dict:
    async with db_manager.atransaction() as tx:
        exists = await tx.query(
            "SELECT 1 FROM physical_unit WHERE physical_code = :c",
            {"c": data["physical_code"]},
        )
        if exists:
            raise ValueError("PHYSICAL_EXISTS")
        await _validate_physical(tx, unit_id, data)
        row = await tx.execute_returning(
            """
            INSERT INTO physical_unit (unit_id, physical_code, physical_name, tech_type_id, sort_order)
            VALUES (:unit_id, :physical_code, :physical_name, :tech_type_id, :sort_order)
            RETURNING physical_unit_id
            """,
            {
                "unit_id": unit_id,
                "physical_code": data["physical_code"],
                "physical_name": data["physical_name"],
                "tech_type_id": data.get("tech_type_id"),
                "sort_order": data.get("sort_order") or 0,
            },
        )
        await _replace_physical_periods(tx, row["physical_unit_id"], data)
    found = await alist_physical_units(physical_unit_id=row["physical_unit_id"])
    return found[0]


async def aupdate_physical_unit(physical_unit_id: int, data: dict) -> dict:
    async with db_manager.atransaction() as tx:
        current = await tx.query(
            "SELECT unit_id, physical_code FROM physical_unit WHERE physical_unit_id = :id FOR UPDATE",
            {"id": physical_unit_id},
        )
        if not current:
            raise ValueError("PHYSICAL_NOT_FOUND")
        await _validate_physical(tx, current[0]["unit_id"], data)
        physical_code = data.get("physical_code") or current[0]["physical_code"]
        duplicate = await tx.query(
            "SELECT 1 FROM physical_unit WHERE physical_code = :c AND physical_unit_id <> :id",
            {"c": physical_code, "id": physical_unit_id},
        )
        if duplicate:
            raise ValueError("PHYSICAL_EXISTS")
        try:
            await tx.execute(
                """
                UPDATE physical_unit
                SET physical_code = :physical_code, physical_name = :physical_name, tech_type_id = :tech_type_id,
                    sort_order = :sort_order, updated_at = now()
                WHERE physical_unit_id = :id
                """,
                {
                    "physical_code": physical_code,
                    "physical_name": data["physical_name"],
                    "tech_type_id": data.get("tech_type_id"),
                    "sort_order": data.get("sort_order") or 0,
                    "id": physical_unit_id,
                },
            )
        except IntegrityError as exc:
            diag = getattr(getattr(exc, "orig", None), "diag", None)
            if getattr(diag, "constraint_name", None) == "physical_unit_physical_code_key":
                raise ValueError("PHYSICAL_EXISTS") from exc
            raise
        await _replace_physical_periods(tx, physical_unit_id, data)
    found = await alist_physical_units(physical_unit_id=physical_unit_id)
    return found[0]


async def adelete_physical_unit(physical_unit_id: int) -> dict:
    async with db_manager.atransaction() as tx:
        rows = await tx.query(
            """
            SELECT physical_unit_id, physical_code, unit_id
            FROM physical_unit WHERE physical_unit_id = :id FOR UPDATE
            """,
            {"id": physical_unit_id},
        )
        if not rows:
            raise ValueError("PHYSICAL_NOT_FOUND")
        probe = [{"unit_id": physical_unit_id}]
        used = await tx.query(
            """
            SELECT 1 FROM outage_commit WHERE snapshot->'blocks' @> :probe::jsonb
            UNION ALL
            SELECT 1 FROM outage_workspace WHERE blocks @> :probe::jsonb
            LIMIT 1
            """,
            {"probe": probe},
        )
        if used:
            raise ValueError("UNIT_IN_USE")
        await tx.execute(
            "DELETE FROM physical_unit WHERE physical_unit_id = :id",
            {"id": physical_unit_id},
        )
        return rows[0]


async def asave_unit_with_physical(
    unit_id: Optional[int],
    data: dict,
    physical_units: list[dict],
    delete_ids: list[int],
) -> dict:
    async with db_manager.ashared_transaction() as tx:
        if unit_id is None or _has_unit_location(data):
            await lock_regions(tx)
        if unit_id is not None:
            found = await tx.query(
                "SELECT management_id FROM unit WHERE unit_id = :id FOR UPDATE",
                {"id": unit_id},
            )
            if not found:
                raise ValueError("UNIT_NOT_FOUND")

        children = []
        if unit_id is not None:
            children = await tx.query(
                "SELECT physical_unit_id FROM physical_unit WHERE unit_id = :id FOR UPDATE",
                {"id": unit_id},
            )
        child_ids = {int(r["physical_unit_id"]) for r in children}
        update_ids = [int(p["physical_unit_id"]) for p in physical_units if p.get("physical_unit_id")]
        referenced = update_ids + [int(i) for i in delete_ids]
        if len(referenced) != len(set(referenced)) or any(i not in child_ids for i in referenced):
            raise ValueError("PHYSICAL_NOT_FOUND")

        if unit_id is None:
            saved = await acreate_unit(data)
            unit_id = int(saved["unit_id"])
        else:
            await aupdate_unit(str(unit_id), data)

        for physical_id in delete_ids:
            await adelete_physical_unit(physical_id)

        # 先釋出要變更的代碼，讓同一次儲存可以互換或多筆接續使用代碼。
        existing = {
            int(r["physical_unit_id"]): r["physical_code"]
            for r in await tx.query(
                "SELECT physical_unit_id, physical_code FROM physical_unit WHERE unit_id = :id",
                {"id": unit_id},
            )
        }
        renamed = [
            p for p in physical_units
            if p.get("physical_unit_id")
            and existing.get(int(p["physical_unit_id"])) != p["physical_code"]
        ]
        if renamed:
            final_codes = [p["physical_code"] for p in physical_units]
            if len(final_codes) != len(set(final_codes)):
                raise ValueError("PHYSICAL_EXISTS")
            renamed_ids = {int(p["physical_unit_id"]) for p in renamed}
            for p in renamed:
                owners = await tx.query(
                    "SELECT physical_unit_id FROM physical_unit WHERE physical_code = :c",
                    {"c": p["physical_code"]},
                )
                if owners and int(owners[0]["physical_unit_id"]) not in renamed_ids:
                    raise ValueError("PHYSICAL_EXISTS")
            for physical_id in renamed_ids:
                while True:
                    temporary = "~" + uuid4().hex[:31]
                    if temporary not in final_codes and not await tx.query(
                        "SELECT 1 FROM physical_unit WHERE physical_code = :c", {"c": temporary}
                    ):
                        break
                await tx.execute(
                    "UPDATE physical_unit SET physical_code = :c WHERE physical_unit_id = :id",
                    {"c": temporary, "id": physical_id},
                )

        for physical in physical_units:
            body = {k: v for k, v in physical.items() if k != "physical_unit_id"}
            physical_id = physical.get("physical_unit_id")
            if physical_id:
                await aupdate_physical_unit(int(physical_id), body)
            else:
                await acreate_physical_unit(unit_id, body)

        return (await alist_units(str(unit_id)))[0]
