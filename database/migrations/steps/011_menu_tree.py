import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute("ALTER TABLE menu ADD COLUMN IF NOT EXISTS parent_key VARCHAR(64)")
    db_manager.execute("ALTER TABLE menu ALTER COLUMN path DROP NOT NULL")
    db_manager.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'menu_parent_key_fkey'
            ) THEN
                ALTER TABLE menu
                ADD CONSTRAINT menu_parent_key_fkey
                FOREIGN KEY (parent_key) REFERENCES menu(menu_key);
            END IF;
        END $$;
        """
    )
    db_manager.execute(
        """
        INSERT INTO menu (menu_key, menu_name, path, section_code, permission_name, sort_order, parent_key)
        VALUES ('system', '系統管理', NULL, 'admin', NULL, 90, NULL)
        ON CONFLICT (menu_key) DO UPDATE SET
            menu_name = EXCLUDED.menu_name,
            path = EXCLUDED.path,
            section_code = EXCLUDED.section_code,
            permission_name = EXCLUDED.permission_name,
            sort_order = EXCLUDED.sort_order,
            parent_key = EXCLUDED.parent_key
        """
    )
    db_manager.execute(
        """
        UPDATE menu
        SET parent_key = 'system', sort_order = 1
        WHERE menu_key = 'admin-users'
        """
    )
    db_manager.execute(
        """
        UPDATE menu
        SET parent_key = 'system', sort_order = 2
        WHERE menu_key = 'admin-keys'
        """
    )
    print("menu tree ready")


if __name__ == "__main__":
    main()
