from celery.schedules import crontab

from database.manager import db_manager

CATALOG = {
    "demo_heartbeat": {
        "name": "示範心跳",
        "task_name": "tasks.task.demo_heartbeat_task",
        "default_cron": "*/15 * * * *",
    },
    "assistant_purge": {
        "name": "清除過期助理對話",
        "task_name": "tasks.task.assistant_purge_task",
        "default_cron": "30 3 * * *",
    },
    "gdis_purchase_sync": {
        "name": "GDIS 同步",
        "task_name": "tasks.task.gdis_purchase_sync_task",
        "default_cron": "0 4 * * *",
    },
}


def crontab_from_cron(expr: str, default_minute: int = 0, default_hour: int = 0) -> crontab:
    parts = (expr or "").strip().split()
    if len(parts) < 2:
        return crontab(minute=default_minute, hour=default_hour)
    return crontab(
        minute=parts[0],
        hour=parts[1],
        day_of_month=parts[2] if len(parts) > 2 else "*",
        month_of_year=parts[3] if len(parts) > 3 else "*",
        day_of_week=parts[4] if len(parts) > 4 else "*",
    )


def table_has_catalog_jobs() -> bool:
    rows = db_manager.query("SELECT COUNT(*) AS n FROM cron_jobs")
    return bool(rows and int(rows[0]["n"]) > 0)


def list_enabled_for_beat() -> list[dict]:
    return db_manager.query(
        """
        SELECT job_code, task_name, cron_expr
        FROM cron_jobs
        WHERE enabled = true
        ORDER BY job_code
        """
    )


def mark_job(job_code: str, status: str, message: str = "") -> None:
    db_manager.execute(
        """
        UPDATE cron_jobs
        SET last_status = :status,
            last_run_at = now(),
            last_message = :message,
            updated_at = now()
        WHERE job_code = :job_code
        """,
        {"status": status, "message": message, "job_code": job_code},
    )
