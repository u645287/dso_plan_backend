"""首頁助理專用的唯讀查詢。這裡的函式一律只 SELECT，不得建立或修改任何資料。"""
from __future__ import annotations

import time
from datetime import date, datetime
from typing import Optional

from database.manager import db_manager
from repository import outage_core as core
from repository.periods import as_date, derive_status, resolve_physical_periods

_CATALOG_TTL = 30.0
_catalog_cache: tuple[float, dict[str, dict]] | None = None


def _iso(value) -> Optional[str]:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


async def _repo_id(year: int) -> Optional[str]:
    rows = await db_manager.aquery("SELECT repo_id FROM outage_repo WHERE plan_year = :y", {"y": year})
    return rows[0]["repo_id"] if rows else None


async def aresolve_ref(year: int, ref: str) -> Optional[dict]:
    """分支名、標籤名或 commit 流水號 → commit（含方塊快照）。找不到回 None。"""
    repo_id = await _repo_id(year)
    if repo_id is None:
        raise ValueError("REPO_NOT_FOUND")
    ref = (ref or "main").strip()
    rows = await db_manager.aquery(
        """
        SELECT c.commit_id, c.snapshot, c.message, c.author, c.created_at, f.ref_type, f.name AS ref_name
        FROM outage_ref f JOIN outage_commit c ON c.commit_id = f.commit_id
        WHERE f.repo_id = :r AND f.name = :n
        ORDER BY (f.ref_type = 'branch') DESC
        LIMIT 1
        """,
        {"r": repo_id, "n": ref},
    )
    if not rows:
        if not ref.isdigit() or int(ref) < 1:
            return None
        rows = await db_manager.aquery(
            """
            SELECT commit_id, snapshot, message, author, created_at, NULL AS ref_type, NULL AS ref_name
            FROM outage_commit
            WHERE repo_id = :r AND commit_id = :c
            """,
            {"r": repo_id, "c": int(ref)},
        )
        if not rows:
            return None
    row = rows[0]
    return {
        "commit_id": row["commit_id"],
        "ref_type": row["ref_type"],
        "ref_name": row["ref_name"],
        "message": row["message"],
        "author": row["author"],
        "created_at": _iso(row["created_at"]),
        "blocks": core.sorted_blocks((row["snapshot"] or {}).get("blocks") or []),
        "adjustments": core.sorted_adjustments((row["snapshot"] or {}).get("adjustments") or []),
    }


def invalidate_unit_catalog() -> None:
    global _catalog_cache
    _catalog_cache = None


async def aunit_catalog() -> dict[str, dict]:
    """unit_id → 機組、電廠、燃料名稱與生效期間（供方塊與差異換成可讀名稱）。"""
    global _catalog_cache
    now = time.monotonic()
    if _catalog_cache and now - _catalog_cache[0] < _CATALOG_TTL:
        return _catalog_cache[1]
    units = await db_manager.aquery(
        """
        SELECT pu.physical_unit_id AS unit_id, pu.physical_code AS unit_code, pu.physical_name AS unit_name,
               u.unit_id AS virtual_unit_id, u.unit_code AS virtual_unit_code, u.unit_name AS virtual_unit_name,
               p.management_name, u.management_id,
               (
                   SELECT f.fuel_name
                   FROM fuel f
                   WHERE f.fuel_id = u.primary_fuel_id
               ) AS fuel_name
        FROM physical_unit pu
        JOIN unit u ON u.unit_id = pu.unit_id
        JOIN management p ON p.management_id = u.management_id
        """
    )
    periods = await db_manager.aquery(
        """
        SELECT pup.physical_unit_id AS unit_id, pup.effective_from, pup.effective_to, pup.status, pup.capacity_mw,
               u.primary_fuel_id, u.secondary_fuel_id, f.fuel_name AS primary_fuel_name
        FROM physical_unit_period pup
        JOIN physical_unit pu ON pu.physical_unit_id = pup.physical_unit_id
        JOIN unit u ON u.unit_id = pu.unit_id
        LEFT JOIN fuel f ON f.fuel_id = u.primary_fuel_id
        ORDER BY pup.effective_from
        """
    )
    out = {u["unit_id"]: {**u, "periods": []} for u in units}
    for p in periods:
        if p["unit_id"] in out:
            out[p["unit_id"]]["periods"].append({**p, "capacity_mw": float(p["capacity_mw"])})
    for item in out.values():
        item["periods"] = resolve_physical_periods(item["periods"])
    _catalog_cache = (now, out)
    return out


