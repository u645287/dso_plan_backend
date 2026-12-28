"""移除虛擬機組的權屬欄位，權屬僅由電廠維護。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    with db_manager.transaction() as tx:
        tx.execute("LOCK TABLE unit IN ACCESS EXCLUSIVE MODE")
        different = tx.query(
            """
            SELECT count(*) AS n FROM unit u JOIN plant p ON p.plant_id = u.plant_id
            WHERE u.ownership IS DISTINCT FROM p.ownership
            """
        )[0]["n"]
        if different:
            raise RuntimeError("部分虛擬機組的權屬與電廠不同，已停止移除")
        view = tx.query(
            """
            SELECT pg_get_viewdef(c.oid, true) AS definition,
                   pg_get_userbyid(c.relowner) AS owner, c.reloptions
            FROM pg_class c WHERE c.oid = CAST('assistant_unit' AS regclass)
            """
        )[0]
        definition = view["definition"]
        if definition.count("u.ownership,") != 1:
            raise RuntimeError("assistant_unit 定義與預期不同")
        definition = definition.replace("u.ownership,", "")
        tx.execute("DROP VIEW assistant_unit")
        tx.execute("ALTER TABLE unit DROP COLUMN ownership")
        options = " WITH (" + ", ".join(view["reloptions"]) + ")" if view["reloptions"] else ""
        tx.execute(f"CREATE VIEW assistant_unit{options} AS {definition}")
        owner = '"' + view["owner"].replace('"', '""') + '"'
        tx.execute(f"ALTER VIEW assistant_unit OWNER TO {owner}")
    print("virtual unit ownership removed")


if __name__ == "__main__":
    main()
