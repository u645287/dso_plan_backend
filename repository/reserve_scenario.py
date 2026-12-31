"""大修備轉容量情境：年度具名情境，不跟 commit 綁在一起。"""
from __future__ import annotations

import asyncio
from typing import Any, Iterable, Optional

from database.manager import db_manager
from repository import outage_core as core
from repository import outage_vcs as vcs
from repository import reserve_calc
from repository.periods import check_periods


class ReserveError(ValueError):
    def __init__(self, code: str, data: Any = None):
        super().__init__(code)
        self.data = data


def _iso(value) -> Optional[str]:
    if value is None:
        return None
    return str(value)[:10]


def _num(value) -> float:
    return round(float(value), 2)


def _period_span(row: dict) -> dict:
    return {"effective_from": _iso(row["effective_from"]), "effective_to": _iso(row.get("effective_to"))}


def _scenario_head(row: dict) -> dict:
    return {
        "scenario_id": row["scenario_id"],
        "year": row["year"],
        "name": row["name"],
        "note": row["note"] or "",
        "default_threshold_pct": _num(row["default_threshold_pct"]),
        "created_by": row["created_by"],
        "created_at": row["created_at"].isoformat() if hasattr(row["created_at"], "isoformat") else str(row["created_at"]),
        "updated_at": row["updated_at"].isoformat() if hasattr(row["updated_at"], "isoformat") else str(row["updated_at"]),
    }


async def _scenario_row(tx, year: int, scenario_id: int, lock: bool = False) -> dict:
    rows = await tx.query(
        f"""
        SELECT scenario_id, year, name, note, default_threshold_pct, created_by, created_at, updated_at
        FROM reserve_scenario
        WHERE year = :y AND scenario_id = :id
        {'FOR UPDATE' if lock else ''}
        """,
        {"y": year, "id": scenario_id},
    )
    if not rows:
        raise ReserveError("SCENARIO_NOT_FOUND")
    return rows[0]


async def _name_taken(tx, year: int, name: str, exclude_id: Optional[int] = None) -> bool:
    sql = "SELECT 1 FROM reserve_scenario WHERE year = :y AND name = :n"
    params: dict = {"y": year, "n": name}
    if exclude_id is not None:
        sql += " AND scenario_id <> :id"
        params["id"] = exclude_id
    return bool(await tx.query(sql, params))


def _validate_tables(demand: list[dict]) -> None:
    try:
        check_periods(demand)
    except ValueError as exc:
        raise ReserveError(str(exc)) from exc


async def _load_full(tx, row: dict) -> dict:
    sid = row["scenario_id"]
    demand = await tx.query(
        """
        SELECT effective_from, effective_to, day_load_mw, night_load_mw,
               day_solar_mw, night_solar_mw, day_wind_mw, night_wind_mw
        FROM reserve_demand WHERE scenario_id = :id ORDER BY effective_from
        """,
        {"id": sid},
    )
    out = _scenario_head(row)
    out["demand"] = [
        {
            **_period_span(p),
            "day_load_mw": _num(p["day_load_mw"]),
            "night_load_mw": _num(p["night_load_mw"]),
            "day_solar_mw": _num(p["day_solar_mw"]),
            "night_solar_mw": _num(p["night_solar_mw"]),
            "day_wind_mw": _num(p["day_wind_mw"]),
            "night_wind_mw": _num(p["night_wind_mw"]),
        }
        for p in demand
    ]
    return out


async def _replace_children(tx, scenario_id: int, demand: list[dict]) -> None:
    await tx.execute("DELETE FROM reserve_demand WHERE scenario_id = :id", {"id": scenario_id})
    for p in demand:
        await tx.execute(
            """
            INSERT INTO reserve_demand (
                scenario_id, effective_from, effective_to,
                day_load_mw, night_load_mw, day_solar_mw, night_solar_mw, day_wind_mw, night_wind_mw
            ) VALUES (
                :id, :f, :t, :dl, :nl, :ds, :ns, :dw, :nw
            )
            """,
            {
                "id": scenario_id,
                "f": p["effective_from"],
                "t": p.get("effective_to"),
                "dl": p["day_load_mw"],
                "nl": p["night_load_mw"],
                "ds": p.get("day_solar_mw") or 0,
                "ns": p.get("night_solar_mw") or 0,
                "dw": p.get("day_wind_mw") or 0,
                "nw": p.get("night_wind_mw") or 0,
            },
        )


async def alist_scenarios(year: int) -> list[dict]:
    rows = await db_manager.aquery(
        """
        SELECT scenario_id, year, name, note, default_threshold_pct, created_by, created_at, updated_at
        FROM reserve_scenario WHERE year = :y
        ORDER BY scenario_id
        """,
        {"y": year},
    )
    return [_scenario_head(r) for r in rows]


