"""首頁「今天」總覽：各區塊只回傳摘要數字，明細仍走各自的 API。"""
from __future__ import annotations

from datetime import date

from database.manager import db_manager
from repository.power_pages import _UNIT_STATUS_CTE

_today: date | None = None
_today_local: date | None = None


async def atoday() -> date:
    global _today, _today_local
    local = date.today()
    if _today is not None and _today_local == local:
        return _today
    rows = await db_manager.aquery("SELECT current_date AS today")
    _today = rows[0]["today"]
    _today_local = local
    return _today


async def aoutage_years(limit: int = 3) -> list[dict]:
    rows = await db_manager.aquery(
        """
        SELECT r.plan_year,
               (SELECT count(*) FROM outage_commit c WHERE c.repo_id = r.repo_id) AS commit_count,
               (SELECT count(*) FROM outage_ref f WHERE f.repo_id = r.repo_id AND f.ref_type = 'branch') AS branch_count,
               (SELECT count(*) FROM outage_ref f WHERE f.repo_id = r.repo_id AND f.ref_type = 'tag') AS tag_count,
               (SELECT jsonb_array_length(COALESCE(c.snapshot -> 'blocks', '[]'::jsonb))
                  FROM outage_ref m JOIN outage_commit c ON c.commit_id = m.commit_id
                 WHERE m.repo_id = r.repo_id AND m.ref_type = 'branch' AND m.name = 'main') AS main_blocks,
               last.message AS last_message,
               last.author AS last_author,
               last.author_name AS last_author_name,
               last.created_at AS last_at
        FROM outage_repo r
        LEFT JOIN LATERAL (
            SELECT c.message, c.author, u.user_name AS author_name, c.created_at
            FROM outage_commit c
            LEFT JOIN "user" u ON u.account = c.author
            WHERE c.repo_id = r.repo_id
            ORDER BY c.created_at DESC
            LIMIT 1
        ) last ON true
        ORDER BY r.plan_year DESC
        LIMIT :n
        """,
        {"n": limit},
    )
    out = []
    for r in rows:
        last = None
        if r.get("last_at") is not None:
            last = {
                "message": r["last_message"],
                "author": r["last_author"],
                "author_name": r["last_author_name"] or r["last_author"],
                "created_at": r["last_at"].isoformat(),
            }
        out.append(
            {
                "plan_year": int(r["plan_year"]),
                "commit_count": int(r["commit_count"]),
                "branch_count": int(r["branch_count"]),
                "tag_count": int(r["tag_count"]),
                "main_blocks": int(r["main_blocks"] or 0),
                "last_commit": last,
            }
        )
    return out


async def aunit_counts(today: date) -> dict:
    plants = await db_manager.aquery("SELECT count(*) AS n FROM management WHERE management_kind = 'plant'")
    units = await db_manager.aquery("SELECT count(*) AS n FROM unit")
    rows = await db_manager.aquery(
        f"""
        WITH {_UNIT_STATUS_CTE},
        cap AS (
            SELECT pu.unit_id, SUM(pup.capacity_mw) AS capacity_mw
            FROM physical_unit pu
            JOIN physical_unit_period pup ON pup.physical_unit_id = pu.physical_unit_id
            WHERE (pup.effective_from IS NULL OR pup.effective_from <= :day)
              AND (pup.effective_to IS NULL OR :day < pup.effective_to)
            GROUP BY pu.unit_id
        )
        SELECT COALESCE(us.status, 'not_online') AS status,
               count(*) AS n,
               COALESCE(SUM(CASE WHEN COALESCE(us.status, 'not_online') = 'commercial' THEN cap.capacity_mw ELSE 0 END), 0) AS commercial_mw
        FROM unit u
        LEFT JOIN unit_status us ON us.unit_id = u.unit_id
        LEFT JOIN cap ON cap.unit_id = u.unit_id
        GROUP BY 1
        """,
        {"day": today},
    )
    counts = {"commercial": 0, "test": 0, "not_online": 0, "retired": 0}
    commercial_mw = 0.0
    for row in rows:
        status = row["status"] if row["status"] in counts else "not_online"
        counts[status] = int(row["n"])
        commercial_mw += float(row["commercial_mw"] or 0)
    return {
        "management_count": int(plants[0]["n"]),
        "unit_count": int(units[0]["n"]),
        "status_counts": counts,
        "commercial_mw": round(commercial_mw, 6),
    }


async def aadmin_counts(include_users: bool, include_keys: bool) -> dict:
    out: dict = {}
    if include_users:
        rows = await db_manager.aquery(
            """
            SELECT (SELECT count(*) FROM "user" WHERE is_active) AS active_users,
                   (SELECT count(*) FROM role) AS role_count
            """
        )
        out["active_users"] = int(rows[0]["active_users"])
        out["role_count"] = int(rows[0]["role_count"])
    if include_keys:
        rows = await db_manager.aquery(
            """
            SELECT count(*) AS n FROM api_key
            WHERE revoked_at IS NULL
              AND (effective_from IS NULL OR effective_from <= now())
              AND (effective_to IS NULL OR now() < effective_to)
            """
        )
        out["active_api_keys"] = int(rows[0]["n"])
    return out
