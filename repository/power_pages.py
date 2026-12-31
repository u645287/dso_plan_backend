"""管理單位與機組清單的伺服器端篩選與分頁。"""
from __future__ import annotations

import asyncio
from datetime import date
from typing import Optional

from database.manager import db_manager
from repository import power_units as repo

_UNIT_STATUS_CTE = """
physical_status AS (
    SELECT pup.physical_unit_id,
        CASE
            WHEN bool_or(
                (pup.effective_from IS NULL OR pup.effective_from <= :day)
                AND (pup.effective_to IS NULL OR :day < pup.effective_to)
            )
                THEN (array_agg(pup.status ORDER BY COALESCE(pup.effective_from, DATE '0001-01-01'))
                      FILTER (WHERE (pup.effective_from IS NULL OR pup.effective_from <= :day)
                              AND (pup.effective_to IS NULL OR :day < pup.effective_to)))[1]
            WHEN bool_or(pup.effective_from IS NOT NULL AND pup.effective_from > :day) THEN 'not_online'
            ELSE 'retired'
        END AS status
    FROM physical_unit_period pup
    JOIN physical_unit pu ON pu.physical_unit_id = pup.physical_unit_id
    JOIN unit u ON u.unit_id = pu.unit_id
    GROUP BY pup.physical_unit_id
),
unit_status AS (
    SELECT pu.unit_id,
        CASE
            WHEN bool_or(COALESCE(ps.status, 'not_online') = 'commercial') THEN 'commercial'
            WHEN bool_or(COALESCE(ps.status, 'not_online') = 'test') THEN 'test'
            WHEN bool_or(COALESCE(ps.status, 'not_online') = 'not_online') THEN 'not_online'
            WHEN bool_or(COALESCE(ps.status, 'not_online') = 'retired') THEN 'retired'
            ELSE 'not_online'
        END AS status
    FROM physical_unit pu
    LEFT JOIN physical_status ps ON ps.physical_unit_id = pu.physical_unit_id
    GROUP BY pu.unit_id
)
"""


def _like(value: str) -> str:
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _contains(*fields: str) -> str:
    parts = []
    for field in fields:
        expr = f"CAST({field} AS text)" if field.endswith("unit_id") or field.endswith("gdis_unit_id") else field
        parts.append(f"lower({expr}) LIKE :like ESCAPE '\\'")
    return "(" + " OR ".join(parts) + ")"


def page_bounds(total: int, page: int, page_size: int) -> tuple[int, int]:
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(max(1, page), pages)
    return page, (page - 1) * page_size


async def _page(
    *,
    ctes: str,
    source: str,
    key: str,
    order: str,
    table: str,
    conditions: list[str],
    params: dict,
    page: int,
    page_size: int,
) -> tuple[list[int], dict]:
    where = " AND ".join(conditions) if conditions else "TRUE"
    prefix = f"WITH {ctes}" if ctes else ""
    overall_task = db_manager.aquery(f"SELECT count(*) AS n FROM {table}")
    if not conditions:
        overall = int((await overall_task)[0]["n"])
        total = overall
        page, offset = page_bounds(total, page, page_size)
        ids: list[int] = []
        if total:
            rows = await db_manager.aquery(
                f"""
                SELECT {key} AS id FROM {source}
                WHERE {where}
                ORDER BY {order}
                LIMIT :limit OFFSET :offset
                """,
                {**params, "limit": page_size, "offset": offset},
            )
            ids = [int(r["id"]) for r in rows]
        return ids, {"page": page, "page_size": page_size, "total": total, "overall": overall}

    offset_guess = (max(1, page) - 1) * page_size
    overall_rows, page_rows = await asyncio.gather(
        overall_task,
        db_manager.aquery(
            f"""{prefix}
            SELECT {key} AS id, count(*) OVER() AS total FROM {source}
            WHERE {where}
            ORDER BY {order}
            LIMIT :limit OFFSET :offset
            """,
            {**params, "limit": page_size, "offset": offset_guess},
        ),
    )
    overall = int(overall_rows[0]["n"])
    if page_rows:
        total = int(page_rows[0]["total"])
        page, offset = page_bounds(total, page, page_size)
        if offset != offset_guess:
            page_rows = await db_manager.aquery(
                f"""{prefix}
                SELECT {key} AS id FROM {source}
                WHERE {where}
                ORDER BY {order}
                LIMIT :limit OFFSET :offset
                """,
                {**params, "limit": page_size, "offset": offset},
            )
        ids = [int(r["id"]) for r in page_rows]
    else:
        counts = (
            await db_manager.aquery(
                f"""{prefix}
                SELECT count(*) AS total FROM {source}
                WHERE {where}
                """,
                params,
            )
        )[0]
        total = int(counts["total"])
        page, offset = page_bounds(total, page, page_size)
        ids = []
        if total:
            rows = await db_manager.aquery(
                f"""{prefix}
                SELECT {key} AS id FROM {source}
                WHERE {where}
                ORDER BY {order}
                LIMIT :limit OFFSET :offset
                """,
                {**params, "limit": page_size, "offset": offset},
            )
            ids = [int(r["id"]) for r in rows]
    return ids, {
        "page": page,
        "page_size": page_size,
        "total": total,
        "overall": overall,
    }


