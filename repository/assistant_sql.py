"""助理 Text-to-SQL 的唯讀執行。SQL 只在這裡經 db_manager 送出。"""
from __future__ import annotations

from assistant.schema_catalog import describe, view_names
from assistant.sql_guard import SqlGuardError, check
from config import get_settings
from database.manager import db_manager


def describe_for(permissions: set[str]) -> list[dict]:
    return describe(permissions)


async def arun_readonly(sql: str, permissions: set[str]) -> dict:
    settings = get_settings()
    try:
        guarded = check(sql, view_names(permissions), limit=settings.ASSISTANT_MAX_ROWS)
    except SqlGuardError as exc:
        raise ValueError(exc.code) from exc
    try:
        rows = await db_manager.aquery_readonly(guarded.sql, timeout_ms=settings.ASSISTANT_SQL_TIMEOUT_MS)
    except Exception as extra:
        detail = str(extra).strip().splitlines()[0][:180] if str(extra).strip() else "查詢失敗"
        err = ValueError("SQL_ERROR")
        err.detail = detail  # type: ignore[attr-defined]
        raise err from extra
    return {"views": list(guarded.views), "rows": rows, "row_count": len(rows)}
