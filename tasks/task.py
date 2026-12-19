from celery_instance import celery_app
from config import get_settings
from logsetting.log_utils import log_error, log_info
from repository.assistant import purge_expired
from repository.cron_jobs import mark_job
from repository.demo_timeseries import insert_heartbeat


@celery_app.task(name="tasks.task.demo_heartbeat_task")
def demo_heartbeat_task():
    try:
        insert_heartbeat()
        mark_job("demo_heartbeat", "success", "heartbeat written")
        log_info("demo_heartbeat_task ok")
        return {"ok": True}
    except Exception as exc:
        mark_job("demo_heartbeat", "failed", str(exc))
        log_error(f"demo_heartbeat_task failed: {exc}")
        raise


@celery_app.task(name="tasks.task.assistant_purge_task")
def assistant_purge_task():
    days = get_settings().ASSISTANT_RETENTION_DAYS
    try:
        n = purge_expired(days)
        mark_job("assistant_purge", "success", f"deleted {n} conversations older than {days} days")
        log_info(f"assistant_purge_task deleted {n}")
        return {"ok": True, "deleted": n}
    except Exception as exc:
        mark_job("assistant_purge", "failed", str(exc))
        log_error(f"assistant_purge_task failed: {exc}")
        raise
