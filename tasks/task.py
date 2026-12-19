from celery_instance import celery_app
from logsetting.log_utils import log_error, log_info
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