def capacity_on(periods: list[dict], day: date) -> Optional[float]:
    for p in periods:
        end = as_date(p.get("effective_to"))
        start = as_date(p.get("effective_from"))
        if (start is None or start <= day) and (end is None or day < end):
            return float(p["capacity_mw"])
    return None


def unit_status_on(periods: list[dict], day: date) -> str:
    return derive_status(periods, day)


async def aaccount_names() -> dict[str, str]:
    rows = await db_manager.aquery('SELECT account, user_name FROM "user"')
    return {r["account"]: r["user_name"] for r in rows}


async def acommit_list(year: int, limit: int) -> list[dict]:
    repo_id = await _repo_id(year)
    if repo_id is None:
        raise ValueError("REPO_NOT_FOUND")
    rows = await db_manager.aquery(
        """
        SELECT c.commit_id, c.message, c.author, u.user_name AS author_name, c.created_at,
               jsonb_array_length(COALESCE(c.snapshot -> 'blocks', '[]'::jsonb)) AS block_count,
               COALESCE(array_agg(f.name ORDER BY f.name) FILTER (WHERE f.name IS NOT NULL), '{}') AS refs
        FROM outage_commit c
        LEFT JOIN "user" u ON u.account = c.author
        LEFT JOIN outage_ref f ON f.repo_id = c.repo_id AND f.commit_id = c.commit_id
        WHERE c.repo_id = :r
        GROUP BY c.commit_id, u.user_name
        ORDER BY c.created_at DESC
        LIMIT :n
        """,
        {"r": repo_id, "n": limit},
    )
    return [
        {
            "commit_id": r["commit_id"],
            "short_id": str(r["commit_id"]),
            "message": r["message"],
            "author": r["author_name"] or r["author"],
            "created_at": _iso(r["created_at"]),
            "block_count": int(r["block_count"] or 0),
            "refs": list(r["refs"] or []),
        }
        for r in rows
    ]


async def amy_workspace(year: int, user_id: str) -> Optional[dict]:
    """讀取本人工作區；沒有就回 None（不會像排程頁那樣自動建立）。"""
    repo_id = await _repo_id(year)
    if repo_id is None:
        raise ValueError("REPO_NOT_FOUND")
    rows = await db_manager.aquery(
        """
        SELECT w.branch_name, w.base_commit_id, w.blocks, w.adjustments, w.merge_head_id, w.conflicts, w.updated_at,
               c.snapshot AS base_snapshot, c.message AS base_message,
               (SELECT commit_id FROM outage_ref f
                 WHERE f.repo_id = w.repo_id AND f.ref_type = 'branch' AND f.name = w.branch_name) AS head_commit_id
        FROM outage_workspace w
        JOIN outage_commit c ON c.commit_id = w.base_commit_id
        WHERE w.repo_id = :r AND w.user_id = :u
        """,
        {"r": repo_id, "u": user_id},
    )
    if not rows:
        return None
    w = rows[0]
    base_blocks = (w["base_snapshot"] or {}).get("blocks") or []
    base_adjustments = (w["base_snapshot"] or {}).get("adjustments") or []
    blocks = w["blocks"] or []
    adjustments = w.get("adjustments") or []
    return {
        "branch": w["branch_name"],
        "detached": w["branch_name"] is None,
        "base_message": w["base_message"],
        "block_count": len(blocks),
        "adjust_count": len(adjustments),
        "changes": core.diff_blocks(base_blocks, blocks) + core.diff_adjustments(base_adjustments, adjustments),
        "behind": w["head_commit_id"] is not None and w["head_commit_id"] != w["base_commit_id"],
        "merging": w["merge_head_id"] is not None,
        "conflict_count": len(w["conflicts"] or []),
        "updated_at": _iso(w["updated_at"]),
    }


