import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS cron_jobs (
            job_id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            job_code      VARCHAR(64) NOT NULL UNIQUE,
            name          VARCHAR(128) NOT NULL,
            task_name     VARCHAR(255) NOT NULL,
            cron_expr     VARCHAR(64) NOT NULL,
            enabled       BOOLEAN NOT NULL DEFAULT true,
            last_status   VARCHAR(32),
            last_run_at   TIMESTAMPTZ,
            last_message  TEXT,
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    db_manager.execute(
        """
        INSERT INTO cron_jobs (job_code, name, task_name, cron_expr, enabled)
        VALUES (
            'demo_heartbeat',
            '示範心跳',
            'tasks.task.demo_heartbeat_task',
            '* * * * *',
            true
        )
        ON CONFLICT (job_code) DO NOTHING
        """
    )
    print("cron_jobs ready")


if __name__ == "__main__":
    main()
