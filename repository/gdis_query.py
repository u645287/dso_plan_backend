"""GDIS SQL Server 唯讀查詢：未註冊 UNIT_NUMBER 清單。"""
from __future__ import annotations

import asyncio
import secrets
import threading
import time
from collections import OrderedDict

from typing import Any, Optional

from config import get_settings
from database.manager import db_manager

_IDENT = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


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
    settings = get_settings()
    try:
        import pymssql
    except ImportError as exc:
        raise ValueError("GDIS_DRIVER_MISSING") from exc
    return pymssql.connect(
        server=settings.GDIS_HOST,
        port=settings.GDIS_PORT,
        user=settings.GDIS_USER,
        password=settings.GDIS_PASSWORD,
        database=settings.GDIS_DB,
        login_timeout=8,
        timeout=20,
    )


def fetch_gdis_units() -> list[dict]:
    settings = get_settings()
    table = _ident(settings.GDIS_UNIT_TABLE)
    col_id = _ident(settings.GDIS_COL_UNIT_ID)
    col_number = _ident(settings.GDIS_COL_UNIT_NUMBER)
    col_name = _ident(settings.GDIS_COL_UNIT_NAME)
    col_status = _ident(settings.GDIS_COL_STATUS)
    sql = (
        f"SELECT [{col_id}] AS gdis_unit_id, [{col_number}] AS unit_number, "
        f"[{col_name}] AS unit_name, [{col_status}] AS unit_status "
        f"FROM [{table}]"
    )
    conn = _connect()
    try:
        cur = conn.cursor(as_dict=True)
        cur.execute(sql)
        rows = cur.fetchall() or []
    finally:
        conn.close()
    out = []
    for row in rows:
        number = row.get("unit_number")
        number = None if number in (None, "") else str(number).strip()
        if not number:
            continue
        out.append(
            {
                "gdis_unit_id": int(row["gdis_unit_id"]) if row.get("gdis_unit_id") is not None else None,
                "unit_number": number,
                "unit_name": None if row.get("unit_name") in (None, "") else str(row.get("unit_name")),
                "unit_status": row.get("unit_status"),
            }
        )
    return out


async def alist_unregistered() -> dict:
    status = gdis_status()
    if not status["configured"]:
        return {**status, "connected": False, "reason": "GDIS_NOT_CONFIGURED", "items": []}
    try:
        remote = await asyncio.to_thread(fetch_gdis_units)
    except ValueError:
        raise
    except Exception as exc:
        return {
            **status,
            "connected": False,
            "reason": "GDIS_UNREACHABLE",
            "detail": str(exc)[:200],
            "items": [],
        }
    links = await db_manager.aquery(
        """
        SELECT gdis_unit_id, unit_number
        FROM gdis_unit_link
        WHERE unit_id IS NOT NULL
        """
    )
    known_numbers = {str(r["unit_number"]).strip() for r in links if r.get("unit_number")}
    known_ids = {int(r["gdis_unit_id"]) for r in links if r.get("gdis_unit_id") is not None}
    items = []
    for row in remote:
        number = row["unit_number"]
        gid = row.get("gdis_unit_id")
        if number in known_numbers:
            continue
        if not number and gid in known_ids:
            continue
        if gid is not None and gid in known_ids:
            continue
        items.append(row)
    items.sort(key=lambda r: (str(r.get("unit_number") or ""), r.get("gdis_unit_id") or 0))
    return {**status, "connected": True, "reason": None, "items": items, "count": len(items)}


_SNAPSHOT_TTL = 30 * 60
_SNAPSHOT_LIMIT = 20
_snapshots: OrderedDict[str, dict] = OrderedDict()
_snapshot_lock = threading.Lock()


def _filter_unregistered(items: list[dict], links: list[dict]) -> list[dict]:
    known_numbers = {str(r["unit_number"]).strip() for r in links if r.get("unit_number")}
    known_ids = {int(r["gdis_unit_id"]) for r in links if r.get("gdis_unit_id") is not None}
    return [
        row for row in items
        if row["unit_number"] not in known_numbers
        and (row.get("gdis_unit_id") is None or int(row["gdis_unit_id"]) not in known_ids)
    ]


def _slice(snapshot: dict, token: str, items: list[dict], page: int, page_size: int, q: str) -> dict:
    from repository.power_pages import page_bounds

    q = q.strip().lower()
    if q:
        fields = snapshot["search"]
        matched = [item for item in items if q in fields[id(item)]]
    else:
        matched = items
    page, offset = page_bounds(len(matched), page, page_size)
    return {
        **snapshot["meta"],
        "items": matched[offset:offset + page_size],
        "count": len(items),
        "total": len(matched),
        "overall": len(items),
        "page": page,
        "page_size": page_size,
        "snapshot": token,
    }


def _purge(now: float) -> None:
    expired = [key for key, value in _snapshots.items() if now - value["used"] > _SNAPSHOT_TTL]
    for key in expired:
        del _snapshots[key]


async def arefresh_unregistered_page(account: str, page_size: int = 20) -> dict:
    data = await alist_unregistered()
    if not data.get("connected"):
        return {**data, "total": 0, "overall": 0, "page": 1, "page_size": page_size}
    items = data["items"]
    meta = {k: v for k, v in data.items() if k != "items"}
    search = {
        id(item): "\n".join(
            str(item.get(k) if item.get(k) is not None else "").lower()
            for k in ("unit_number", "gdis_unit_id", "unit_name", "unit_status")
        )
        for item in items
    }
    token = secrets.token_urlsafe(24)
    now = time.monotonic()
    snapshot = {"account": account, "items": items, "meta": meta, "search": search, "used": now}
    with _snapshot_lock:
        _purge(now)
        _snapshots[token] = snapshot
        while len(_snapshots) > _SNAPSHOT_LIMIT:
            _snapshots.popitem(last=False)
    return _slice(snapshot, token, items, 1, page_size, "")


async def aunregistered_page(account: str, token: str, page: int, page_size: int, q: str = "") -> dict:
    now = time.monotonic()
    with _snapshot_lock:
        _purge(now)
        snapshot = _snapshots.get(token)
        if snapshot is None or snapshot["account"] != account:
            raise ValueError("GDIS_SNAPSHOT_EXPIRED")
        snapshot["used"] = now
        _snapshots.move_to_end(token)
    links = await db_manager.aquery(
        """
        SELECT gdis_unit_id, unit_number
        FROM gdis_unit_link
        WHERE unit_id IS NOT NULL
        """
    )
    items = await asyncio.to_thread(_filter_unregistered, snapshot["items"], links)
    return await asyncio.to_thread(_slice, snapshot, token, items, page, page_size, q)
