"""電源課機組管理：燃料、電廠、機組與多段生效期間。"""
from __future__ import annotations

from typing import Any, Optional

from database.manager import db_manager
from repository.periods import FAR_FUTURE, as_date, check_periods, covered

_FUEL_COLS = """
    fuel_id, fuel_code, fuel_name, category, stack_order, outage_exempt,
    light_color, dark_color, light_opacity, dark_opacity, hatched
"""


def _period_out(row: dict) -> dict:
    out = {
        "effective_from": str(row["effective_from"]),
        "effective_to": str(row["effective_to"]) if row.get("effective_to") else None,
    }
    if "status" in row:
        out["status"] = row["status"]
        out["capacity_mw"] = float(row["capacity_mw"])
    return out


# ---------- 燃料 ----------


async def alist_fuels() -> list[dict]:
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
    return rows


async def acreate_fuel(data: dict) -> dict:
    exists = await db_manager.aquery("SELECT 1 FROM fuel WHERE fuel_code = :code", {"code": data["fuel_code"]})
    if exists:
        raise ValueError("FUEL_EXISTS")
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
        return await tx.execute_returning(
            f"""
            UPDATE fuel SET
                fuel_name = :fuel_name, category = :category, stack_order = :stack_order,
                outage_exempt = :outage_exempt, light_color = :light_color, dark_color = :dark_color,
                light_opacity = :light_opacity, dark_opacity = :dark_opacity, hatched = :hatched,
                updated_at = now()
            WHERE fuel_id = :fuel_id
            RETURNING {_FUEL_COLS}
            """,
            {**data, "fuel_id": fuel_id},
        )


async def adelete_fuel(fuel_id: str) -> dict:
    async with db_manager.atransaction() as tx:
        rows = await tx.query("SELECT fuel_code FROM fuel WHERE fuel_id = :id FOR UPDATE", {"id": fuel_id})
        if not rows:
            raise ValueError("FUEL_NOT_FOUND")
        used = await tx.query(
            "SELECT 1 FROM unit WHERE primary_fuel_id = :id OR secondary_fuel_id = :id LIMIT 1",
            {"id": fuel_id},
        )
        if used:
            raise ValueError("FUEL_IN_USE")
        await tx.execute("DELETE FROM fuel WHERE fuel_id = :id", {"id": fuel_id})
        return rows[0]


# ---------- 電廠 ----------


async def _plant_periods(tx, plant_id: str) -> list[dict]:
    rows = await tx.query(
        """
        SELECT effective_from, effective_to FROM plant_period
        WHERE plant_id = :id ORDER BY effective_from
        """,
        {"id": plant_id},
    )
    return [_period_out(r) for r in rows]


async def alist_plants() -> list[dict]:
    plants = await db_manager.aquery(
        """
        SELECT p.plant_id, p.plant_code, p.plant_name, p.ownership, p.sort_order,
               (SELECT count(*) FROM unit u WHERE u.plant_id = p.plant_id) AS unit_count
        FROM plant p
        ORDER BY p.sort_order, p.plant_code
        """
    )
    periods = await db_manager.aquery(
        "SELECT plant_id, effective_from, effective_to FROM plant_period ORDER BY effective_from"
    )
    by_plant: dict[str, list[dict]] = {}
    for r in periods:
        by_plant.setdefault(r["plant_id"], []).append(_period_out(r))
    for p in plants:
        p["unit_count"] = int(p["unit_count"])
        p["periods"] = by_plant.get(p["plant_id"], [])
    return plants


async def _units_outside_plant(tx, plant_id: str, plant_periods: list[dict]) -> list[str]:
    units = await tx.query(
        "SELECT unit_id, unit_code, unit_name FROM unit WHERE plant_id = :id ORDER BY sort_order, unit_code",
        {"id": plant_id},
    )
    bad: list[str] = []
    for u in units:
        rows = await tx.query(
            "SELECT effective_from, effective_to FROM unit_period WHERE unit_id = :id",
            {"id": u["unit_id"]},
        )
        if not _within(rows, plant_periods):
            bad.append(f"{u['unit_code']} {u['unit_name']}")
    return bad


def _within(unit_periods: list[dict], plant_periods: list[dict]) -> bool:
    for p in unit_periods:
        start = as_date(p["effective_from"])
        end = as_date(p.get("effective_to")) or FAR_FUTURE
        if not covered(start, end, plant_periods):
            return False
    return True


