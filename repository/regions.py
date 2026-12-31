"""區域情境、區域與共用縣市主檔。"""
from typing import Optional
from uuid import uuid4

from database.manager import db_manager

LOCATION_FIELDS = ("county", "grid_county", "grid_county_reason")
_LOCK = 42043


async def lock_regions(tx, *, write: bool = False) -> None:
    fn = "pg_advisory_xact_lock" if write else "pg_advisory_xact_lock_shared"
    await tx.query(f"SELECT {fn}({_LOCK})")


async def _county_name(tx, value: str) -> str:
    rows = await tx.query("SELECT county_name FROM county WHERE county_name = :c", {"c": value})
    if not rows and "台" in value:
        rows = await tx.query(
            "SELECT county_name FROM county WHERE county_name = :c",
            {"c": value.replace("台", "臺")},
        )
    if not rows:
        raise ValueError("PLANT_COUNTY_INVALID")
    return rows[0]["county_name"]


async def resolve_location(tx, data: dict, current: Optional[dict] = None) -> dict:
    if current is not None and not any(k in data for k in LOCATION_FIELDS):
        return {k: current.get(k) for k in LOCATION_FIELDS}

    previous = current or {}
    county = (data.get("county") if "county" in data else previous.get("county")) or None
    if county is None:
        if data.get("grid_county"):
            raise ValueError("PLANT_COUNTY_REQUIRED")
        return {"county": None, "grid_county": None, "grid_county_reason": None}
    county = await _county_name(tx, county)

    if "grid_county" in data:
        grid = data.get("grid_county") or county
    elif current is not None:
        old_grid = previous.get("grid_county")
        if old_grid and old_grid != previous.get("county"):
            grid = old_grid
        else:
            grid = county
    else:
        grid = county
    grid = await _county_name(tx, grid)

    if grid == county:
        return {"county": county, "grid_county": grid, "grid_county_reason": None}

    if "grid_county_reason" in data:
        reason = str(data.get("grid_county_reason") or "").strip()
    else:
        reason = str(previous.get("grid_county_reason") or "").strip()
    if not reason:
        raise ValueError("PLANT_GRID_COUNTY_REASON_REQUIRED")
    return {"county": county, "grid_county": grid, "grid_county_reason": reason}


def _name(value: str) -> str:
    name = str(value or "").strip()
    if not name:
        raise ValueError("REGION_NAME_REQUIRED")
    return name


async def _scenario(tx, scenario_id: Optional[int]) -> dict:
    if scenario_id is None:
        rows = await tx.query(
            "SELECT scenario_id, scenario_name, is_default FROM region_scenario ORDER BY is_default DESC, scenario_id LIMIT 1"
        )
    else:
        rows = await tx.query(
            "SELECT scenario_id, scenario_name, is_default FROM region_scenario WHERE scenario_id = :id",
            {"id": scenario_id},
        )
    if not rows:
        raise ValueError("SCENARIO_NOT_FOUND")
    return rows[0]


async def alist_scenarios() -> dict:
    async with db_manager.atransaction() as tx:
        await lock_regions(tx)
        scenarios = await tx.query(
            "SELECT scenario_id, scenario_name, is_default FROM region_scenario ORDER BY is_default DESC, scenario_id"
        )
        regions = await tx.query(
            "SELECT region_code, region_name, scenario_id, sort_order FROM region ORDER BY sort_order, region_code"
        )
        counties = await tx.query(
            """
            SELECT c.county_id, c.county_name, c.sort_order,
                   (SELECT count(*) FROM management p
                    WHERE p.county = c.county_name OR p.grid_county = c.county_name) AS management_count
            FROM county c
            ORDER BY c.sort_order, c.county_id
            """
        )
        assignments = await tx.query(
            "SELECT scenario_id, county_id, region_code, sort_order FROM scenario_county ORDER BY sort_order, county_id"
        )
    for c in counties:
        c["management_count"] = int(c["management_count"])
    county_by_id = {c["county_id"]: c for c in counties}
    region_by_code = {r["region_code"]: {**r, "counties": []} for r in regions}
    assigned: set = set()
    for a in assignments:
        c = county_by_id[a["county_id"]]
        region_by_code[a["region_code"]]["counties"].append(
            {**c, "region_code": a["region_code"], "sort_order": a["sort_order"]}
        )
        assigned.add((a["scenario_id"], a["county_id"]))
    for s in scenarios:
        sid = s["scenario_id"]
        s["regions"] = [r for r in region_by_code.values() if r["scenario_id"] == sid]
        s["unassigned"] = [
            {**c, "region_code": None} for c in counties if (sid, c["county_id"]) not in assigned
        ]
    return {"scenarios": scenarios, "counties": counties}