async def alist_management_page(
    *,
    page: int = 1,
    page_size: int = 20,
    q: str = "",
    status: Optional[str] = None,
    grid_connection: Optional[str] = None,
    day: Optional[date] = None,
    ownership: Optional[str] = None,
    management_kind: Optional[str] = None,
    county: Optional[str] = None,
) -> dict:
    params: dict = {}
    conditions: list[str] = []
    ctes = ""
    source = "management p"
    if management_kind:
        conditions.append("p.management_kind = :management_kind")
        params["management_kind"] = management_kind
    if ownership:
        conditions.append("p.ownership = :ownership")
        params["ownership"] = ownership
    if county:
        conditions.append("replace(p.county, '臺', '台') = replace(:county, '臺', '台')")
        params["county"] = county
    if grid_connection:
        conditions.append("COALESCE(p.grid_connection, 'main') = :grid_connection")
        params["grid_connection"] = grid_connection
    q = q.strip().lower()
    if q:
        params["like"] = _like(q)
        params["q"] = q
        conditions.append(
            _contains(
                "p.management_code",
                "p.management_name",
                """CASE
                    WHEN p.management_kind = 'purchase' THEN '購電整合'
                    WHEN p.management_kind = 'office' THEN '總管理處'
                    WHEN p.management_kind = 'plant' THEN '電廠'
                    ELSE ''
                END""",
                """CASE
                    WHEN p.ownership = 'own' THEN '國營自有'
                    WHEN p.ownership = 'ipp' THEN '民營IPP'
                    ELSE ''
                END""",
                "p.county",
                "replace(p.county, '臺', '台')",
                "p.grid_county",
                "replace(p.grid_county, '臺', '台')",
            )
        )
    ids, meta = await _page(
        ctes=ctes,
        source=source,
        key="p.management_id",
        order="p.sort_order, p.management_code, p.management_id",
        table="management",
        conditions=conditions,
        params=params,
        page=page,
        page_size=page_size,
    )
    return {"items": await repo.alist_management(management_ids=ids), **meta}


def _unit_search_sql() -> str:
    return f"""(
                {_contains(
                    "p.management_name",
                    "u.unit_code",
                    "u.unit_name",
                    "u.unit_id",
                    "u.review_note",
                    "tt.type_name",
                    "CASE u.wind_site WHEN 'onshore' THEN '陸域' WHEN 'offshore' THEN '離岸' END",
                )}
                OR u.unit_id IN (
                    SELECT m.unit_id FROM unit_meter m WHERE {_contains("m.elec_id")}
                )
                OR u.unit_id IN (
                    SELECT g.unit_id FROM gdis_unit_link g
                    WHERE g.unit_id IS NOT NULL
                      AND {_contains("g.gdis_unit_id", "g.gdis_unit_number", "g.gdis_unit_name")}
                )
                OR u.unit_id IN (
                    SELECT pu.unit_id
                    FROM physical_unit pu
                    LEFT JOIN unit_tech_type pt ON pt.tech_type_id = pu.tech_type_id
                    WHERE {_contains("pu.physical_code", "pu.physical_name", "pt.type_name")}
                )
                OR u.primary_fuel_id IN (SELECT f.fuel_id FROM fuel f WHERE {_contains("f.fuel_name")})
                OR u.secondary_fuel_id IN (SELECT f.fuel_id FROM fuel f WHERE {_contains("f.fuel_name")})
            )"""


