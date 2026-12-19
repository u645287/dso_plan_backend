import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

PERMS = (
    ("power.unit.manage", "機組管理", "管理電廠、機組、燃料與生效期間"),
    ("power.outage.view", "大修排程檢視", "檢視大修排程與版本歷史"),
    ("power.outage.edit", "大修排程編輯", "編輯工作區、commit、建立分支與合併到非 main 分支"),
    ("power.outage.approve", "大修排程核准", "建立年度、合併到 main、reset、tag、刪除分支"),
)
ROLE_PERMS = {
    "admin": ("power.unit.manage", "power.outage.view", "power.outage.edit", "power.outage.approve"),
    "power": ("power.unit.manage", "power.outage.view", "power.outage.edit"),
}
CHILDREN = (
    ("power-outage", "大修排程", "/power/outage", "power.outage.view", 1),
    ("power-outage-history", "版本歷史", "/power/outage/history", "power.outage.view", 2),
    ("power-units", "機組管理", "/power/units", "power.unit.manage", 3),
)


def main() -> None:
    for name, display, desc in PERMS:
        db_manager.execute(
            """
            INSERT INTO permission (permission_name, display_name, description, is_system)
            VALUES (:name, :display, :desc, true)
            ON CONFLICT (permission_name) DO UPDATE SET
                display_name = EXCLUDED.display_name,
                description = EXCLUDED.description,
                is_system = true
            """,
            {"name": name, "display": display, "desc": desc},
        )
    for role_code, perms in ROLE_PERMS.items():
        for name in perms:
            db_manager.execute(
                """
                INSERT INTO role_permission (role_id, permission_id)
                SELECT r.role_id, p.permission_id
                FROM role r, permission p
                WHERE r.role_code = :role_code AND p.permission_name = :name
                ON CONFLICT DO NOTHING
                """,
                {"role_code": role_code, "name": name},
            )
    db_manager.execute(
        """
        INSERT INTO menu (menu_key, menu_name, path, section_code, permission_name, sort_order, parent_key)
        VALUES ('power', '電源課', NULL, 'power', NULL, 20, NULL)
        ON CONFLICT (menu_key) DO UPDATE SET
            menu_name = EXCLUDED.menu_name,
            path = EXCLUDED.path,
            permission_name = EXCLUDED.permission_name,
            sort_order = EXCLUDED.sort_order,
            parent_key = NULL
        """
    )
    for key, name, path, perm, sort in CHILDREN:
        db_manager.execute(
            """
            INSERT INTO menu (menu_key, menu_name, path, section_code, permission_name, sort_order, parent_key)
            VALUES (:key, :name, :path, 'power', :perm, :sort, 'power')
            ON CONFLICT (menu_key) DO UPDATE SET
                menu_name = EXCLUDED.menu_name,
                path = EXCLUDED.path,
                permission_name = EXCLUDED.permission_name,
                sort_order = EXCLUDED.sort_order,
                parent_key = 'power'
            """,
            {"key": key, "name": name, "path": path, "perm": perm, "sort": sort},
        )
    db_manager.execute("DELETE FROM menu WHERE menu_key = 'power-home'")
    print("power menu ready")


if __name__ == "__main__":
    main()
