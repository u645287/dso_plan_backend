import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402
from security import hash_password  # noqa: E402

ROLES = (
    ("admin", "系統管理員"),
    ("data", "資料課"),
    ("power", "電源課"),
)
PERMS = (
    ("admin.users", "帳號管理"),
    ("admin.api_keys", "API KEY 管理"),
    ("data.view", "資料課檢視"),
    ("power.view", "電源課檢視"),
    ("demo.timeseries", "示範時序"),
)
ROLE_PERMS = {
    "admin": (
        "admin.users",
        "admin.api_keys",
        "data.view",
        "power.view",
        "demo.timeseries",
    ),
    "data": ("data.view",),
    "power": ("power.view",),
}
MENUS = (
    ("data-home", "資料課", "/data", "data", "data.view", 10),
    ("power-home", "電源課", "/power", "power", "power.view", 20),
    ("admin-users", "帳號管理", "/admin/users", "admin", "admin.users", 90),
    ("admin-keys", "API KEY", "/admin/api-keys", "admin", "admin.api_keys", 91),
)
USERS = (
    ("admin", "系統管理員", "admin", True),
    ("data01", "資料課測試", "data", True),
    ("power01", "電源課測試", "power", True),
)
DEFAULT_PASSWORD = "Admin@ChangeMe1"


def main() -> None:
    for code, name in ROLES:
        db_manager.execute(
            """
            INSERT INTO role (role_code, role_name)
            VALUES (:code, :name)
            ON CONFLICT (role_code) DO UPDATE SET role_name = EXCLUDED.role_name
            """,
            {"code": code, "name": name},
        )
    for pname, display in PERMS:
        db_manager.execute(
            """
            INSERT INTO permission (permission_name, display_name)
            VALUES (:pname, :display)
            ON CONFLICT (permission_name) DO UPDATE SET display_name = EXCLUDED.display_name
            """,
            {"pname": pname, "display": display},
        )
    for role_code, perms in ROLE_PERMS.items():
        for pname in perms:
            db_manager.execute(
                """
                INSERT INTO role_permission (role_id, permission_id)
                SELECT r.role_id, p.permission_id
                FROM role r, permission p
                WHERE r.role_code = :role_code AND p.permission_name = :pname
                ON CONFLICT DO NOTHING
                """,
                {"role_code": role_code, "pname": pname},
            )
    for key, name, path, section, perm, sort in MENUS:
        db_manager.execute(
            """
            INSERT INTO menu (menu_key, menu_name, path, section_code, permission_name, sort_order)
            VALUES (:key, :name, :path, :section, :perm, :sort)
            ON CONFLICT (menu_key) DO UPDATE SET
                menu_name = EXCLUDED.menu_name,
                path = EXCLUDED.path,
                section_code = EXCLUDED.section_code,
                permission_name = EXCLUDED.permission_name,
                sort_order = EXCLUDED.sort_order
            """,
            {
                "key": key,
                "name": name,
                "path": path,
                "section": section,
                "perm": perm,
                "sort": sort,
            },
        )
    pwd = hash_password(DEFAULT_PASSWORD)
    for account, user_name, role_code, must_change in USERS:
        db_manager.execute(
            """
            INSERT INTO "user" (account, user_name, password_hash, role_id, must_change_password)
            SELECT :account, :user_name, :pwd, r.role_id, :must_change
            FROM role r
            WHERE r.role_code = :role_code
            ON CONFLICT (account) DO NOTHING
            """,
            {
                "account": account,
                "user_name": user_name,
                "pwd": pwd,
                "must_change": must_change,
                "role_code": role_code,
            },
        )
    print("seed ready")


if __name__ == "__main__":
    main()
