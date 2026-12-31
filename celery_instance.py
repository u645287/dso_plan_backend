from celery import Celery
from celery.schedules import crontab
from celery.signals import worker_process_init

from config import get_settings

settings = get_settings()

celery_app = Celery(
    "dso_plan_tasks",
    broker=settings.RABIT_CONN,
    backend=settings.db_url_celery_backend,
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Asia/Taipei",
    enable_utc=True,
    result_expires=3600,
    broker_connection_retry_on_startup=True,
    control_queue_exclusive=True,
    event_queue_exclusive=True,
    beat_scheduler="schedulers.db_scheduler:CronJobsScheduler",
    beat_schedule={
        "demo-heartbeat": {
            "task": "tasks.task.demo_heartbeat_task",
            "schedule": crontab(minute="*/15"),
        }
    },
)

from tasks import task as _celery_tasks  # noqa: E402,F401

celery_app.autodiscover_tasks(["tasks.task"])


@worker_process_init.connect
def _dispose_db_engine_on_worker_start(**_kwargs):
    from database.manager import db_manager

    db_manager.dispose(close=False)