async def _replace_plant_periods(tx, plant_id: str, periods: list[dict]) -> None:
    await tx.execute("DELETE FROM plant_period WHERE plant_id = :id", {"id": plant_id})
    for p in periods:
        await tx.execute(
            """
            INSERT INTO plant_period (plant_id, effective_from, effective_to)
            VALUES (:id, :f, :t)
            """,
            {"id": plant_id, "f": as_date(p["effective_from"]), "t": as_date(p.get("effective_to"))},
        )


async def acreate_plant(data: dict) -> dict:
    check_periods(data["periods"])
    async with db_manager.atransaction() as tx:
        exists = await tx.query("SELECT 1 FROM plant WHERE plant_code = :c", {"c": data["plant_code"]})
        if exists:
            raise ValueError("PLANT_EXISTS")
        row = await tx.execute_returning(
            """
            INSERT INTO plant (plant_code, plant_name, ownership, sort_order)
            VALUES (:plant_code, :plant_name, :ownership, :sort_order)
            RETURNING plant_id, plant_code, plant_name, ownership, sort_order
            """,
            {k: data[k] for k in ("plant_code", "plant_name", "ownership", "sort_order")},
        )
        await _replace_plant_periods(tx, row["plant_id"], data["periods"])
        row["periods"] = await _plant_periods(tx, row["plant_id"])
        return row


async def aupdate_plant(plant_id: str, data: dict) -> dict:
    check_periods(data["periods"])
    async with db_manager.atransaction() as tx:
        found = await tx.query("SELECT 1 FROM plant WHERE plant_id = :id FOR UPDATE", {"id": plant_id})
        if not found:
            raise ValueError("PLANT_NOT_FOUND")
        bad = await _units_outside_plant(tx, plant_id, data["periods"])
        if bad:
            raise PeriodConflict("UNIT_OUT_OF_PLANT", bad)
        row = await tx.execute_returning(
            """
            UPDATE plant SET plant_name = :plant_name, ownership = :ownership,
                sort_order = :sort_order, updated_at = now()
            WHERE plant_id = :plant_id
            RETURNING plant_id, plant_code, plant_name, ownership, sort_order
            """,
            {**{k: data[k] for k in ("plant_name", "ownership", "sort_order")}, "plant_id": plant_id},
        )
        await _replace_plant_periods(tx, plant_id, data["periods"])
        row["periods"] = await _plant_periods(tx, plant_id)
        return row


async def adelete_plant(plant_id: str) -> dict:
    async with db_manager.atransaction() as tx:
        rows = await tx.query("SELECT plant_code FROM plant WHERE plant_id = :id FOR UPDATE", {"id": plant_id})
        if not rows:
            raise ValueError("PLANT_NOT_FOUND")
        used = await tx.query("SELECT 1 FROM unit WHERE plant_id = :id LIMIT 1", {"id": plant_id})
        if used:
            raise ValueError("PLANT_IN_USE")
        await tx.execute("DELETE FROM plant WHERE plant_id = :id", {"id": plant_id})
        return rows[0]


# ---------- 機組 ----------


class PeriodConflict(ValueError):
    def __init__(self, code: str, items: list[str]):
        super().__init__(code)
        self.items = items


_UNIT_SQL = """
SELECT u.unit_id, u.unit_code, u.unit_name, u.sort_order, u.plant_id,
       u.primary_fuel_id, u.secondary_fuel_id,
       p.plant_code, p.plant_name, p.ownership, p.sort_order AS plant_sort,
       f.fuel_name AS primary_fuel_name, f.light_color, f.light_opacity, f.hatched,
       f.outage_exempt, sf.fuel_name AS secondary_fuel_name
FROM unit u
JOIN plant p ON p.plant_id = u.plant_id
JOIN fuel f ON f.fuel_id = u.primary_fuel_id
LEFT JOIN fuel sf ON sf.fuel_id = u.secondary_fuel_id
"""


async def alist_units(unit_id: Optional[str] = None) -> list[dict]:
    where = "WHERE u.unit_id = :id" if unit_id else ""
    params = {"id": unit_id} if unit_id else None
    units = await db_manager.aquery(
        f"{_UNIT_SQL} {where} ORDER BY p.sort_order, p.plant_code, u.sort_order, u.unit_code", params
    )
    periods = await db_manager.aquery(
        """
        SELECT unit_id, effective_from, effective_to, status, capacity_mw
        FROM unit_period ORDER BY effective_from
        """
    )
    periods_by: dict[str, list[dict]] = {}
    for r in periods:
        periods_by.setdefault(r["unit_id"], []).append(_period_out(r))
    for u in units:
        u["periods"] = periods_by.get(u["unit_id"], [])
    return units