async def alist_units_page(
    *,
    page: int = 1,
    page_size: int = 20,
    q: str = "",
    status: Optional[str] = None,
    grid_connection: Optional[str] = None,
    management_id: Optional[int] = None,
    pending_only: bool = False,
    day: Optional[date] = None,
    management_kind: Optional[str] = None,
    ownership: Optional[str] = None,
    tech_type_id: Optional[int] = None,
    primary_fuel_id: Optional[int] = None,
    county: Optional[str] = None,
    wind_site: Optional[str] = None,
) -> dict:
    params: dict = {}
    conditions: list[str] = []
    ctes = ""
    source = "unit u JOIN management p ON p.management_id = u.management_id"
    if management_id is not None:
        conditions.append("u.management_id = :management_id")
        params["management_id"] = management_id
    if management_kind:
        conditions.append("p.management_kind = :management_kind")
        params["management_kind"] = management_kind
    if ownership:
        conditions.append("p.ownership = :ownership")
        params["ownership"] = ownership
    if tech_type_id is not None:
        conditions.append("u.tech_type_id = :tech_type_id")
        params["tech_type_id"] = tech_type_id
    if primary_fuel_id is not None:
        conditions.append("u.primary_fuel_id = :primary_fuel_id")
        params["primary_fuel_id"] = primary_fuel_id
    if county:
        conditions.append("replace(u.county, '臺', '台') = replace(:county, '臺', '台')")
        params["county"] = county
    if wind_site:
        conditions.append("u.wind_site = :wind_site")
        params["wind_site"] = wind_site
    if pending_only:
        conditions.append("u.review_pending = TRUE")
    if grid_connection:
        conditions.append("COALESCE(u.grid_connection, 'main') = :grid_connection")
        params["grid_connection"] = grid_connection
    q = q.strip().lower()
    if q:
        params["like"] = _like(q)
        params["q"] = q
        source += " LEFT JOIN unit_tech_type tt ON tt.tech_type_id = u.tech_type_id"
        conditions.append(_unit_search_sql())
    if status:
        params.update(day=day or date.today(), status=status)
        if conditions:
            ctes = (
                "candidate_units AS (SELECT u.unit_id FROM "
                + source
                + " WHERE "
                + " AND ".join(conditions)
                + "), "
                + _UNIT_STATUS_CTE.replace(
                    "JOIN unit u ON u.unit_id = pu.unit_id",
                    "JOIN unit u ON u.unit_id = pu.unit_id AND u.unit_id IN (SELECT unit_id FROM candidate_units)",
                )
            )
            source = "unit u JOIN management p ON p.management_id = u.management_id LEFT JOIN unit_status us ON us.unit_id = u.unit_id"
            conditions = ["u.unit_id IN (SELECT unit_id FROM candidate_units)", "COALESCE(us.status, 'not_online') = :status"]
        else:
            ctes = _UNIT_STATUS_CTE
            source += " LEFT JOIN unit_status us ON us.unit_id = u.unit_id"
            conditions.append("COALESCE(us.status, 'not_online') = :status")
    ids, meta = await _page(
        ctes=ctes,
        source=source,
        key="u.unit_id",
        order="p.sort_order, p.management_code, u.sort_order, u.unit_code, u.unit_id",
        table="unit",
        conditions=conditions,
        params=params,
        page=page,
        page_size=page_size,
    )
    return {"items": await repo.alist_units(unit_ids=ids), **meta}


async def alist_unit_options(q: str = "", limit: int = 20, unit_id: Optional[int] = None) -> list[dict]:
    limit = min(max(int(limit), 1), 50)
    params: dict = {"limit": limit}
    where = []
    needle = (q or "").strip().lower()
    if needle:
        params["like"] = _like(needle)
        where.append(
            "("
            "lower(u.unit_code) LIKE :like ESCAPE '\\' OR "
            "lower(u.unit_name) LIKE :like ESCAPE '\\' OR "
            "lower(p.management_name) LIKE :like ESCAPE '\\' OR "
            "lower(p.management_code) LIKE :like ESCAPE '\\'"
            ")"
        )
    if unit_id is not None:
        params["unit_id"] = int(unit_id)
        where.append("u.unit_id = :unit_id" if not needle else "(u.unit_id = :unit_id OR (" + where.pop() + "))")
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    rows = await db_manager.aquery(
        f"""
        SELECT u.unit_id, u.unit_code, u.unit_name, p.management_name
        FROM unit u
        JOIN management p ON p.management_id = u.management_id
        {clause}
        ORDER BY CASE WHEN :unit_id_ord = u.unit_id THEN 0 ELSE 1 END,
                 p.sort_order, p.management_code, u.sort_order, u.unit_code
        LIMIT :limit
        """,
        {**params, "unit_id_ord": int(unit_id) if unit_id is not None else -1},
    )
    return rows


