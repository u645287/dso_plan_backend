"""GDIS 匯入預覽批次與確認寫入。SQL 只放這裡。"""
from __future__ import annotations

import json
import re
from typing import Optional

from database.manager import db_manager
from repository.gdis_catalog import PATHS, TYPE_NAMES
from repository.periods import FAR_FUTURE, as_date, check_periods, covered
from repository.power_units import clean_meters

DEMO_UNITS = ("TC-1", "TC-3", "TC-GT1", "TC-W")


async def seed_catalog() -> None:
    for (level, type_id), (name, parent, priv) in TYPE_NAMES.items():
        await db_manager.aexecute(
            """
            INSERT INTO gdis_unit_type (type_level, type_id, type_name, parent_id, is_private)
            VALUES (:lv, :id, :n, :p, :priv)
            ON CONFLICT (type_level, type_id) DO UPDATE
            SET type_name = EXCLUDED.type_name, parent_id = EXCLUDED.parent_id, is_private = EXCLUDED.is_private
            """,
            {"lv": level, "id": type_id, "n": name, "p": parent, "priv": priv},
        )
    for (t1, t2, t3, t4), (op, own, fuel, load) in PATHS.items():
        await db_manager.aexecute(
            """
            INSERT INTO gdis_path (
                unit_type1, unit_type2, unit_type3, unit_type4,
                operating_type, ownership, fuel_code, is_load
            )
            VALUES (:t1, :t2, :t3, :t4, :op, :own, :fuel, :load)
            ON CONFLICT (unit_type1, unit_type2, unit_type3, unit_type4) DO UPDATE
            SET operating_type = EXCLUDED.operating_type, ownership = EXCLUDED.ownership,
                fuel_code = EXCLUDED.fuel_code, is_load = EXCLUDED.is_load
            """,
            {"t1": t1, "t2": t2, "t3": t3, "t4": t4, "op": op, "own": own, "fuel": fuel, "load": load},
        )


async def save_preview(actor: str, payload: dict) -> str:
    row = await db_manager.aexecute_returning(
        """
        INSERT INTO gdis_import_batch (created_by, payload)
        VALUES (:a, :p)
        RETURNING batch_id
        """,
        {"a": actor, "p": payload},
    )
    return str(row["batch_id"])


async def get_batch(batch_id: str) -> Optional[dict]:
    rows = await db_manager.aquery(
        "SELECT batch_id, created_by, created_at, status, payload FROM gdis_import_batch WHERE batch_id = :id",
        {"id": batch_id},
    )
    if not rows:
        return None
    row = rows[0]
    payload = row["payload"]
    if isinstance(payload, str):
        payload = json.loads(payload)
    row["payload"] = payload
    row["batch_id"] = str(row["batch_id"])
    return row


async def clear_demo(tx) -> None:
    rows = await tx.query(
        """
        SELECT u.unit_id, u.unit_code, u.unit_name FROM unit u
        WHERE u.unit_code = ANY(string_to_array(:codes, ','))
        """,
        {"codes": ",".join(DEMO_UNITS)},
    )
    if not rows:
        return
    demo_ids = {r["unit_id"] for r in rows}
    workspaces = await tx.query("SELECT repo_id, user_id, blocks FROM outage_workspace")
    for ws in workspaces:
        blocks = [b for b in (ws["blocks"] or []) if b.get("unit_id") not in demo_ids]
        if len(blocks) != len(ws["blocks"] or []):
            await tx.execute(
                """
                UPDATE outage_workspace SET blocks = :b, updated_at = now()
                WHERE repo_id = :r AND user_id = :u
                """,
                {"b": blocks, "r": ws["repo_id"], "u": ws["user_id"]},
            )
    for row in rows:
        used = await tx.query(
            "SELECT 1 FROM outage_commit WHERE snapshot->'blocks' @> :probe::jsonb LIMIT 1",
            {"probe": [{"unit_id": row["unit_id"]}]},
        )
        if used:
            await tx.execute("DELETE FROM unit_period WHERE unit_id = :id", {"id": row["unit_id"]})
            name = row["unit_name"] if str(row["unit_name"]).startswith("示範-") else f"示範-{row['unit_name']}"
            await tx.execute(
                """
                UPDATE unit SET unit_name = :n, review_pending = false, review_note = NULL, updated_at = now()
                WHERE unit_id = :id
                """,
                {"n": name[:64], "id": row["unit_id"]},
            )
        else:
            await tx.execute("DELETE FROM unit WHERE unit_id = :id", {"id": row["unit_id"]})