async def acreate_scenario(name: str, copy_from: Optional[int] = None) -> dict:
    name = _name(name)
    async with db_manager.atransaction() as tx:
        await lock_regions(tx, write=True)
        if await tx.query("SELECT 1 FROM region_scenario WHERE scenario_name = :n", {"n": name}):
            raise ValueError("SCENARIO_EXISTS")
        if copy_from is not None:
            await _scenario(tx, copy_from)
        row = await tx.execute_returning(
            "INSERT INTO region_scenario (scenario_name) VALUES (:n) RETURNING scenario_id, scenario_name",
            {"n": name},
        )
        if copy_from is not None:
            regions = await tx.query(
                "SELECT region_code, region_name, sort_order FROM region WHERE scenario_id = :id ORDER BY sort_order",
                {"id": copy_from},
            )
            for r in regions:
                code = "r" + uuid4().hex[:12]
                await tx.execute(
                    """
                    INSERT INTO region (region_code, region_name, scenario_id, sort_order)
                    VALUES (:code, :name, :sid, :sort)
                    """,
                    {"code": code, "name": r["region_name"], "sid": row["scenario_id"], "sort": r["sort_order"]},
                )
                await tx.execute(
                    """
                    INSERT INTO scenario_county (scenario_id, county_id, region_code, sort_order)
                    SELECT :sid, county_id, :code, sort_order
                    FROM scenario_county WHERE region_code = :old
                    """,
                    {"sid": row["scenario_id"], "code": code, "old": r["region_code"]},
                )
        return row


async def aupdate_scenario(scenario_id: int, name: str) -> dict:
    name = _name(name)
    async with db_manager.atransaction() as tx:
        await lock_regions(tx, write=True)
        await _scenario(tx, scenario_id)
        if await tx.query(
            "SELECT 1 FROM region_scenario WHERE scenario_name = :n AND scenario_id <> :id",
            {"n": name, "id": scenario_id},
        ):
            raise ValueError("SCENARIO_EXISTS")
        return await tx.execute_returning(
            """
            UPDATE region_scenario SET scenario_name = :n, updated_at = now()
            WHERE scenario_id = :id RETURNING scenario_id, scenario_name
            """,
            {"n": name, "id": scenario_id},
        )


async def adelete_scenario(scenario_id: int) -> dict:
    async with db_manager.atransaction() as tx:
        await lock_regions(tx, write=True)
        row = await _scenario(tx, scenario_id)
        if row["is_default"]:
            raise ValueError("SCENARIO_DEFAULT")
        count = await tx.query("SELECT count(*) AS n FROM region_scenario")
        if int(count[0]["n"]) <= 1:
            raise ValueError("SCENARIO_LAST")
        await tx.execute("DELETE FROM scenario_county WHERE scenario_id = :id", {"id": scenario_id})
        await tx.execute("DELETE FROM region WHERE scenario_id = :id", {"id": scenario_id})
        await tx.execute("DELETE FROM region_scenario WHERE scenario_id = :id", {"id": scenario_id})
        return row


async def acreate_region(name: str, scenario_id: Optional[int] = None) -> dict:
    name = _name(name)
    async with db_manager.atransaction() as tx:
        await lock_regions(tx, write=True)
        sid = (await _scenario(tx, scenario_id))["scenario_id"]
        if await tx.query(
            "SELECT 1 FROM region WHERE scenario_id = :sid AND region_name = :n",
            {"sid": sid, "n": name},
        ):
            raise ValueError("REGION_EXISTS")
        return await tx.execute_returning(
            """
            INSERT INTO region (region_code, region_name, scenario_id, sort_order)
            SELECT :code, :name, :sid, COALESCE(MAX(sort_order), -1) + 1
            FROM region WHERE scenario_id = :filter
            RETURNING region_code, region_name, scenario_id, sort_order
            """,
            {"code": "r" + uuid4().hex[:12], "name": name, "sid": sid, "filter": sid},
        )


async def aupdate_region(code: str, name: str) -> dict:
    name = _name(name)
    async with db_manager.atransaction() as tx:
        await lock_regions(tx, write=True)
        rows = await tx.query("SELECT scenario_id FROM region WHERE region_code = :c", {"c": code})
        if not rows:
            raise ValueError("REGION_NOT_FOUND")
        if await tx.query(
            "SELECT 1 FROM region WHERE scenario_id = :sid AND region_name = :n AND region_code <> :c",
            {"sid": rows[0]["scenario_id"], "n": name, "c": code},
        ):
            raise ValueError("REGION_EXISTS")
        return await tx.execute_returning(
            """
            UPDATE region SET region_name = :n, updated_at = now()
            WHERE region_code = :c
            RETURNING region_code, region_name, scenario_id, sort_order
            """,
            {"n": name, "c": code},
        )


async def adelete_region(code: str) -> dict:
    async with db_manager.atransaction() as tx:
        await lock_regions(tx, write=True)
        rows = await tx.query("SELECT region_code, region_name FROM region WHERE region_code = :c", {"c": code})
        if not rows:
            raise ValueError("REGION_NOT_FOUND")
        if await tx.query("SELECT 1 FROM scenario_county WHERE region_code = :c LIMIT 1", {"c": code}):
            raise ValueError("REGION_IN_USE")
        await tx.execute("DELETE FROM region WHERE region_code = :c", {"c": code})
        return rows[0]


