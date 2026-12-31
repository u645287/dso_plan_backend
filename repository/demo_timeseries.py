from datetime import datetime
from typing import Optional

from database.manager import db_manager


async def ainsert_sample(ts: datetime, source: str, metric: str, value: float) -> dict:
    row = await db_manager.aexecute_returning(
        """
        INSERT INTO ts_demo_sample (ts, source, metric, value)
        VALUES (:ts, :source, :metric, :value)
        RETURNING ts, source, metric, value, created_at
        """,
        {"ts": ts, "source": source, "metric": metric, "value": value},
    )
    return row or {}


async def alist_samples(limit: int = 50, source: Optional[str] = None) -> list[dict]:
    if source:
        return await db_manager.aquery(
            """
            SELECT ts, source, metric, value, created_at
            FROM ts_demo_sample
            WHERE source = :source
            ORDER BY ts DESC
            LIMIT :limit
            """,
            {"source": source, "limit": limit},
        )
    return await db_manager.aquery(
        """
        SELECT ts, source, metric, value, created_at
        FROM ts_demo_sample
        ORDER BY ts DESC
        LIMIT :limit
        """,
        {"limit": limit},
    )


def insert_heartbeat() -> None:
    db_manager.execute(
        """
        INSERT INTO ts_demo_sample (ts, source, metric, value)
        VALUES (now(), 'beat', 'heartbeat', 1)
        """
    )
    db_manager.execute(
        """
        DELETE FROM ts_demo_sample
        WHERE metric = 'heartbeat' AND ts < now() - interval '7 days'
        """
    )