async def aworkspace_draft(year: int, user_id: str) -> dict:
    """給變更預覽用的工作區原始內容；還沒開過工作區就以 main 最新版為準（不建立工作區）。"""
    repo_id = await _repo_id(year)
    if repo_id is None:
        raise ValueError("REPO_NOT_FOUND")
    rows = await db_manager.aquery(
        """
        SELECT branch_name, base_commit_id, blocks, adjustments, merge_head_id, conflicts, updated_at
        FROM outage_workspace
        WHERE repo_id = :r AND user_id = :u
        """,
        {"r": repo_id, "u": user_id},
    )
    if rows:
        w = rows[0]
        return {
            "opened": True,
            "branch": w["branch_name"],
            "base_commit_id": w["base_commit_id"],
            "blocks": core.sorted_blocks(w["blocks"] or []),
            "adjustments": core.sorted_adjustments(w.get("adjustments") or []),
            "merging": w["merge_head_id"] is not None,
            "conflict_count": len(w["conflicts"] or []),
            "version": _iso(w["updated_at"]),
        }
    head = await db_manager.aquery(
        """
        SELECT c.commit_id, c.snapshot
        FROM outage_ref f JOIN outage_commit c ON c.commit_id = f.commit_id
        WHERE f.repo_id = :r AND f.ref_type = 'branch' AND f.name = 'main'
        """,
        {"r": repo_id},
    )
    snap = head[0] if head else {"commit_id": None, "snapshot": {}}
    return {
        "opened": False,
        "branch": "main",
        "base_commit_id": snap["commit_id"],
        "blocks": core.sorted_blocks((snap["snapshot"] or {}).get("blocks") or []),
        "adjustments": core.sorted_adjustments((snap["snapshot"] or {}).get("adjustments") or []),
        "merging": False,
        "conflict_count": 0,
        "version": None,
    }


async def arole_permissions(role_code: str) -> Optional[dict]:
    rows = await db_manager.aquery(
        """
        SELECT r.role_code, r.role_name,
               COALESCE(array_agg(p.permission_name ORDER BY p.permission_name)
                        FILTER (WHERE p.permission_name IS NOT NULL), '{}') AS permissions,
               COALESCE(array_agg(p.display_name ORDER BY p.permission_name)
                        FILTER (WHERE p.permission_name IS NOT NULL), '{}') AS display_names
        FROM role r
        LEFT JOIN role_permission rp ON rp.role_id = r.role_id
        LEFT JOIN permission p ON p.permission_id = rp.permission_id
        WHERE r.role_code = :c OR r.role_name = :c
        GROUP BY r.role_id
        """,
        {"c": role_code},
    )
    return rows[0] if rows else None


async def aaudit_search(
    since: datetime,
    until: datetime,
    action: Optional[str],
    actor: Optional[str],
    limit: int,
) -> tuple[list[dict], int, dict[str, int]]:
    params = {"since": since, "until": until, "action": action, "actor": actor, "n": limit}
    where = """
        created_at >= :since AND created_at < :until
        AND (CAST(:action AS text) IS NULL OR action = :action)
        AND (CAST(:actor AS text) IS NULL OR actor = :actor)
    """
    rows = await db_manager.aquery(
        f"""
        SELECT created_at, actor, action, target, ip
        FROM audit_logs WHERE {where}
        ORDER BY created_at DESC
        LIMIT :n
        """,
        params,
    )
    actors = await db_manager.aquery(
        f"SELECT actor, count(*) AS n FROM audit_logs WHERE {where} GROUP BY actor ORDER BY n DESC LIMIT 20",
        params,
    )
    total = await db_manager.aquery(f"SELECT count(*) AS n FROM audit_logs WHERE {where}", params)
    rows = [{**r, "created_at": _iso(r["created_at"])} for r in rows]
    return rows, int(total[0]["n"]), {a["actor"]: int(a["n"]) for a in actors}
