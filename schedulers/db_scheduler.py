"""Celery Beat：定期從 cron_jobs 重載啟用中的任務。"""
from __future__ import annotations

import time

from celery.beat import Scheduler

from config import get_settings
from logsetting.log_utils import log_error, log_info
from repository.cron_jobs import crontab_from_cron, list_enabled_for_beat, table_has_catalog_jobs


class CronJobsScheduler(Scheduler):
    def __init__(self, *args, **kwargs):
        self._last_reload = 0.0
        self._using_db = False
        super().__init__(*args, **kwargs)

    def setup_schedule(self):
        self.install_default_entries(self.data)
        self.sync_from_db(initial=True)
        self._last_reload = time.monotonic()

    def tick(self, *args, **kwargs):
        now = time.monotonic()
        reload_sec = max(15, int(get_settings().CRON_JOBS_RELOAD_SEC))
        if now - self._last_reload >= reload_sec:
            self.sync_from_db()
            self._last_reload = now
        return super().tick(*args, **kwargs)

    def sync_from_db(self, *, initial: bool = False) -> None:
        try:
            has_jobs = table_has_catalog_jobs()
            rows = list_enabled_for_beat() if has_jobs else []
        except Exception as exc:
            log_error(f"Beat 讀取 cron_jobs 失敗，沿用目前排程：{exc}")
            if initial:
                self._apply_cron_entries(self.app.conf.beat_schedule or {})
                self._using_db = False
            return

        if not has_jobs:
            if initial or self._using_db:
                log_info("cron_jobs 尚未種子，改用程式內建 beat_schedule")
                self._apply_cron_entries(self.app.conf.beat_schedule or {})
                self._using_db = False
            return

        entries = {}
        for row in rows:
            entries[row["job_code"]] = {
                "task": row["task_name"],
                "schedule": crontab_from_cron(row["cron_expr"]),
            }
        self._apply_cron_entries(entries)
        self._using_db = True

    def _apply_cron_entries(self, entries: dict) -> None:
        wanted = set(entries)
        for name in list(self.schedule):
            if name not in wanted and name != "celery.backend_cleanup":
                self.schedule.pop(name, None)
        for key, spec in entries.items():
            entry = self.Entry(**dict(spec, name=key, app=self.app))
            existing = self.schedule.get(key)
            if existing:
                existing.update(entry)
            else:
                self.schedule[key] = entry