async def amatch_unit_ids(
    *,
    plant: str = "",
    unit: str = "",
    fuel: str = "",
    status: Optional[str] = None,
    day: Optional[date] = None,
) -> list[int]:
    params: dict = {}
    conditions: list[str] = []
    ctes = ""
    source = "unit u JOIN management p ON p.management_id = u.management_id"
    plant_q = (plant or "").strip().lower()
    unit_q = (unit or "").strip().lower()
    fuel_q = (fuel or "").strip().lower()
    if plant_q:
        params["plant_like"] = _like(plant_q)
        conditions.append(
            "(lower(p.management_name) LIKE :plant_like ESCAPE '\\' OR lower(p.management_code) LIKE :plant_like ESCAPE '\\')"
        )
    if unit_q:
        params["unit_like"] = _like(unit_q)
        conditions.append(
            "(lower(u.unit_name) LIKE :unit_like ESCAPE '\\' OR lower(u.unit_code) LIKE :unit_like ESCAPE '\\')"
        )
    if fuel_q:
        params["fuel_like"] = _like(fuel_q)
        conditions.append(
            """
            u.unit_id IN (
                SELECT ux.unit_id
                FROM unit ux
                JOIN fuel f ON f.fuel_id = ux.primary_fuel_id OR f.fuel_id = ux.secondary_fuel_id
                WHERE ux.unit_id = u.unit_id
                  AND lower(f.fuel_name) LIKE :fuel_like ESCAPE '\\'
            )
            """
        )
    if status:
        params.update(day=day or date.today(), status=status)
        if conditions:
            ctes = (
                "candidate_units AS (SELECT u.unit_id FROM "
                + source
                + " WHERE "
                + " AND ".join(conditions)
                + "), "
                + _UNIT_STATUS_CTE.replace(
                    "JOIN unit u ON u.unit_id = pu.unit_id",
                    "JOIN unit u ON u.unit_id = pu.unit_id AND u.unit_id IN (SELECT unit_id FROM candidate_units)",
                )
            )
            source = "unit u JOIN management p ON p.management_id = u.management_id LEFT JOIN unit_status us ON us.unit_id = u.unit_id"
            conditions = ["u.unit_id IN (SELECT unit_id FROM candidate_units)", "COALESCE(us.status, 'not_online') = :status"]
        else:
            ctes = _UNIT_STATUS_CTE
            source += " LEFT JOIN unit_status us ON us.unit_id = u.unit_id"
            conditions.append("COALESCE(us.status, 'not_online') = :status")
    where = " AND ".join(conditions) if conditions else "TRUE"
    prefix = f"WITH {ctes}" if ctes else ""
    rows = await db_manager.aquery(
        f"""{prefix}
        SELECT u.unit_id AS id FROM {source}
        WHERE {where}
        ORDER BY p.sort_order, p.management_code, u.sort_order, u.unit_code, u.unit_id
        """,
        params or None,
    )
    return [int(r["id"]) for r in rows]


async def aunit_status_counts(unit_ids: Optional[list[int]], day: date) -> list[dict]:
    if unit_ids is not None and not unit_ids:
        return []
    where = "TRUE" if unit_ids is None else "u.unit_id = ANY(CAST(string_to_array(:ids, ',') AS bigint[]))"
    params: dict = {"day": day}
    if unit_ids is not None:
        params["ids"] = repo._id_list(unit_ids)
    rows = await db_manager.aquery(
        f"""
        WITH {_UNIT_STATUS_CTE},
        cap AS (
            SELECT pu.unit_id,
                   SUM(pup.capacity_mw) AS capacity_mw
            FROM physical_unit pu
            JOIN physical_unit_period pup ON pup.physical_unit_id = pu.physical_unit_id
            WHERE (pup.effective_from IS NULL OR pup.effective_from <= :day)
              AND (pup.effective_to IS NULL OR :day < pup.effective_to)
            GROUP BY pu.unit_id
        )
        SELECT COALESCE(us.status, 'not_online') AS status,
               count(*) AS n,
               COALESCE(SUM(cap.capacity_mw), 0) AS capacity_mw
        FROM unit u
        LEFT JOIN unit_status us ON us.unit_id = u.unit_id
        LEFT JOIN cap ON cap.unit_id = u.unit_id
        WHERE {where}
        GROUP BY 1
        """,
        params,
    )
    return rows
