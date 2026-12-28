"""實體機組裝置容量保存至小數點後六位。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def main() -> None:
    with db_manager.transaction() as tx:
        tx.execute("LOCK TABLE physical_unit_period IN ACCESS EXCLUSIVE MODE")
        views = tx.query(
            """
            WITH RECURSIVE deps AS (
                SELECT CAST('physical_unit_period' AS regclass) AS oid, 0 AS depth
                UNION
                SELECT r.ev_class, d.depth + 1
                FROM deps d
                JOIN pg_depend dep ON dep.refobjid = d.oid
                JOIN pg_rewrite r ON r.oid = dep.objid
                WHERE r.ev_class <> d.oid AND d.depth < 20
            ), unique_deps AS (
                SELECT oid, MAX(depth) AS depth FROM deps GROUP BY oid
            )
            SELECT c.oid, n.nspname, c.relname, c.relkind, c.reloptions,
                   pg_get_userbyid(c.relowner) AS owner,
                   pg_get_viewdef(c.oid, true) AS definition,
                   obj_description(c.oid, 'pg_class') AS comment
            FROM unique_deps d
            JOIN pg_class c ON c.oid = d.oid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('v', 'm')
            ORDER BY d.depth, c.relname
            """
        )
        for v in views:
            if v["relkind"] != "v":
                raise RuntimeError("容量欄位有未支援的相依物件")
            v["full_name"] = f'{quote(v["nspname"])}.{quote(v["relname"])}'
            v["grants"] = tx.query(
                """
                SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
                       a.grantee = 0 AS is_public, a.privilege_type, a.is_grantable
                FROM pg_class c, LATERAL aclexplode(c.relacl) a
                WHERE c.oid = :oid
                """,
                {"oid": v["oid"]},
            )
            v["columns"] = tx.query(
                """
                SELECT a.attname, col_description(a.attrelid, a.attnum) AS comment
                FROM pg_attribute a
                WHERE a.attrelid = :oid AND a.attnum > 0 AND NOT a.attisdropped
                  AND col_description(a.attrelid, a.attnum) IS NOT NULL
                """,
                {"oid": v["oid"]},
            )

        for v in reversed(views):
            tx.execute(f'DROP VIEW {v["full_name"]}')

        tx.execute("ALTER TABLE physical_unit_period ALTER COLUMN capacity_mw TYPE NUMERIC(14, 6)")

        for v in views:
            options = ""
            if v["reloptions"]:
                options = " WITH (" + ", ".join(v["reloptions"]) + ")"
            tx.execute(f'CREATE VIEW {v["full_name"]}{options} AS {v["definition"]}')
            tx.execute(f'ALTER VIEW {v["full_name"]} OWNER TO {quote(v["owner"])}')
            for g in v["grants"]:
                grantee = "PUBLIC" if g["is_public"] else quote(g["grantee"])
                grantable = " WITH GRANT OPTION" if g["is_grantable"] else ""
                tx.execute(
                    f'GRANT {g["privilege_type"]} ON {v["full_name"]} TO {grantee}{grantable}'
                )
            if v["comment"] is not None:
                tx.execute(f'COMMENT ON VIEW {v["full_name"]} IS {literal(v["comment"])}')
            for col in v["columns"]:
                tx.execute(
                    f'COMMENT ON COLUMN {v["full_name"]}.{quote(col["attname"])} IS {literal(col["comment"])}'
                )
    print("capacity precision ready")


if __name__ == "__main__":
    main()
