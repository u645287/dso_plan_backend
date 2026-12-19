import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

# (menu_key, menu_name, path, permission, sort, parent_key)
MENUS = (
    ("power-outage-group", "大修排程", None, "power.outage.view", 1, "power"),
    ("power-outage", "排程作業", "/power/outage", "power.outage.view", 1, "power-outage-group"),
    ("power-outage-history", "版本管控", "/power/outage/history", "power.outage.view", 2, "power-outage-group"),
    ("power-units", "電廠機組管理", "/power/units", "power.unit.manage", 2, "power"),
)


def main() -> None:
    for key, name, path, perm, sort, parent in MENUS:
        db_manager.execute(
            """
            INSERT INTO menu (menu_key, menu_name, path, section_code, permission_name, sort_order, parent_key)
            VALUES (:key, :name, :path, 'power', :perm, :sort, :parent)
            ON CONFLICT (menu_key) DO UPDATE SET
                menu_name = EXCLUDED.menu_name,
                path = EXCLUDED.path,
                permission_name = EXCLUDED.permission_name,
                sort_order = EXCLUDED.sort_order,
                parent_key = EXCLUDED.parent_key
            """,
            {"key": key, "name": name, "path": path, "perm": perm, "sort": sort, "parent": parent},
        )
    db_manager.execute(
        """
        UPDATE permission SET description = '檢視大修排程作業與版本管控'
        WHERE permission_name = 'power.outage.view'
        """
    )
    print("power menu group ready")


if __name__ == "__main__":
    main()
