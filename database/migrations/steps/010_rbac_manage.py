import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute("ALTER TABLE role ADD COLUMN IF NOT EXISTS description TEXT")
    db_manager.execute(
        "ALTER TABLE role ADD COLUMN IF NOT EXISTS is_system BOOLEAN NOT NULL DEFAULT false"
    )
    db_manager.execute("ALTER TABLE permission ADD COLUMN IF NOT EXISTS description TEXT")
    db_manager.execute(
        "ALTER TABLE permission ADD COLUMN IF NOT EXISTS is_system BOOLEAN NOT NULL DEFAULT false"
    )
    db_manager.execute(
        """
        UPDATE role
        SET is_system = true,
            description = CASE role_code
                WHEN 'admin' THEN '系統管理與兩課資料'
                WHEN 'data' THEN '資料課檢視'
                WHEN 'power' THEN '電源課檢視'
                ELSE description
            END
        WHERE role_code IN ('admin', 'data', 'power')
        """
    )
    db_manager.execute(
        """
        UPDATE permission
        SET is_system = true,
            description = CASE permission_name
                WHEN 'admin.users' THEN '管理帳號、角色與權限'
                WHEN 'admin.api_keys' THEN '管理作業系統用的 API KEY'
                WHEN 'data.view' THEN '查看資料課畫面'
                WHEN 'power.view' THEN '查看電源課畫面'
                WHEN 'demo.timeseries' THEN '讀寫示範時序資料'
                ELSE description
            END
        WHERE permission_name IN (
            'admin.users', 'admin.api_keys', 'data.view', 'power.view', 'demo.timeseries'
        )
        """
    )
    db_manager.execute(
        """
        UPDATE menu
        SET menu_name = '帳號權限'
        WHERE menu_key = 'admin-users'
        """
    )
    db_manager.execute("ALTER TABLE api_key DROP CONSTRAINT IF EXISTS api_key_created_by_fkey")
    db_manager.execute(
        """
        ALTER TABLE api_key
        ADD CONSTRAINT api_key_created_by_fkey
        FOREIGN KEY (created_by) REFERENCES "user"(user_id) ON DELETE SET NULL
        """
    )
    print("rbac manage ready")


if __name__ == "__main__":
    main()