async def aget_scenario(year: int, scenario_id: int) -> dict:
    async with db_manager.atransaction() as tx:
        return await _load_full(tx, await _scenario_row(tx, year, scenario_id))


async def acreate_scenario(
    year: int,
    name: str,
    actor: str,
    note: str = "",
    default_threshold_pct: float = 10,
    copy_from: Optional[int] = None,
) -> dict:
    name = name.strip()
    async with db_manager.atransaction() as tx:
        if await _name_taken(tx, year, name):
            raise ReserveError("SCENARIO_NAME_TAKEN")
        source = None
        if copy_from is not None:
            source = await _load_full(tx, await _scenario_row(tx, year, copy_from))
            default_threshold_pct = source["default_threshold_pct"]
            if not note:
                note = source["note"]
        created = await tx.execute_returning(
            """
            INSERT INTO reserve_scenario (year, name, note, default_threshold_pct, created_by)
            VALUES (:y, :n, :o, :p, :u)
            RETURNING scenario_id, year, name, note, default_threshold_pct, created_by, created_at, updated_at
            """,
            {"y": year, "n": name, "o": note or "", "p": default_threshold_pct, "u": actor},
        )
        if source:
            await _replace_children(tx, created["scenario_id"], source["demand"])
        return await _load_full(tx, created)


async def asave_scenario(year: int, scenario_id: int, body: dict) -> dict:
    demand = body.get("demand") or []
    _validate_tables(demand)
    name = body["name"].strip()
    async with db_manager.atransaction() as tx:
        await _scenario_row(tx, year, scenario_id, lock=True)
        if await _name_taken(tx, year, name, exclude_id=scenario_id):
            raise ReserveError("SCENARIO_NAME_TAKEN")
        await tx.execute(
            """
            UPDATE reserve_scenario
            SET name = :n, note = :o, default_threshold_pct = :p, updated_at = now()
            WHERE scenario_id = :id
            """,
            {"n": name, "o": body.get("note") or "", "p": body.get("default_threshold_pct", 10), "id": scenario_id},
        )
        await _replace_children(tx, scenario_id, demand)
        return await _load_full(tx, await _scenario_row(tx, year, scenario_id))


async def adelete_scenario(year: int, scenario_id: int) -> None:
    async with db_manager.atransaction() as tx:
        await _scenario_row(tx, year, scenario_id, lock=True)
        await tx.execute("DELETE FROM reserve_scenario WHERE scenario_id = :id", {"id": scenario_id})


async def _pending_ids() -> frozenset:
    rows = await db_manager.aquery(
        """
        SELECT pu.physical_unit_id AS unit_id
        FROM physical_unit pu
        JOIN unit u ON u.unit_id = pu.unit_id
        WHERE u.review_pending
        """
    )
    return frozenset(r["unit_id"] for r in rows)


def _id_csv(ids: Iterable) -> str:
    return ",".join(str(int(i)) for i in ids)


async def _unit_names(unit_ids: Optional[Iterable] = None) -> dict:
    ids = None if unit_ids is None else [int(x) for x in unit_ids]
    if ids is not None and not ids:
        return {}
    where = ""
    params = None
    if ids is not None:
        where = "WHERE pu.physical_unit_id = ANY(CAST(string_to_array(:ids, ',') AS bigint[]))"
        params = {"ids": _id_csv(ids)}
    rows = await db_manager.aquery(
        f"""
        SELECT pu.physical_unit_id AS unit_id,
               CASE
                 WHEN pu.physical_name = u.unit_name THEN u.unit_name
                 ELSE u.unit_name || ' · ' || pu.physical_name
               END AS unit_name
        FROM physical_unit pu
        JOIN unit u ON u.unit_id = pu.unit_id
        {where}
        """,
        params,
    )
    return {r["unit_id"]: r["unit_name"] for r in rows}


_INPUT_CACHE: dict = {"stamp": None, "pending": None, "periods": None, "names": None}


def _stamp_key(row: dict) -> tuple:
    def _txt(value):
        return value.isoformat() if hasattr(value, "isoformat") else str(value)

    return (
        int(row["pup_max"]),
        int(row["pup_n"]),
        _txt(row["pp_max"]),
        int(row["pp_n"]),
        _txt(row["fuel_ts"]),
        _txt(row["unit_ts"]),
        _txt(row["pu_ts"]),
    )


