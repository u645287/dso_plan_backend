"""電廠與機組清單的伺服器端篩選與分頁。"""
from __future__ import annotations

from datetime import date
from typing import Optional

from database.manager import db_manager
from repository import power_units as repo


def _contains(*fields: str) -> str:
    return "(" + " OR ".join(f"strpos(lower(CAST({f} AS text)), :q) > 0" for f in fields) + ")"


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
    counts = (
        await db_manager.aquery(
            f"""{prefix}
            SELECT (SELECT count(*) FROM {source} WHERE {where}) AS total,
                   (SELECT count(*) FROM {table}) AS overall
            """,
            params,
        )
    )[0]
    total = int(counts["total"])
    page, offset = page_bounds(total, page, page_size)
    ids: list[int] = []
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
        "overall": int(counts["overall"]),
    }


async def alist_plants_page(
    *,
    page: int = 1,
    page_size: int = 20,
    q: str = "",
    status: Optional[str] = None,
    grid_connection: Optional[str] = None,
    day: Optional[date] = None,
) -> dict:
    params: dict = {}
    conditions: list[str] = []
    ctes = ""
    source = "plant p"
    if grid_connection:
        conditions.append("COALESCE(p.grid_connection, 'main') = :grid_connection")
        params["grid_connection"] = grid_connection
    if status:
        params.update(day=day or date.today(), status=status)
        ctes = """
        plant_status AS (
            SELECT pp.plant_id,
                CASE
                    WHEN bool_or(pp.effective_from <= :day AND (pp.effective_to IS NULL OR :day < pp.effective_to))
                        THEN 'commercial'
                    WHEN bool_or(pp.effective_from > :day) THEN 'not_online'
                    ELSE 'retired'
                END AS status
            FROM plant_period pp
            GROUP BY pp.plant_id
        )
        """
        source += " LEFT JOIN plant_status ps ON ps.plant_id = p.plant_id"
        conditions.append("COALESCE(ps.status, 'not_online') = :status")
    q = q.strip().lower()
    if q:
        params["q"] = q
        conditions.append(
            _contains(
                "p.plant_code",
                "p.plant_name",
                "CASE p.ownership WHEN 'own' THEN '自有' WHEN 'ipp' THEN '民營' END",
                "p.county",
                "replace(p.county, '臺', '台')",
                "p.grid_county",
                "replace(p.grid_county, '臺', '台')",
            )
        )
    ids, meta = await _page(
        ctes=ctes,
        source=source,
        key="p.plant_id",
        order="p.sort_order, p.plant_code, p.plant_id",
        table="plant",
        conditions=conditions,
        params=params,
        page=page,
        page_size=page_size,
    )
    return {"items": await repo.alist_plants(plant_ids=ids), **meta}


async def alist_units_page(
    *,
    page: int = 1,
    page_size: int = 20,
    q: str = "",
    status: Optional[str] = None,
    grid_connection: Optional[str] = None,
    plant_id: Optional[int] = None,
    pending_only: bool = False,
    day: Optional[date] = None,
) -> dict:
    params: dict = {}
    conditions: list[str] = []
    ctes = ""
    source = "unit u JOIN plant p ON p.plant_id = u.plant_id"
    if plant_id is not None:
        conditions.append("u.plant_id = :plant_id")
        params["plant_id"] = plant_id
    if pending_only:
        conditions.append("u.review_pending = TRUE")
    if grid_connection:
        conditions.append("COALESCE(u.grid_connection, 'main') = :grid_connection")
        params["grid_connection"] = grid_connection
    if status:
        params.update(day=day or date.today(), status=status)
        ctes = """
        physical_status AS (
            SELECT pup.physical_unit_id,
                CASE
                    WHEN bool_or(pup.effective_from <= :day AND (pup.effective_to IS NULL OR :day < pup.effective_to))
                        THEN (array_agg(pup.status ORDER BY pup.effective_from)
                              FILTER (WHERE pup.effective_from <= :day AND (pup.effective_to IS NULL OR :day < pup.effective_to)))[1]
                    WHEN bool_or(pup.effective_from > :day) THEN 'not_online'
                    ELSE 'retired'
                END AS status
            FROM physical_unit_period pup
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
        source += " LEFT JOIN unit_status us ON us.unit_id = u.unit_id"
        conditions.append("COALESCE(us.status, 'not_online') = :status")
    q = q.strip().lower()
    if q:
        params["q"] = q
        source += " LEFT JOIN unit_tech_type tt ON tt.tech_type_id = u.tech_type_id"
        conditions.append(
            f"""(
                {_contains("p.plant_name", "u.unit_code", "u.unit_name", "u.unit_id", "u.review_note", "tt.type_name")}
                OR u.unit_id IN (
                    SELECT m.unit_id FROM unit_meter m WHERE {_contains("m.elec_id")}
                )
                OR u.unit_id IN (
                    SELECT g.unit_id FROM gdis_unit_link g
                    WHERE g.unit_id IS NOT NULL
                      AND {_contains("g.gdis_unit_id", "g.unit_number", "g.unit_name")}
                )
                OR u.unit_id IN (
                    SELECT pu.unit_id
                    FROM physical_unit pu
                    LEFT JOIN unit_tech_type pt ON pt.tech_type_id = pu.tech_type_id
                    WHERE {_contains("pu.physical_code", "pu.physical_name", "pt.type_name")}
                )
                OR u.unit_id IN (
                    SELECT pu.unit_id
                    FROM physical_unit pu
                    JOIN physical_unit_period pup ON pup.physical_unit_id = pu.physical_unit_id
                    WHERE pup.primary_fuel_id IN (SELECT f.fuel_id FROM fuel f WHERE {_contains("f.fuel_name")})
                       OR pup.secondary_fuel_id IN (SELECT f.fuel_id FROM fuel f WHERE {_contains("f.fuel_name")})
                )
            )"""
        )
    ids, meta = await _page(
        ctes=ctes,
        source=source,
        key="u.unit_id",
        order="p.sort_order, p.plant_code, u.sort_order, u.unit_code, u.unit_id",
        table="unit",
        conditions=conditions,
        params=params,
        page=page,
        page_size=page_size,
    )
    return {"items": await repo.alist_units(unit_ids=ids), **meta}


async def alist_unit_options() -> list[dict]:
    return await db_manager.aquery(
        """
        SELECT u.unit_id, u.unit_code, u.unit_name, p.plant_name
        FROM unit u
        JOIN plant p ON p.plant_id = u.plant_id
        ORDER BY p.sort_order, p.plant_code, u.sort_order, u.unit_code
        """
    )