def _validate_payload(payload: dict) -> None:
    plants = {p["plant_code"]: p for p in payload["plants"]}
    for plant in payload["plants"]:
        check_periods(plant["periods"])
        if not re_code(plant["plant_code"]):
            raise ValueError("PLANT_CODE_INVALID")
    for unit in payload["units"]:
        if not re_code(unit["unit_code"]):
            raise ValueError("UNIT_CODE_INVALID")
        if unit["periods"]:
            check_periods(unit["periods"])
            plant = plants.get(unit["plant_code"])
            if not plant:
                raise ValueError("PLANT_NOT_FOUND")
            for p in unit["periods"]:
                start = as_date(p["effective_from"])
                end = as_date(p.get("effective_to")) or FAR_FUTURE
                if not covered(start, end, plant["periods"]):
                    raise ValueError("UNIT_OUT_OF_PLANT")


def re_code(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{1,32}", value or ""))


async def commit_preview(batch_id: str, clear_demo_data: bool = True) -> dict:
    batch = await get_batch(batch_id)
    if not batch:
        raise ValueError("BATCH_NOT_FOUND")
    if batch["status"] != "preview":
        raise ValueError("BATCH_COMMITTED")
    payload = batch["payload"]
    _validate_payload(payload)
    fuels = {r["fuel_code"]: r["fuel_id"] for r in await db_manager.aquery("SELECT fuel_id, fuel_code FROM fuel")}

    async with db_manager.atransaction() as tx:
        if clear_demo_data:
            await clear_demo(tx)
        plant_ids: dict[str, str] = {}
        for plant in payload["plants"]:
            existing = await tx.query("SELECT plant_id FROM plant WHERE plant_code = :c", {"c": plant["plant_code"]})
            if existing:
                plant_id = existing[0]["plant_id"]
                await tx.execute(
                    """
                    UPDATE plant SET plant_name = :n, ownership = 'own', updated_at = now()
                    WHERE plant_id = :id
                    """,
                    {"n": plant["plant_name"], "id": plant_id},
                )
            else:
                row = await tx.execute_returning(
                    """
                    INSERT INTO plant (plant_code, plant_name, ownership, sort_order)
                    VALUES (:c, :n, 'own', 0)
                    RETURNING plant_id
                    """,
                    {"c": plant["plant_code"], "n": plant["plant_name"]},
                )
                plant_id = row["plant_id"]
            plant_ids[plant["plant_code"]] = plant_id
            await tx.execute("DELETE FROM plant_period WHERE plant_id = :id", {"id": plant_id})
            for p in plant["periods"]:
                await tx.execute(
                    """
                    INSERT INTO plant_period (plant_id, effective_from, effective_to)
                    VALUES (:id, :f, :t)
                    """,
                    {"id": plant_id, "f": as_date(p["effective_from"]), "t": as_date(p.get("effective_to"))},
                )

        unit_ids: dict[str, str] = {}
        for unit in payload["units"]:
            fuel_id = fuels.get(unit["fuel_code"] or "")
            if not fuel_id:
                raise ValueError("FUEL_NOT_FOUND")
            plant_id = plant_ids[unit["plant_code"]]
            existing = await tx.query("SELECT unit_id FROM unit WHERE unit_code = :c", {"c": unit["unit_code"]})
            reasons = [str(item).strip() for item in (unit.get("review_reasons") or []) if str(item).strip()]
            fields = {
                "plant_id": plant_id,
                "unit_code": unit["unit_code"],
                "unit_name": unit["unit_name"],
                "ownership": unit["ownership"],
                "review_pending": unit["review_pending"],
                "review_note": "、".join(reasons)[:500] if unit["review_pending"] and reasons else None,
            }
            if existing:
                unit_id = existing[0]["unit_id"]
                await tx.execute(
                    """
                    UPDATE unit SET plant_id = :plant_id, unit_name = :unit_name,
                        ownership = :ownership,
                        review_pending = :review_pending,
                        review_note = :review_note,
                        updated_at = now()
                    WHERE unit_id = :unit_id
                    """,
                    {**fields, "unit_id": unit_id},
                )
            else:
                row = await tx.execute_returning(
                    """
                    INSERT INTO unit (
                        plant_id, unit_code, unit_name, ownership, review_pending, review_note, sort_order
                    )
                    VALUES (
                        :plant_id, :unit_code, :unit_name, :ownership, :review_pending, :review_note, 0
                    )
                    RETURNING unit_id
                    """,
                    fields,
                )
                unit_id = row["unit_id"]
            unit_ids[unit["unit_code"]] = unit_id
            await tx.execute("DELETE FROM unit_period WHERE unit_id = :id", {"id": unit_id})
            for p in unit["periods"]:
                await tx.execute(
                    """
                    INSERT INTO unit_period (
                        unit_id, effective_from, effective_to, status, capacity_mw,
                        primary_fuel_id, secondary_fuel_id
                    )
                    VALUES (:u, :f, :t, :s, :c, :pf, NULL)
                    """,
                    {
                        "u": unit_id,
                        "f": as_date(p["effective_from"]),
                        "t": as_date(p.get("effective_to")),
                        "s": p["status"],
                        "c": p["capacity_mw"],
                        "pf": fuel_id,
                    },
                )

        seen_factory = set()
        for item in payload["factory_maps"]:
            key = (item["factory_id"], item["plant_code"])
            if key in seen_factory:
                continue
            seen_factory.add(key)
            await tx.execute(
                """
                INSERT INTO gdis_factory_map (factory_id, factory_name, plant_code, plant_name, confirmed)
                VALUES (:id, :n, :c, :p, true)
                ON CONFLICT (factory_id, plant_code) DO UPDATE
                SET factory_name = EXCLUDED.factory_name,
                    plant_name = EXCLUDED.plant_name, confirmed = true, updated_at = now()
                """,
                {
                    "id": item["factory_id"],
                    "n": item["factory_name"][:128],
                    "c": item["plant_code"],
                    "p": item["plant_name"],
                },
            )

        for link in payload["links"]:
            await tx.execute(
                """
                INSERT INTO gdis_unit_link (
                    gdis_unit_id, unit_id, link_role, factory_id, unit_name, unit_number,
                    unit_type1, unit_type2, unit_type3, unit_type4, electricity_no
                )
                VALUES (:gid, :uid, :role, :fid, :n, :num, :t1, :t2, :t3, :t4, :m)
                ON CONFLICT (gdis_unit_id) DO UPDATE
                SET unit_id = EXCLUDED.unit_id, link_role = EXCLUDED.link_role,
                    factory_id = EXCLUDED.factory_id, unit_name = EXCLUDED.unit_name,
                    unit_number = EXCLUDED.unit_number, unit_type1 = EXCLUDED.unit_type1,
                    unit_type2 = EXCLUDED.unit_type2, unit_type3 = EXCLUDED.unit_type3,
                    unit_type4 = EXCLUDED.unit_type4, electricity_no = EXCLUDED.electricity_no,
                    updated_at = now()
                """,
                {
                    "gid": link["gdis_unit_id"],
                    "uid": unit_ids.get(link["unit_code"]),
                    "role": link["link_role"],
                    "fid": link["factory_id"],
                    "n": (link["unit_name"] or "")[:128],
                    "num": link["unit_number"],
                    "t1": link["unit_type1"],
                    "t2": link["unit_type2"],
                    "t3": link["unit_type3"],
                    "t4": link["unit_type4"],
                    "m": link["electricity_no"],
                },
            )

        meters_by: dict[str, list[str]] = {}
        for link in payload["links"]:
            code = link["unit_code"]
            meter = (link.get("electricity_no") or "").strip()
            if not meter:
                continue
            meters_by.setdefault(code, [])
            if meter not in meters_by[code]:
                meters_by[code].append(meter)
        for code, unit_id in unit_ids.items():
            meters = clean_meters(meters_by.get(code, []))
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

        await tx.execute(
            "UPDATE gdis_import_batch SET status = 'committed' WHERE batch_id = :id",
            {"id": batch_id},
        )

    return {
        "batch_id": batch_id,
        "plant_count": len(payload["plants"]),
        "unit_count": len(payload["units"]),
        "link_count": len(payload["links"]),
        "review_count": payload["review_count"],
    }
