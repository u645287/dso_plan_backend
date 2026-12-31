from __future__ import annotations

import time
from typing import Any, Optional

from config import get_settings
from logsetting.log_utils import log_error


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000.0, 1)


def _item(status: str, *, latency_ms: Optional[float] = None, message: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {"status": status}
    if latency_ms is not None:
        out["latency_ms"] = latency_ms
    if message:
        out["message"] = message
    return out


def probe_postgres() -> dict[str, Any]:
    from database.manager import db_manager

    started = time.perf_counter()
    try:
        if db_manager.ping():
            return _item("ok", latency_ms=_ms(started))
        return _item("fail", latency_ms=_ms(started), message="SELECT 1 失敗")
    except Exception as e:
        log_error(f"health postgres: {e}")
        return _item("fail", latency_ms=_ms(started), message="連線失敗")


def probe_timescaledb() -> dict[str, Any]:
    from database.manager import db_manager

    started = time.perf_counter()
    try:
        rows = db_manager.query(
            "SELECT extversion FROM pg_extension WHERE extname = 'timescaledb'"
        )
        if rows:
            return _item("ok", latency_ms=_ms(started), message=str(rows[0]["extversion"]))
        return _item("fail", latency_ms=_ms(started), message="尚未啟用 timescaledb")
    except Exception as e:
        log_error(f"health timescaledb: {e}")
        return _item("fail", latency_ms=_ms(started), message="查詢失敗")


def probe_rabbitmq() -> dict[str, Any]:
    started = time.perf_counter()
    try:
        from kombu import Connection

        conn = Connection(get_settings().RABIT_CONN)
        conn.connect()
        conn.close()
        return _item("ok", latency_ms=_ms(started))
    except Exception as e:
        log_error(f"health rabbitmq: {e}")
        return _item("fail", latency_ms=_ms(started), message="連線失敗")


def collect_deps() -> dict[str, Any]:
    items = {
        "postgres": probe_postgres(),
        "timescaledb": probe_timescaledb(),
        "rabbitmq": probe_rabbitmq(),
    }
    ok = all(v.get("status") == "ok" for v in items.values())
    return {"ok": ok, "items": items}


async def acollect_deps() -> dict[str, Any]:
    import asyncio

    postgres, timescale, rabbit = await asyncio.gather(
        asyncio.to_thread(probe_postgres),
        asyncio.to_thread(probe_timescaledb),
        asyncio.to_thread(probe_rabbitmq),
    )
    items = {"postgres": postgres, "timescaledb": timescale, "rabbitmq": rabbit}
    ok = all(v.get("status") == "ok" for v in items.values())
    return {"ok": ok, "items": items}
