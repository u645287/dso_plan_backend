"""GDIS SQL Server 唯讀連線與讀取。"""
from __future__ import annotations

import threading
import time

from config import get_settings

_IDENT = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
_conn = None
_conn_lock = threading.Lock()
_REMOTE_TTL = 60.0
_remote_cache: tuple[float, list[dict]] | None = None


def _ident(name: str) -> str:
    text = (name or "").strip()
    if not text or any(ch not in _IDENT for ch in text):
        raise ValueError("GDIS_CONFIG_INVALID")
    return text


def gdis_status() -> dict:
    settings = get_settings()
    configured = bool(settings.GDIS_HOST and settings.GDIS_DB and settings.GDIS_USER and settings.GDIS_PASSWORD)
    return {
        "configured": configured,
        "host": settings.GDIS_HOST or None,
        "port": settings.GDIS_PORT,
        "database": settings.GDIS_DB or None,
    }


def _connect():
    global _conn
    settings = get_settings()
    try:
        import pymssql
    except ImportError as exc:
        raise ValueError("GDIS_DRIVER_MISSING") from exc
    with _conn_lock:
        if _conn is not None:
            try:
                cur = _conn.cursor()
                cur.execute("SELECT 1")
                cur.fetchall()
                return _conn
            except Exception:
                try:
                    _conn.close()
                except Exception:
                    pass
                _conn = None
        _conn = pymssql.connect(
            server=settings.GDIS_HOST,
            port=settings.GDIS_PORT,
            user=settings.GDIS_USER,
            password=settings.GDIS_PASSWORD,
            database=settings.GDIS_DB,
            login_timeout=8,
            timeout=120,
        )
        return _conn


def fetch_gdis_units() -> list[dict]:
    global _remote_cache
    now = time.monotonic()
    if _remote_cache and now - _remote_cache[0] < _REMOTE_TTL:
        return [dict(row) for row in _remote_cache[1]]
    settings = get_settings()
    table = _ident(settings.GDIS_UNIT_TABLE)
    col_id = _ident(settings.GDIS_COL_UNIT_ID)
    col_number = _ident(settings.GDIS_COL_UNIT_NUMBER)
    col_name = _ident(settings.GDIS_COL_UNIT_NAME)
    col_status = _ident(settings.GDIS_COL_STATUS)
    sql = (
        f"SELECT [{col_id}] AS gdis_unit_id, [{col_number}] AS gdis_unit_number, "
        f"[{col_name}] AS gdis_unit_name, [{col_status}] AS unit_status "
        f"FROM [{table}] "
        f"WHERE [{col_number}] IS NOT NULL AND LTRIM(RTRIM(CAST([{col_number}] AS nvarchar(64)))) <> ''"
    )
    conn = _connect()
    try:
        cur = conn.cursor(as_dict=True)
        cur.execute(sql)
        rows = cur.fetchall() or []
    except Exception:
        with _conn_lock:
            try:
                if _conn is not None:
                    _conn.close()
            except Exception:
                pass
            _conn = None
        raise
    out = []
    for row in rows:
        number = row.get("gdis_unit_number")
        number = None if number in (None, "") else str(number).strip()
        if not number:
            continue
        out.append(
            {
                "gdis_unit_id": int(row["gdis_unit_id"]) if row.get("gdis_unit_id") is not None else None,
                "gdis_unit_number": number,
                "gdis_unit_name": None if row.get("gdis_unit_name") in (None, "") else str(row.get("gdis_unit_name")),
                "unit_status": row.get("unit_status"),
            }
        )
    _remote_cache = (time.monotonic(), out)
    return [dict(row) for row in out]
