"""大修排程版本庫：每個年度一個 repo，commit 存完整方塊快照。"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Iterable, Optional

from database.manager import db_manager
from repository import outage_core as core
from repository.periods import overlaps_year

MAIN = "main"
_REF_NAME = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9_.\-/\u4e00-\u9fff]{0,63}$")
_SCREEN_CACHE: dict[tuple, tuple] = {}
_STAMP_CACHE: dict[tuple, tuple] = {}
_STAMP_TTL = 2.0


class VcsError(ValueError):
    def __init__(self, code: str, data: Any = None):
        super().__init__(code)
        self.data = data


def _check_ref_name(name: str) -> str:
    name = name.strip()
    if not _REF_NAME.match(name) or ".." in name or name.endswith("/"):
        raise VcsError("REF_NAME_INVALID")
    return name


def _is_id(value) -> bool:
    try:
        return int(value) >= 1
    except (TypeError, ValueError):
        return False


# ---------- 讀取輔助 ----------


async def _repo(tx, year: int, lock: bool = False) -> dict:
    rows = await tx.query(
        f"SELECT repo_id, plan_year, title FROM outage_repo WHERE plan_year = :y {'FOR UPDATE' if lock else ''}",
        {"y": year},
    )
    if not rows:
        raise VcsError("REPO_NOT_FOUND")
    return rows[0]


async def _commit(tx, repo_id: str, commit_id: str) -> dict:
    if not _is_id(commit_id):
        raise VcsError("COMMIT_NOT_FOUND")
    commit_id = int(commit_id)
    rows = await tx.query(
        """
        SELECT commit_id, parents::text[] AS parents, snapshot, message, author, created_at
        FROM outage_commit WHERE repo_id = :r AND commit_id = :c
        """,
        {"r": repo_id, "c": commit_id},
    )
    if not rows:
        raise VcsError("COMMIT_NOT_FOUND")
    return _commit_out(rows[0])


def _commit_out(row: dict) -> dict:
    snap = row.get("snapshot") or {}
    return {
        "commit_id": row["commit_id"],
        "parents": [int(x) for x in (row.get("parents") or [])],
        "blocks": core.sorted_blocks(snap.get("blocks") or []),
        "adjustments": core.sorted_adjustments(snap.get("adjustments") or []),
        "message": row["message"],
        "author": row["author"],
        "created_at": row["created_at"].isoformat() if hasattr(row["created_at"], "isoformat") else str(row["created_at"]),
    }


async def _branch_head(tx, repo_id: str, name: str) -> Optional[str]:
    rows = await tx.query(
        "SELECT commit_id FROM outage_ref WHERE repo_id = :r AND ref_type = 'branch' AND name = :n",
        {"r": repo_id, "n": name},
    )
    return rows[0]["commit_id"] if rows else None


async def _graph(tx, repo_id: str) -> tuple[dict[str, list[str]], dict[str, str]]:
    rows = await tx.query(
        "SELECT commit_id, parents::text[] AS parents, created_at FROM outage_commit WHERE repo_id = :r",
        {"r": repo_id},
    )
    graph = {r["commit_id"]: [int(x) for x in (r["parents"] or [])] for r in rows}
    created = {r["commit_id"]: r["created_at"].isoformat() for r in rows}
    return graph, created


def _id_csv(ids: Iterable) -> str:
    return ",".join(str(int(i)) for i in ids)


def _as_unit_id(value) -> Optional[int]:
    try:
        uid = int(value)
    except (TypeError, ValueError):
        return None
    return uid if uid >= 1 else None


def _block_unit_ids(*groups: Optional[Iterable[dict]]) -> list[int]:
    seen: set[int] = set()
    out: list[int] = []
    for blocks in groups:
        for raw in blocks or []:
            uid = _as_unit_id(raw.get("unit_id") if isinstance(raw, dict) else None)
            if uid is None or uid in seen:
                continue
            seen.add(uid)
            out.append(uid)
    return out


async def _query(tx, sql: str, params: Optional[dict] = None) -> list[dict]:
    if tx is not None:
        return await tx.query(sql, params)
    return await db_manager.aquery(sql, params)


def _ids_clause(column: str, ids: Optional[list[int]]) -> tuple[str, Optional[dict]]:
    if ids is None:
        return "", None
    if not ids:
        return "WHERE FALSE", None
    return f"WHERE {column} = ANY(CAST(string_to_array(:ids, ',') AS bigint[]))", {"ids": _id_csv(ids)}


async def unit_periods(tx=None, unit_ids: Optional[Iterable] = None) -> dict[int, list[dict]]:
    from repository.periods import resolve_physical_periods

    ids = None if unit_ids is None else [uid for uid in (_as_unit_id(x) for x in unit_ids) if uid is not None]
    where, params = _ids_clause("pup.physical_unit_id", ids)
    unit_where, unit_params = _ids_clause("pu.physical_unit_id", ids)
    sql = f"""
        SELECT pup.physical_unit_id AS unit_id, pup.effective_from, pup.effective_to, pup.status,
               pup.capacity_mw, f.outage_exempt, u.management_id
        FROM physical_unit_period pup
        LEFT JOIN fuel f ON f.fuel_id = pup.primary_fuel_id
        JOIN physical_unit pu ON pu.physical_unit_id = pup.physical_unit_id
        JOIN unit u ON u.unit_id = pu.unit_id
        {where}
        ORDER BY pup.effective_from NULLS FIRST
    """
    rows = await _query(tx, sql, params)
    grouped: dict = {}
    for r in rows:
        grouped.setdefault(r["unit_id"], []).append(
            {
                "effective_from": r["effective_from"],
                "effective_to": r["effective_to"],
                "status": r["status"],
                "capacity_mw": float(r["capacity_mw"]),
                "outage_exempt": bool(r["outage_exempt"]),
            }
        )
    out: dict[int, list[dict]] = {}
    for unit_id, periods in grouped.items():
        out[unit_id] = resolve_physical_periods(periods)
    units = await _query(
        tx,
        f"SELECT pu.physical_unit_id AS unit_id FROM physical_unit pu {unit_where}",
        unit_params,
    )
    for u in units:
        out.setdefault(u["unit_id"], [])
    return out


def exempt_from_periods(periods: dict) -> frozenset:
    return frozenset(
        unit_id
        for unit_id, rows in periods.items()
        if rows and all(row.get("outage_exempt") for row in rows)
    )


async def exempt_units(tx, unit_ids: Optional[Iterable] = None) -> frozenset:
    return exempt_from_periods(await unit_periods(tx, unit_ids))


async def pending_units(tx, unit_ids: Optional[Iterable] = None) -> frozenset:
    ids = None if unit_ids is None else [uid for uid in (_as_unit_id(x) for x in unit_ids) if uid is not None]
    where, params = _ids_clause("pu.physical_unit_id", ids)
    extra = "AND u.review_pending" if where else "WHERE u.review_pending"
    if where == "WHERE FALSE":
        return frozenset()
    rows = await tx.query(
        f"""
        SELECT pu.physical_unit_id AS unit_id
        FROM physical_unit pu
        JOIN unit u ON u.unit_id = pu.unit_id
        {where} {extra}
        """,
        params,
    )
    return frozenset(r["unit_id"] for r in rows)


async def out_of_scope_units(tx, unit_ids: Optional[Iterable] = None) -> frozenset:
    ids = None if unit_ids is None else [uid for uid in (_as_unit_id(x) for x in unit_ids) if uid is not None]
    where, params = _ids_clause("pu.physical_unit_id", ids)
    extra = "AND (p.management_kind <> 'plant' OR p.ownership <> 'own')" if where else "WHERE p.management_kind <> 'plant' OR p.ownership <> 'own'"
    if where == "WHERE FALSE":
        return frozenset()
    rows = await tx.query(
        f"""
        SELECT pu.physical_unit_id AS unit_id
        FROM physical_unit pu
        JOIN unit u ON u.unit_id = pu.unit_id
        JOIN management p ON p.management_id = u.management_id
        {where} {extra}
        """,
        params,
    )
    return frozenset(r["unit_id"] for r in rows)


async def _validation_context(tx, *block_groups: Optional[Iterable[dict]]) -> tuple[dict, frozenset, frozenset, frozenset]:
    ids = _block_unit_ids(*block_groups)
    periods = await unit_periods(tx, ids)
    return periods, exempt_from_periods(periods), await pending_units(tx, ids), await out_of_scope_units(tx, ids)


async def _issues(
    tx,
    blocks: list[dict],
    year: int,
    adjustments: Optional[list[dict]] = None,
    context: Optional[tuple[dict, frozenset, frozenset, frozenset]] = None,
) -> list[dict]:
    periods, exempt, pending, out_of_scope = context or await _validation_context(tx, blocks)
    issues = core.validate_blocks(blocks, year, periods, exempt, pending, out_of_scope)
    issues.extend(core.validate_adjustments(adjustments or [], year))
    return issues


async def _reflog(tx, repo_id: str, ref_name: str, old: Optional[str], new: Optional[str], action: str, actor: str):
    await tx.execute(
        """
        INSERT INTO outage_reflog (repo_id, ref_name, old_commit, new_commit, action, actor)
        VALUES (:r, :n, :o, :c, :a, :u)
        """,
        {"r": repo_id, "n": ref_name, "o": old, "c": new, "a": action, "u": actor},
    )


async def _move_branch(tx, repo_id: str, name: str, old: Optional[str], new: str, action: str, actor: str):
    await tx.execute(
        """
        UPDATE outage_ref SET commit_id = :c, updated_by = :u, updated_at = now()
        WHERE repo_id = :r AND ref_type = 'branch' AND name = :n
        """,
        {"r": repo_id, "n": name, "c": new, "u": actor},
    )
    await _reflog(tx, repo_id, name, old, new, action, actor)


async def _insert_commit(
    tx,
    repo_id: str,
    parents: list[str],
    blocks: list[dict],
    message: str,
    author: str,
    adjustments: Optional[list[dict]] = None,
) -> str:
    row = await tx.execute_returning(
        """
        INSERT INTO outage_commit (repo_id, parents, snapshot, message, author)
        VALUES (:r, CAST(:p AS bigint[]), :s, :m, :a)
        RETURNING commit_id
        """,
        {
            "r": repo_id,
            "p": "{" + ",".join(str(x) for x in parents) + "}",
            "s": {
                "blocks": core.sorted_blocks(blocks),
                "adjustments": core.sorted_adjustments(adjustments or []),
            },
            "m": message.strip(),
            "a": author,
        },
    )
    return row["commit_id"]


# ---------- 版本庫 ----------


async def alist_repos() -> list[dict]:
    return await db_manager.aquery(
        """
        SELECT r.repo_id, r.plan_year, r.title, r.created_by, r.created_at,
               (SELECT count(*) FROM outage_commit c WHERE c.repo_id = r.repo_id) AS commit_count
        FROM outage_repo r ORDER BY r.plan_year DESC
        """
    )


async def acreate_repo(year: int, actor: str) -> dict:
    async with db_manager.atransaction() as tx:
        exists = await tx.query("SELECT 1 FROM outage_repo WHERE plan_year = :y", {"y": year})
        if exists:
            raise VcsError("REPO_EXISTS")
        repo = await tx.execute_returning(
            """
            INSERT INTO outage_repo (plan_year, title, created_by)
            VALUES (:y, :t, :u) RETURNING repo_id, plan_year, title
            """,
            {"y": year, "t": f"{year} 年度大修排程", "u": actor},
        )
        cid = await _insert_commit(tx, repo["repo_id"], [], [], f"建立 {year} 年度大修排程", actor, [])
        await tx.execute(
            """
            INSERT INTO outage_ref (repo_id, ref_type, name, commit_id, updated_by)
            VALUES (:r, 'branch', :n, :c, :u)
            """,
            {"r": repo["repo_id"], "n": MAIN, "c": cid, "u": actor},
        )
        await _reflog(tx, repo["repo_id"], MAIN, None, cid, "init", actor)
        return repo


def _outage_period(period: dict) -> dict:
    return {
        "effective_from": period.get("effective_from"),
        "effective_to": period.get("effective_to"),
        "status": period.get("status"),
        "capacity_mw": period.get("capacity_mw"),
        "primary_fuel_name": period.get("primary_fuel_name"),
        "light_color": period.get("light_color"),
        "light_opacity": period.get("light_opacity"),
        "hatched": bool(period.get("hatched")),
        "outage_exempt": bool(period.get("outage_exempt")),
    }


async def aunits_for_year(year: int, unit_ids: Optional[Iterable] = None) -> list[dict]:
    from datetime import date

    from repository.periods import resolve_physical_periods
    from repository.power_units import _PHYSICAL_PERIOD_SQL, _PHYSICAL_SQL, _period_out, apply_fuel_snapshot

    ids = None if unit_ids is None else [uid for uid in (_as_unit_id(x) for x in unit_ids) if uid is not None]
    if ids is not None and not ids:
        return []
    unit_where, params = _ids_clause("pu.physical_unit_id", ids)
    period_where, period_params = _ids_clause("pup.physical_unit_id", ids)
    physical, periods = await asyncio.gather(
        db_manager.aquery(
            f"{_PHYSICAL_SQL} {unit_where} ORDER BY p.sort_order, u.unit_code, pu.sort_order, pu.physical_code",
            params,
        ),
        db_manager.aquery(
            f"{_PHYSICAL_PERIOD_SQL} {period_where} ORDER BY pup.effective_from NULLS FIRST",
            period_params,
        ),
    )
    if not physical:
        return []
    by: dict = {}
    for r in periods:
        by.setdefault(r["physical_unit_id"], []).append(_period_out(r))
    year_start = date(year, 1, 1)
    year_end = date(year + 1, 1, 1)
    units = []
    for pu in physical:
        resolved = resolve_physical_periods(by.get(pu["physical_unit_id"], []))
        hit = []
        for p in resolved:
            start = p["effective_from"]
            end = p.get("effective_to")
            start_d = date.min if not start else (start if hasattr(start, "year") else date.fromisoformat(str(start)[:10]))
            end_d = date.fromisoformat(str(end)[:10]) if end else date(9999, 12, 31)
            if start_d < year_end and year_start < end_d:
                hit.append(p)
        covering = next(
            (
                p
                for p in hit
                if (not p.get("effective_from") or date.fromisoformat(str(p["effective_from"])[:10]) <= year_start)
                and (not p.get("effective_to") or year_start < date.fromisoformat(str(p["effective_to"])[:10]))
            ),
            hit[0] if hit else None,
        )
        u = {
            "unit_id": pu["physical_unit_id"],
            "physical_unit_id": pu["physical_unit_id"],
            "unit_code": pu["physical_code"],
            "unit_name": pu["physical_name"],
            "sort_order": pu["sort_order"],
            "virtual_unit_id": pu["unit_id"],
            "virtual_unit_code": pu["unit_code"],
            "virtual_unit_name": pu["unit_name"],
            "review_pending": bool(pu.get("review_pending")),
            "management_id": pu["management_id"],
            "management_code": pu["management_code"],
            "management_name": pu["management_name"],
            "management_sort": pu["management_sort"],
            "management_kind": pu.get("management_kind"),
            "management_ownership": pu.get("management_ownership"),
            "periods": [_outage_period(p) for p in resolved],
            "in_year": overlaps_year(resolved, year),
        }
        apply_fuel_snapshot(u, covering)
        exempt = bool(hit) and all(p.get("outage_exempt") for p in hit)
        u["outage_exempt"] = exempt
        own_plant = pu.get("management_kind") == "plant" and pu.get("management_ownership") == "own"
        u["schedulable"] = own_plant and u["in_year"] and not exempt and not u.get("review_pending")
        cap_src = covering if covering and covering.get("capacity_mw") is not None else None
        u["capacity_mw"] = float(cap_src["capacity_mw"]) if cap_src else None
        units.append(u)
    return units


async def _referenced_unit_ids(year: int, user: Optional[dict] = None) -> set[int]:
    ids: set[int] = set()
    commit_task = db_manager.aquery(
        """
        SELECT DISTINCT CAST(blk->>'unit_id' AS bigint) AS unit_id
        FROM outage_repo r
        JOIN outage_commit c ON c.repo_id = r.repo_id
        CROSS JOIN LATERAL jsonb_array_elements(COALESCE(c.snapshot->'blocks', '[]'::jsonb)) blk
        WHERE r.plan_year = :y AND blk->>'unit_id' ~ '^[0-9]+$'
        """,
        {"y": year},
    )
    if user and user.get("user_id"):
        commit_rows, ws_rows = await asyncio.gather(
            commit_task,
            db_manager.aquery(
                """
                SELECT DISTINCT CAST(blk->>'unit_id' AS bigint) AS unit_id
                FROM outage_repo r
                JOIN outage_workspace w ON w.repo_id = r.repo_id
                CROSS JOIN LATERAL jsonb_array_elements(COALESCE(w.blocks, '[]'::jsonb)) blk
                WHERE r.plan_year = :y AND w.user_id = :u AND blk->>'unit_id' ~ '^[0-9]+$'
                """,
                {"y": year, "u": user["user_id"]},
            ),
        )
        ids.update(r["unit_id"] for r in ws_rows if r.get("unit_id"))
    else:
        commit_rows = await commit_task
    ids.update(r["unit_id"] for r in commit_rows if r.get("unit_id"))
    return ids


async def _screen_stamp(year: int, user: Optional[dict] = None) -> tuple:
    uid = user.get("user_id") if user else None
    key = (year, uid)
    now = time.monotonic()
    cached = _STAMP_CACHE.get(key)
    if cached and now - cached[0] < _STAMP_TTL:
        return cached[1]
    rows = await db_manager.aquery(
        """
        SELECT
          (SELECT COALESCE(MAX(period_id), 0) FROM physical_unit_period) AS pup_max,
          (SELECT COUNT(*) FROM physical_unit_period) AS pup_n,
          (SELECT COALESCE(MAX(updated_at), TIMESTAMPTZ 'epoch') FROM management) AS pp_max,
          (SELECT COUNT(*) FROM management) AS pp_n,
          (SELECT COALESCE(MAX(updated_at), TIMESTAMPTZ 'epoch') FROM fuel) AS fuel_ts,
          (SELECT COALESCE(MAX(updated_at), TIMESTAMPTZ 'epoch') FROM unit) AS unit_ts,
          (SELECT COALESCE(MAX(updated_at), TIMESTAMPTZ 'epoch') FROM physical_unit) AS pu_ts,
          (SELECT COALESCE(MAX(c.commit_id), 0)
             FROM outage_commit c JOIN outage_repo r ON r.repo_id = c.repo_id
            WHERE r.plan_year = :y) AS commit_max,
          (SELECT COUNT(*)
             FROM outage_commit c JOIN outage_repo r ON r.repo_id = c.repo_id
            WHERE r.plan_year = :y) AS commit_n,
          (SELECT COALESCE(MAX(w.updated_at), TIMESTAMPTZ 'epoch')
             FROM outage_workspace w JOIN outage_repo r ON r.repo_id = w.repo_id
            WHERE r.plan_year = :y AND (CAST(:u AS bigint) IS NULL OR w.user_id = CAST(:u AS bigint))) AS ws_ts
        """,
        {"y": year, "u": uid},
    )
    row = rows[0]

    def _txt(value):
        return value.isoformat() if hasattr(value, "isoformat") else str(value)

    stamp = (
        year,
        uid,
        int(row["pup_max"]),
        int(row["pup_n"]),
        _txt(row["pp_max"]),
        int(row["pp_n"]),
        _txt(row["fuel_ts"]),
        _txt(row["unit_ts"]),
        _txt(row["pu_ts"]),
        int(row["commit_max"]),
        int(row["commit_n"]),
        _txt(row["ws_ts"]),
    )
    _STAMP_CACHE[key] = (now, stamp)
    return stamp


async def ascreen_units(year: int, user: Optional[dict] = None) -> list[dict]:
    key = (year, user.get("user_id") if user else None)
    stamp = await _screen_stamp(year, user)
    cached = _SCREEN_CACHE.get(key)
    if cached and cached[0] == stamp:
        return cached[1]
    extra, candidates = await asyncio.gather(
        _referenced_unit_ids(year, user),
        db_manager.aquery(
            """
            SELECT pu.physical_unit_id AS unit_id
            FROM physical_unit pu
            JOIN unit u ON u.unit_id = pu.unit_id
            JOIN management p ON p.management_id = u.management_id
            WHERE COALESCE(u.review_pending, false) = false
              AND p.management_kind = 'plant'
              AND p.ownership = 'own'
              AND EXISTS (
                  SELECT 1
                  FROM physical_unit_period pup
                  LEFT JOIN fuel f ON f.fuel_id = pup.primary_fuel_id
                  WHERE pup.physical_unit_id = pu.physical_unit_id
                    AND pup.primary_fuel_id IS NOT NULL
                    AND COALESCE(f.outage_exempt, false) = false
              )
            """
        ),
    )
    ids = {r["unit_id"] for r in candidates} | extra
    units = await aunits_for_year(year, unit_ids=ids)
    out = [u for u in units if u["schedulable"] or u["unit_id"] in extra]
    _SCREEN_CACHE[key] = (stamp, out)
    return out


async def awarm_screen() -> None:
    repos = await alist_repos()
    if repos:
        await ascreen_units(int(repos[0]["plan_year"]), None)


async def amatch_units_for_year(year: int, text: str) -> list[dict]:
    needle = (text or "").strip().lower()
    if not needle:
        return []
    rows = await db_manager.aquery(
        """
        SELECT pu.physical_unit_id AS unit_id, pu.physical_code, pu.physical_name,
               u.unit_code, u.unit_name
        FROM physical_unit pu
        JOIN unit u ON u.unit_id = pu.unit_id
        JOIN management p ON p.management_id = u.management_id
        WHERE p.management_kind = 'plant' AND p.ownership = 'own'
        """
    )
    fields = ("physical_code", "physical_name", "unit_code", "unit_name")
    exact = [r for r in rows if any((r.get(f) or "").lower() == needle for f in fields)]
    hits = exact or [r for r in rows if any(needle in (r.get(f) or "").lower() for f in fields)]
    if not hits:
        return []
    return await aunits_for_year(year, unit_ids=[r["unit_id"] for r in hits])


async def areserve_periods(pending: Iterable = ()) -> dict:
    pending_ids = {uid for uid in (_as_unit_id(x) for x in pending) if uid is not None}
    rows = await db_manager.aquery(
        """
        SELECT pu.physical_unit_id AS unit_id
        FROM physical_unit pu
        JOIN unit u ON u.unit_id = pu.unit_id
        JOIN management p ON p.management_id = u.management_id
        WHERE COALESCE(u.review_pending, false) = false
          AND p.management_kind = 'plant'
          AND p.ownership = 'own'
          AND EXISTS (
              SELECT 1
              FROM physical_unit_period pup
              LEFT JOIN fuel f ON f.fuel_id = pup.primary_fuel_id
              WHERE pup.physical_unit_id = pu.physical_unit_id
                AND pup.primary_fuel_id IS NOT NULL
                AND COALESCE(f.outage_exempt, false) = false
          )
        """
    )
    ids = [r["unit_id"] for r in rows if r["unit_id"] not in pending_ids]
    return reserve_unit_periods(await unit_periods(unit_ids=ids), pending_ids)


def reserve_unit_periods(periods: dict, pending: Iterable = ()) -> dict:
    pending_ids = {_as_unit_id(x) for x in pending}
    pending_ids.discard(None)
    out = {}
    for unit_id, rows in periods.items():
        uid = _as_unit_id(unit_id)
        if uid is None or uid in pending_ids:
            continue
        if not rows or all(row.get("outage_exempt") for row in rows):
            continue
        out[unit_id] = rows
    return out


# ---------- 工作區 ----------


async def _workspace_row(tx, repo_id: str, user: dict, lock: bool = False) -> dict:
    sql = f"""
        SELECT branch_name, base_commit_id, blocks, adjustments, merge_head_id, merge_label, conflicts, updated_at
        FROM outage_workspace WHERE repo_id = :r AND user_id = :u {'FOR UPDATE' if lock else ''}
    """
    rows = await tx.query(sql, {"r": repo_id, "u": user["user_id"]})
    if rows:
        return rows[0]
    head = await _branch_head(tx, repo_id, MAIN)
    base = await _commit(tx, repo_id, head)
    await tx.execute(
        """
        INSERT INTO outage_workspace (repo_id, user_id, branch_name, base_commit_id, blocks, adjustments)
        VALUES (:r, :u, :b, :c, :blocks, :adjustments)
        ON CONFLICT (repo_id, user_id) DO NOTHING
        """,
        {
            "r": repo_id,
            "u": user["user_id"],
            "b": MAIN,
            "c": head,
            "blocks": base["blocks"],
            "adjustments": base["adjustments"],
        },
    )
    rows = await tx.query(sql, {"r": repo_id, "u": user["user_id"]})
    return rows[0]


async def _store_workspace(tx, repo_id: str, user: dict, **fields) -> None:
    sets = ", ".join(f"{k} = :{k}" for k in fields)
    params = {"r": repo_id, "u": user["user_id"], **fields}
    await tx.execute(
        f"UPDATE outage_workspace SET {sets}, updated_at = clock_timestamp() WHERE repo_id = :r AND user_id = :u",
        params,
    )


async def _state(tx, repo: dict, user: dict) -> dict:
    ws = await _workspace_row(tx, repo["repo_id"], user)
    base = await _commit(tx, repo["repo_id"], ws["base_commit_id"])
    blocks = core.sorted_blocks(ws["blocks"] or [])
    adjustments = core.sorted_adjustments(ws.get("adjustments") or [])
    head = await _branch_head(tx, repo["repo_id"], ws["branch_name"]) if ws["branch_name"] else None
    issues = await _issues(tx, blocks, repo["plan_year"], adjustments)
    dirty = not core.same_blocks(blocks, base["blocks"]) or not core.same_adjustments(adjustments, base["adjustments"])
    return {
        "plan_year": repo["plan_year"],
        "title": repo["title"],
        "branch": ws["branch_name"],
        "detached": ws["branch_name"] is None,
        "base_commit_id": ws["base_commit_id"],
        "base_message": base["message"],
        "head_commit_id": head,
        "behind": head is not None and head != ws["base_commit_id"],
        "blocks": blocks,
        "adjustments": adjustments,
        "dirty": dirty,
        "changes": core.diff_blocks(base["blocks"], blocks),
        "adjust_changes": core.diff_adjustments(base["adjustments"], adjustments),
        "merge_head_id": ws["merge_head_id"],
        "merge_label": ws["merge_label"],
        "conflicts": ws["conflicts"] or [],
        "issues": issues,
        "updated_at": _version(ws),
    }


async def aworkspace(year: int, user: dict) -> dict:
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year)
        return await _state(tx, repo, user)


def _version(ws: dict) -> Optional[str]:
    return ws["updated_at"].isoformat() if ws.get("updated_at") else None


def _check_version(ws: dict, expected: Optional[str]) -> None:
    """同一帳號開兩個視窗時，避免較舊的畫面蓋掉較新的工作區。"""
    if expected is not None and expected != _version(ws):
        raise VcsError("WORKSPACE_STALE")


async def asave_workspace(
    year: int,
    user: dict,
    base_commit_id: str,
    blocks: list[dict],
    expected_version: Optional[str] = None,
    adjustments: Optional[list[dict]] = None,
) -> dict:
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year)
        ws = await _workspace_row(tx, repo["repo_id"], user, lock=True)
        if ws["branch_name"] is None:
            raise VcsError("DETACHED_READONLY")
        if int(ws["base_commit_id"]) != int(base_commit_id):
            raise VcsError("WORKSPACE_STALE")
        _check_version(ws, expected_version)
        ids = [b["block_id"] for b in blocks]
        if len(ids) != len(set(ids)):
            raise VcsError("INVALID_BLOCKS", [{"block_id": "", "code": "DUPLICATE_ID", "message": "方塊代碼重複"}])
        if adjustments is None:
            adjustments = ws.get("adjustments") or []
        adj_ids = [a["adj_id"] for a in adjustments]
        if len(adj_ids) != len(set(adj_ids)):
            raise VcsError("INVALID_BLOCKS", [{"adj_id": "", "code": "DUPLICATE_ID", "message": "調整項代碼重複"}])
        await _store_workspace(
            tx,
            repo["repo_id"],
            user,
            blocks=core.sorted_blocks(blocks),
            adjustments=core.sorted_adjustments(adjustments),
        )
        return await _state(tx, repo, user)


async def adiscard(year: int, user: dict) -> dict:
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year)
        ws = await _workspace_row(tx, repo["repo_id"], user, lock=True)
        base = await _commit(tx, repo["repo_id"], ws["base_commit_id"])
        await _store_workspace(
            tx,
            repo["repo_id"],
            user,
            blocks=base["blocks"],
            adjustments=base["adjustments"],
            merge_head_id=None,
            merge_label=None,
            conflicts=[],
        )
        return await _state(tx, repo, user)


def _busy(ws: dict, base: dict) -> bool:
    return (
        bool(ws["merge_label"])
        or not core.same_blocks(ws["blocks"] or [], base["blocks"])
        or not core.same_adjustments(ws.get("adjustments") or [], base["adjustments"])
    )


async def acheckout(year: int, user: dict, target: str) -> dict:
    """target 可以是分支名稱或 commit id（後者進入唯讀檢視）。"""
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year)
        ws = await _workspace_row(tx, repo["repo_id"], user, lock=True)
        base = await _commit(tx, repo["repo_id"], ws["base_commit_id"])
        if ws["branch_name"] is not None and _busy(ws, base):
            raise VcsError("CHECKOUT_DIRTY")
        head = await _branch_head(tx, repo["repo_id"], target)
        branch: Optional[str] = target
        if head is None:
            head = (await _commit(tx, repo["repo_id"], target))["commit_id"]
            branch = None
        snap = await _commit(tx, repo["repo_id"], head)
        await _store_workspace(
            tx,
            repo["repo_id"],
            user,
            branch_name=branch,
            base_commit_id=head,
            blocks=snap["blocks"],
            adjustments=snap["adjustments"],
            merge_head_id=None,
            merge_label=None,
            conflicts=[],
        )
        return await _state(tx, repo, user)


async def acommit(
    year: int,
    user: dict,
    message: str,
    expected_head: str,
    can_approve: bool,
    expected_version: Optional[str] = None,
) -> dict:
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year, lock=True)
        ws = await _workspace_row(tx, repo["repo_id"], user, lock=True)
        _check_version(ws, expected_version)
        branch = ws["branch_name"]
        if branch is None:
            raise VcsError("DETACHED_READONLY")
        if branch == MAIN and not can_approve:
            raise VcsError("APPROVE_REQUIRED")
        head = await _branch_head(tx, repo["repo_id"], branch)
        if head is None:
            raise VcsError("BRANCH_NOT_FOUND")
        if int(head) != int(expected_head) or int(head) != int(ws["base_commit_id"]):
            raise VcsError("BRANCH_MOVED", {"head_commit_id": head})
        if ws["conflicts"]:
            raise VcsError("CONFLICTS_PENDING")
        blocks = core.sorted_blocks(ws["blocks"] or [])
        adjustments = core.sorted_adjustments(ws.get("adjustments") or [])
        base = await _commit(tx, repo["repo_id"], head)
        if (
            not ws["merge_head_id"]
            and core.same_blocks(blocks, base["blocks"])
            and core.same_adjustments(adjustments, base["adjustments"])
        ):
            raise VcsError("NOTHING_TO_COMMIT")
        issues = await _issues(tx, blocks, repo["plan_year"], adjustments)
        if issues:
            raise VcsError("INVALID_BLOCKS", issues)
        parents = [head] + ([ws["merge_head_id"]] if ws["merge_head_id"] else [])
        cid = await _insert_commit(tx, repo["repo_id"], parents, blocks, message, user["account"], adjustments)
        await _move_branch(tx, repo["repo_id"], branch, head, cid, "merge" if len(parents) > 1 else "commit", user["account"])
        await _store_workspace(
            tx,
            repo["repo_id"],
            user,
            base_commit_id=cid,
            blocks=blocks,
            adjustments=adjustments,
            merge_head_id=None,
            merge_label=None,
            conflicts=[],
        )
        return await _state(tx, repo, user)


async def aupdate(year: int, user: dict) -> dict:
    """把分支最新版本合進自己尚未 commit 的工作區（三方合併）。"""
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year)
        ws = await _workspace_row(tx, repo["repo_id"], user, lock=True)
        if ws["branch_name"] is None:
            raise VcsError("DETACHED_READONLY")
        if ws["merge_label"]:
            raise VcsError("MERGE_IN_PROGRESS")
        head = await _branch_head(tx, repo["repo_id"], ws["branch_name"])
        if head is None:
            raise VcsError("BRANCH_NOT_FOUND")
        if head == ws["base_commit_id"]:
            return await _state(tx, repo, user)
        base = await _commit(tx, repo["repo_id"], ws["base_commit_id"])
        theirs = await _commit(tx, repo["repo_id"], head)
        merged, conflicts = core.three_way(base["blocks"], ws["blocks"] or [], theirs["blocks"])
        merged_adj, adj_conflicts = core.three_way_adjustments(
            base["adjustments"], ws.get("adjustments") or [], theirs["adjustments"]
        )
        conflicts = conflicts + adj_conflicts
        await _store_workspace(
            tx,
            repo["repo_id"],
            user,
            base_commit_id=head,
            blocks=merged,
            adjustments=merged_adj,
            conflicts=conflicts,
            merge_label="更新" if conflicts else None,
        )
        return await _state(tx, repo, user)


async def amerge(year: int, user: dict, source: str, can_approve: bool) -> dict:
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year, lock=True)
        ws = await _workspace_row(tx, repo["repo_id"], user, lock=True)
        branch = ws["branch_name"]
        if branch is None:
            raise VcsError("DETACHED_READONLY")
        if branch == source:
            raise VcsError("MERGE_SELF")
        if branch == MAIN and not can_approve:
            raise VcsError("APPROVE_REQUIRED")
        base_commit = await _commit(tx, repo["repo_id"], ws["base_commit_id"])
        if _busy(ws, base_commit):
            raise VcsError("CHECKOUT_DIRTY")
        head = await _branch_head(tx, repo["repo_id"], branch)
        if head != ws["base_commit_id"]:
            raise VcsError("BRANCH_MOVED", {"head_commit_id": head})
        src = await _branch_head(tx, repo["repo_id"], source)
        if src is None:
            raise VcsError("BRANCH_NOT_FOUND")
        graph, created = await _graph(tx, repo["repo_id"])
        if core.is_ancestor(graph, src, head):
            raise VcsError("ALREADY_UP_TO_DATE")
        theirs = await _commit(tx, repo["repo_id"], src)
        if core.is_ancestor(graph, head, src):
            issues = await _issues(tx, theirs["blocks"], repo["plan_year"], theirs["adjustments"])
            if issues:
                raise VcsError("INVALID_BLOCKS", issues)
            await _move_branch(tx, repo["repo_id"], branch, head, src, "merge-ff", user["account"])
            await _store_workspace(
                tx,
                repo["repo_id"],
                user,
                base_commit_id=src,
                blocks=theirs["blocks"],
                adjustments=theirs["adjustments"],
            )
            state = await _state(tx, repo, user)
            state["fast_forward"] = True
            return state
        lca = core.merge_base(graph, created, head, src)
        lca_commit = await _commit(tx, repo["repo_id"], lca) if lca else {"blocks": [], "adjustments": []}
        merged, conflicts = core.three_way(lca_commit["blocks"], base_commit["blocks"], theirs["blocks"])
        merged_adj, adj_conflicts = core.three_way_adjustments(
            lca_commit["adjustments"], base_commit["adjustments"], theirs["adjustments"]
        )
        conflicts = conflicts + adj_conflicts
        await _store_workspace(
            tx,
            repo["repo_id"],
            user,
            blocks=merged,
            adjustments=merged_adj,
            merge_head_id=src,
            merge_label=source,
            conflicts=conflicts,
        )
        state = await _state(tx, repo, user)
        state["fast_forward"] = False
        return state


async def aresolve(year: int, user: dict, choices: dict[str, str]) -> dict:
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year)
        ws = await _workspace_row(tx, repo["repo_id"], user, lock=True)
        conflicts = ws["conflicts"] or []
        if not conflicts:
            raise VcsError("NO_CONFLICTS")
        blocks = core.apply_choices(ws["blocks"] or [], conflicts, choices)
        adjustments = core.apply_adjust_choices(ws.get("adjustments") or [], conflicts, choices)
        label = ws["merge_label"]
        fields: dict[str, Any] = {"blocks": blocks, "adjustments": adjustments, "conflicts": []}
        if label == "更新":
            fields["merge_label"] = None
        await _store_workspace(tx, repo["repo_id"], user, **fields)
        return await _state(tx, repo, user)


async def arevert(year: int, user: dict, commit_id: str) -> dict:
    """在工作區套用反向變更，使用者確認後再 commit。"""
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year)
        ws = await _workspace_row(tx, repo["repo_id"], user, lock=True)
        if ws["branch_name"] is None:
            raise VcsError("DETACHED_READONLY")
        base = await _commit(tx, repo["repo_id"], ws["base_commit_id"])
        if _busy(ws, base):
            raise VcsError("CHECKOUT_DIRTY")
        target = await _commit(tx, repo["repo_id"], commit_id)
        if not target["parents"]:
            raise VcsError("REVERT_ROOT")
        parent = await _commit(tx, repo["repo_id"], target["parents"][0])
        merged, conflicts = core.three_way(target["blocks"], base["blocks"], parent["blocks"])
        merged_adj, adj_conflicts = core.three_way_adjustments(
            target["adjustments"], base["adjustments"], parent["adjustments"]
        )
        conflicts = conflicts + adj_conflicts
        await _store_workspace(
            tx,
            repo["repo_id"],
            user,
            blocks=merged,
            adjustments=merged_adj,
            conflicts=conflicts,
            merge_label=f"revert:{int(commit_id)}",
        )
        return await _state(tx, repo, user)


# ---------- 分支、標籤、reset ----------


async def alist_refs(year: int) -> dict:
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year)
        rows = await tx.query(
            """
            SELECT ref_type, name, commit_id, updated_by, updated_at
            FROM outage_ref WHERE repo_id = :r ORDER BY ref_type, (name = 'main') DESC, name
            """,
            {"r": repo["repo_id"]},
        )
        return {
            "branches": [r for r in rows if r["ref_type"] == "branch"],
            "tags": [r for r in rows if r["ref_type"] == "tag"],
        }


async def _create_ref(year: int, ref_type: str, name: str, commit_id: str, actor: str) -> dict:
    name = _check_ref_name(name)
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year, lock=True)
        await _commit(tx, repo["repo_id"], commit_id)
        exists = await tx.query(
            "SELECT 1 FROM outage_ref WHERE repo_id = :r AND ref_type = :t AND name = :n",
            {"r": repo["repo_id"], "t": ref_type, "n": name},
        )
        if exists:
            raise VcsError("REF_EXISTS")
        await tx.execute(
            """
            INSERT INTO outage_ref (repo_id, ref_type, name, commit_id, updated_by)
            VALUES (:r, :t, :n, :c, :u)
            """,
            {"r": repo["repo_id"], "t": ref_type, "n": name, "c": commit_id, "u": actor},
        )
        if ref_type == "branch":
            await _reflog(tx, repo["repo_id"], name, None, commit_id, "branch", actor)
        return {"name": name, "commit_id": commit_id}


async def acreate_branch(year: int, name: str, commit_id: str, actor: str) -> dict:
    return await _create_ref(year, "branch", name, commit_id, actor)


async def acreate_tag(year: int, name: str, commit_id: str, actor: str) -> dict:
    return await _create_ref(year, "tag", name, commit_id, actor)


async def adelete_branch(year: int, name: str, actor: str) -> None:
    if name == MAIN:
        raise VcsError("MAIN_PROTECTED")
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year, lock=True)
        head = await _branch_head(tx, repo["repo_id"], name)
        if head is None:
            raise VcsError("BRANCH_NOT_FOUND")
        busy = await tx.query(
            "SELECT 1 FROM outage_workspace WHERE repo_id = :r AND branch_name = :n LIMIT 1",
            {"r": repo["repo_id"], "n": name},
        )
        if busy:
            raise VcsError("BRANCH_IN_USE")
        await tx.execute(
            "DELETE FROM outage_ref WHERE repo_id = :r AND ref_type = 'branch' AND name = :n",
            {"r": repo["repo_id"], "n": name},
        )
        await _reflog(tx, repo["repo_id"], name, head, None, "delete", actor)


async def adelete_tag(year: int, name: str) -> None:
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year, lock=True)
        n = await tx.execute(
            "DELETE FROM outage_ref WHERE repo_id = :r AND ref_type = 'tag' AND name = :n",
            {"r": repo["repo_id"], "n": name},
        )
        if not n:
            raise VcsError("TAG_NOT_FOUND")


async def areset(year: int, branch: str, commit_id: str, actor: str) -> dict:
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year, lock=True)
        head = await _branch_head(tx, repo["repo_id"], branch)
        if head is None:
            raise VcsError("BRANCH_NOT_FOUND")
        await _commit(tx, repo["repo_id"], commit_id)
        if head == commit_id:
            raise VcsError("ALREADY_AT_COMMIT")
        await _move_branch(tx, repo["repo_id"], branch, head, commit_id, "reset", actor)
        return {"branch": branch, "old_commit": head, "new_commit": commit_id}


# ---------- 歷史與差異 ----------


async def alog(year: int, page: int = 1, page_size: int = 50) -> dict:
    page = max(int(page), 1)
    page_size = min(max(int(page_size), 1), 100)
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year)
        total_rows = await tx.query(
            "SELECT count(*) AS n FROM outage_commit WHERE repo_id = :r",
            {"r": repo["repo_id"]},
        )
        total = int(total_rows[0]["n"])
        graph_rows = await tx.query(
            "SELECT commit_id, parents::text[] AS parents FROM outage_commit WHERE repo_id = :r",
            {"r": repo["repo_id"]},
        )
        rows = await tx.query(
            """
            SELECT commit_id, parents::text[] AS parents, message, author, created_at,
                   jsonb_array_length(snapshot->'blocks') AS block_count
            FROM outage_commit WHERE repo_id = :r ORDER BY created_at DESC
            LIMIT :limit OFFSET :offset
            """,
            {"r": repo["repo_id"], "limit": page_size, "offset": (page - 1) * page_size},
        )
        refs = await tx.query(
            "SELECT ref_type, name, commit_id FROM outage_ref WHERE repo_id = :r",
            {"r": repo["repo_id"]},
        )
        reflog = await tx.query(
            """
            SELECT reflog_id, ref_name, old_commit, new_commit, action, actor, created_at
            FROM outage_reflog WHERE repo_id = :r ORDER BY reflog_id DESC LIMIT 200
            """,
            {"r": repo["repo_id"]},
        )
    graph = {r["commit_id"]: [int(x) for x in (r["parents"] or [])] for r in graph_rows}
    reachable: set[int] = set()
    for ref in refs:
        reachable |= core.ancestors(graph, ref["commit_id"])
    commits = [
        {
            "commit_id": r["commit_id"],
            "parents": [int(x) for x in (r["parents"] or [])],
            "message": r["message"],
            "author": r["author"],
            "created_at": r["created_at"].isoformat(),
            "block_count": r["block_count"],
            "dangling": r["commit_id"] not in reachable,
        }
        for r in rows
    ]
    return {
        "plan_year": repo["plan_year"],
        "commits": commits,
        "branches": [{"name": r["name"], "commit_id": r["commit_id"]} for r in refs if r["ref_type"] == "branch"],
        "tags": [{"name": r["name"], "commit_id": r["commit_id"]} for r in refs if r["ref_type"] == "tag"],
        "reflog": [{**r, "created_at": r["created_at"].isoformat()} for r in reflog],
        "page": page,
        "page_size": page_size,
        "total": total,
    }


async def acommit_detail(year: int, commit_id: str) -> dict:
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year)
        c = await _commit(tx, repo["repo_id"], commit_id)
        parent_blocks: list[dict] = []
        parent_adjustments: list[dict] = []
        if c["parents"]:
            parent = await _commit(tx, repo["repo_id"], c["parents"][0])
            parent_blocks = parent["blocks"]
            parent_adjustments = parent["adjustments"]
        c["issues"] = await _issues(tx, c["blocks"], repo["plan_year"], c["adjustments"])
    c["changes"] = core.diff_blocks(parent_blocks, c["blocks"])
    c["adjust_changes"] = core.diff_adjustments(parent_adjustments, c["adjustments"])
    return c


async def adiff(year: int, a: str, b: str) -> dict:
    async with db_manager.atransaction() as tx:
        repo = await _repo(tx, year)
        ca = await _commit(tx, repo["repo_id"], a)
        cb = await _commit(tx, repo["repo_id"], b)
        context = await _validation_context(tx, ca["blocks"], cb["blocks"])
        for c in (ca, cb):
            c["issues"] = await _issues(tx, c["blocks"], repo["plan_year"], c["adjustments"], context)
    return {
        "a": ca,
        "b": cb,
        "changes": core.diff_blocks(ca["blocks"], cb["blocks"]),
        "adjust_changes": core.diff_adjustments(ca["adjustments"], cb["adjustments"]),
    }
