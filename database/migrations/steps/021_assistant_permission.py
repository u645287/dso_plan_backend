import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

ROLES = ("admin", "data", "power")


def main() -> None:
    db_manager.execute(
        """
        INSERT INTO permission (permission_name, display_name, description, is_system)
        VALUES ('assistant.use', '首頁助理', '使用首頁的地端語言模型助理調閱系統資料', true)
        ON CONFLICT (permission_name) DO UPDATE SET
            display_name = EXCLUDED.display_name,
            description = EXCLUDED.description,
            is_system = true
        """
    )
    for role_code in ROLES:
        db_manager.execute(
            """
            INSERT INTO role_permission (role_id, permission_id)
            SELECT r.role_id, p.permission_id
            FROM role r, permission p
            WHERE r.role_code = :role_code AND p.permission_name = 'assistant.use'
            ON CONFLICT DO NOTHING
            """,
            {"role_code": role_code},
        )
    db_manager.execute(
        """
        INSERT INTO cron_jobs (job_code, name, task_name, cron_expr, enabled)
        VALUES ('assistant_purge', '清除過期助理對話', 'tasks.task.assistant_purge_task', '30 3 * * *', true)
        ON CONFLICT (job_code) DO NOTHING
        """
    )
    print("assistant permission ready")


if __name__ == "__main__":
    main()