async def _reserve_stamp() -> tuple:
    rows = await db_manager.aquery(
        """
        SELECT
          (SELECT COALESCE(MAX(period_id), 0) FROM physical_unit_period) AS pup_max,
          (SELECT COUNT(*) FROM physical_unit_period) AS pup_n,
          (SELECT COALESCE(MAX(updated_at), TIMESTAMPTZ 'epoch') FROM management) AS pp_max,
          (SELECT COUNT(*) FROM management) AS pp_n,
          (SELECT COALESCE(MAX(updated_at), TIMESTAMPTZ 'epoch') FROM fuel) AS fuel_ts,
          (SELECT COALESCE(MAX(updated_at), TIMESTAMPTZ 'epoch') FROM unit) AS unit_ts,
          (SELECT COALESCE(MAX(updated_at), TIMESTAMPTZ 'epoch') FROM physical_unit) AS pu_ts
        """
    )
    return _stamp_key(rows[0])


async def awarm_inputs() -> None:
    await _reserve_inputs()


async def _reserve_inputs() -> tuple[frozenset, dict, dict]:
    stamp = await _reserve_stamp()
    if _INPUT_CACHE["stamp"] == stamp and _INPUT_CACHE["periods"] is not None:
        return _INPUT_CACHE["pending"], _INPUT_CACHE["periods"], _INPUT_CACHE["names"]
    pending = await _pending_ids()
    periods = await vcs.areserve_periods(pending)
    names = await _unit_names(periods.keys())
    _INPUT_CACHE.update(stamp=stamp, pending=pending, periods=periods, names=names)
    return pending, periods, names


async def _main_blocks(year: int) -> tuple[list[dict], list[dict], Optional[int]]:
    rows = await db_manager.aquery("SELECT repo_id FROM outage_repo WHERE plan_year = :y", {"y": year})
    if not rows:
        raise ReserveError("REPO_NOT_FOUND")
    repo_id = rows[0]["repo_id"]
    heads = await db_manager.aquery(
        """
        SELECT c.commit_id, c.snapshot
        FROM outage_ref f JOIN outage_commit c ON c.commit_id = f.commit_id
        WHERE f.repo_id = :r AND f.ref_type = 'branch' AND f.name = 'main'
        """,
        {"r": repo_id},
    )
    if not heads:
        raise ReserveError("COMMIT_NOT_FOUND")
    snap = heads[0]["snapshot"] or {}
    return (
        core.sorted_blocks(snap.get("blocks") or []),
        core.sorted_adjustments(snap.get("adjustments") or []),
        heads[0]["commit_id"],
    )


async def _commit_snapshot(year: int, commit_id: int) -> tuple[list[dict], list[dict]]:
    rows = await db_manager.aquery("SELECT repo_id FROM outage_repo WHERE plan_year = :y", {"y": year})
    if not rows:
        raise ReserveError("REPO_NOT_FOUND")
    found = await db_manager.aquery(
        "SELECT snapshot FROM outage_commit WHERE repo_id = :r AND commit_id = :c",
        {"r": rows[0]["repo_id"], "c": commit_id},
    )
    if not found:
        raise ReserveError("COMMIT_NOT_FOUND")
    snap = found[0]["snapshot"] or {}
    return core.sorted_blocks(snap.get("blocks") or []), core.sorted_adjustments(snap.get("adjustments") or [])


async def acompute(
    year: int,
    scenario_id: int,
    blocks: Optional[list[dict]] = None,
    commit_id: Optional[int] = None,
    adjustments: Optional[list[dict]] = None,
) -> dict:
    used_commit = None
    inputs_task = asyncio.create_task(_reserve_inputs())
    scenario_task = asyncio.create_task(aget_scenario(year, scenario_id))
    if blocks is None:
        snap_task = asyncio.create_task(
            _commit_snapshot(year, commit_id) if commit_id is not None else _main_blocks(year)
        )
        scenario, snap, inputs = await asyncio.gather(scenario_task, snap_task, inputs_task)
        if commit_id is not None:
            blocks, adjustments = snap
            used_commit = commit_id
        else:
            blocks, adjustments, used_commit = snap
    else:
        if adjustments is None:
            adjustments = []
        scenario, inputs = await asyncio.gather(scenario_task, inputs_task)
    pending, periods, names = inputs
    result = reserve_calc.compute(
        year,
        scenario,
        blocks,
        periods,
        pending,
        names,
        adjustments,
    )
    result["commit_id"] = used_commit
    result["block_count"] = len(blocks)
    result["adjust_count"] = len(adjustments or [])
    return result


async def afind_scenario(year: int, key: str) -> Optional[dict]:
    key = (key or "").strip()
    if not key:
        rows = await alist_scenarios(year)
        return rows[0] if rows else None
    if key.isdigit() and int(key) >= 1:
        try:
            return await aget_scenario(year, int(key))
        except ReserveError:
            return None
    rows = await db_manager.aquery(
        "SELECT scenario_id FROM reserve_scenario WHERE year = :y AND name = :n",
        {"y": year, "n": key},
    )
    if not rows:
        return None
    return await aget_scenario(year, rows[0]["scenario_id"])