async def _validate_unit(tx, data: dict) -> None:
    check_periods(data["periods"])
    fuel_ids = [data["primary_fuel_id"]]
    if data.get("secondary_fuel_id"):
        if data["secondary_fuel_id"] == data["primary_fuel_id"]:
            raise ValueError("SECONDARY_SAME_AS_PRIMARY")
        fuel_ids.append(data["secondary_fuel_id"])
    rows = await tx.query(
        "SELECT fuel_id FROM fuel WHERE fuel_id::text = ANY(string_to_array(:ids, ','))",
        {"ids": ",".join(fuel_ids)},
    )
    if len(rows) != len(fuel_ids):
        raise ValueError("FUEL_NOT_FOUND")
    plant = await tx.query("SELECT 1 FROM plant WHERE plant_id = :id FOR UPDATE", {"id": data["plant_id"]})
    if not plant:
        raise ValueError("PLANT_NOT_FOUND")
    plant_periods = await _plant_periods(tx, data["plant_id"])
    if not _within(data["periods"], plant_periods):
        raise ValueError("UNIT_OUT_OF_PLANT")


async def _replace_unit_periods(tx, unit_id: str, data: dict) -> None:
    await tx.execute("DELETE FROM unit_period WHERE unit_id = :id", {"id": unit_id})
    for p in data["periods"]:
        await tx.execute(
            """
            INSERT INTO unit_period (unit_id, effective_from, effective_to, status, capacity_mw)
            VALUES (:u, :f, :t, :s, :c)
            """,
            {
                "u": unit_id,
                "f": as_date(p["effective_from"]),
                "t": as_date(p.get("effective_to")),
                "s": p["status"],
                "c": p["capacity_mw"],
            },
        )


_UNIT_FIELDS = ("plant_id", "unit_code", "unit_name", "primary_fuel_id", "secondary_fuel_id", "sort_order")


async def acreate_unit(data: dict) -> dict:
    async with db_manager.atransaction() as tx:
        exists = await tx.query("SELECT 1 FROM unit WHERE unit_code = :c", {"c": data["unit_code"]})
        if exists:
            raise ValueError("UNIT_EXISTS")
        await _validate_unit(tx, data)
        row = await tx.execute_returning(
            """
            INSERT INTO unit (plant_id, unit_code, unit_name, primary_fuel_id, secondary_fuel_id, sort_order)
            VALUES (:plant_id, :unit_code, :unit_name, :primary_fuel_id, :secondary_fuel_id, :sort_order)
            RETURNING unit_id
            """,
            {k: data.get(k) for k in _UNIT_FIELDS},
        )
        await _replace_unit_periods(tx, row["unit_id"], data)
    return (await alist_units(row["unit_id"]))[0]


async def aupdate_unit(unit_id: str, data: dict) -> dict:
    async with db_manager.atransaction() as tx:
        found = await tx.query("SELECT 1 FROM unit WHERE unit_id = :id FOR UPDATE", {"id": unit_id})
        if not found:
            raise ValueError("UNIT_NOT_FOUND")
        await _validate_unit(tx, data)
        await tx.execute(
            """
            UPDATE unit SET plant_id = :plant_id, unit_name = :unit_name,
                primary_fuel_id = :primary_fuel_id, secondary_fuel_id = :secondary_fuel_id,
                sort_order = :sort_order, updated_at = now()
            WHERE unit_id = :unit_id
            """,
            {**{k: data.get(k) for k in _UNIT_FIELDS if k != "unit_code"}, "unit_id": unit_id},
        )
        await _replace_unit_periods(tx, unit_id, data)
    return (await alist_units(unit_id))[0]


async def adelete_unit(unit_id: str) -> dict[str, Any]:
    async with db_manager.atransaction() as tx:
        rows = await tx.query("SELECT unit_code FROM unit WHERE unit_id = :id FOR UPDATE", {"id": unit_id})
        if not rows:
            raise ValueError("UNIT_NOT_FOUND")
        probe = [{"unit_id": unit_id}]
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
        await tx.execute("DELETE FROM unit WHERE unit_id = :id", {"id": unit_id})
        return rows[0]