async def _assign(tx, scenario_id: int, county_id: int, region_code: str) -> None:
    await tx.execute(
        """
        INSERT INTO scenario_county (scenario_id, county_id, region_code, sort_order)
        SELECT :sid, :id, :code, COALESCE(MAX(sort_order), -1) + 1
        FROM scenario_county WHERE region_code = :filter
        ON CONFLICT (scenario_id, county_id) DO UPDATE
        SET region_code = EXCLUDED.region_code, sort_order = EXCLUDED.sort_order, updated_at = now()
        """,
        {"sid": scenario_id, "id": county_id, "code": region_code, "filter": region_code},
    )


async def acreate_county(name: str) -> dict:
    name = _name(name).replace("台", "臺")
    async with db_manager.atransaction() as tx:
        await lock_regions(tx, write=True)
        if await tx.query("SELECT 1 FROM county WHERE county_name = :n", {"n": name}):
            raise ValueError("COUNTY_EXISTS")
        return await tx.execute_returning(
            """
            INSERT INTO county (county_name, sort_order)
            SELECT :n, COALESCE(MAX(sort_order), -1) + 1 FROM county
            RETURNING county_id, county_name
            """,
            {"n": name},
        )


async def arename_county(county_id: int, name: str) -> dict:
    name = _name(name).replace("台", "臺")
    async with db_manager.atransaction() as tx:
        await lock_regions(tx, write=True)
        current = await tx.query(
            "SELECT county_name FROM county WHERE county_id = :id FOR UPDATE", {"id": county_id}
        )
        if not current:
            raise ValueError("COUNTY_NOT_FOUND")
        if await tx.query(
            "SELECT 1 FROM county WHERE county_name = :n AND county_id <> :id",
            {"n": name, "id": county_id},
        ):
            raise ValueError("COUNTY_EXISTS")
        old = current[0]["county_name"]
        constraints = "management_county_fk, management_grid_county_fkey, unit_county_fkey, unit_grid_county_fkey"
        if old != name:
            await tx.execute(f"SET CONSTRAINTS {constraints} DEFERRED")
            for table in ("management", "unit"):
                await tx.execute(
                    f"""
                    UPDATE {table} SET
                        county = CASE WHEN county = :old THEN :n ELSE county END,
                        grid_county = CASE WHEN grid_county = :old THEN :n ELSE grid_county END
                    WHERE county = :old OR grid_county = :old
                    """,
                    {"old": old, "n": name},
                )
        result = await tx.execute_returning(
            """
            UPDATE county SET county_name = :n, updated_at = now()
            WHERE county_id = :id
            RETURNING county_id, county_name
            """,
            {"n": name, "id": county_id},
        )
        if old != name:
            await tx.execute(f"SET CONSTRAINTS {constraints} IMMEDIATE")
        return result


async def amove_county(county_id: int, scenario_id: int, region_code: Optional[str]) -> dict:
    async with db_manager.atransaction() as tx:
        await lock_regions(tx, write=True)
        await _scenario(tx, scenario_id)
        rows = await tx.query(
            "SELECT county_id, county_name FROM county WHERE county_id = :id",
            {"id": county_id},
        )
        if not rows:
            raise ValueError("COUNTY_NOT_FOUND")
        county = rows[0]
        previous = await tx.query(
            "SELECT region_code FROM scenario_county WHERE scenario_id = :sid AND county_id = :id",
            {"sid": scenario_id, "id": county_id},
        )
        old = previous[0]["region_code"] if previous else None
        if region_code is None:
            await tx.execute(
                "DELETE FROM scenario_county WHERE scenario_id = :sid AND county_id = :id",
                {"sid": scenario_id, "id": county_id},
            )
        else:
            target = await tx.query(
                "SELECT scenario_id FROM region WHERE region_code = :c", {"c": region_code}
            )
            if not target:
                raise ValueError("REGION_NOT_FOUND")
            if target[0]["scenario_id"] != scenario_id:
                raise ValueError("REGION_SCENARIO_MISMATCH")
            if old != region_code:
                await _assign(tx, scenario_id, county_id, region_code)
        return {
            **county,
            "scenario_id": scenario_id,
            "region_code": region_code,
            "previous_region_code": old,
        }


async def adelete_county(county_id: int) -> dict:
    async with db_manager.atransaction() as tx:
        await lock_regions(tx, write=True)
        rows = await tx.query(
            "SELECT county_id, county_name FROM county WHERE county_id = :id FOR UPDATE",
            {"id": county_id},
        )
        if not rows:
            raise ValueError("COUNTY_NOT_FOUND")
        name = rows[0]["county_name"]
        if await tx.query(
            """
            SELECT 1 FROM management WHERE county = :n OR grid_county = :g
            UNION ALL
            SELECT 1 FROM unit WHERE county = :n OR grid_county = :g
            LIMIT 1
            """,
            {"n": name, "g": name},
        ):
            raise ValueError("COUNTY_IN_USE")
        await tx.execute("DELETE FROM county WHERE county_id = :id", {"id": county_id})
        return rows[0]
