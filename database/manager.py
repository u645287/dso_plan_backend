"""資料庫存取層：SQLAlchemy Engine + psycopg3 raw SQL。"""
from __future__ import annotations

import re
import uuid
import asyncio
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import Any, List, Optional, Sequence, Union

from psycopg.types.json import Jsonb
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine, Result
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from config import get_settings

settings = get_settings()

_CAST_BIND = re.compile(r":([A-Za-z_][A-Za-z0-9_]*)::([A-Za-z_][A-Za-z0-9_]*)")
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_ENGINE_KW = dict(
    pool_recycle=3600,
    pool_pre_ping=True,
    connect_args={"options": "-c timezone=Asia/Taipei"},
)


def _safe_ident(name: str) -> str:
    if not _IDENT.match(name):
        raise ValueError(f"不安全的 SQL 識別名：{name!r}")
    return name


_shared_async_tx: ContextVar[Optional["_ATx"]] = ContextVar("shared_async_tx", default=None)


class DatabaseManager:
    def __init__(self):
        self.engine: Engine = create_engine(
            settings.db_url,
            pool_size=max(int(settings.DB_POOL_MAX or 1), 1),
            max_overflow=max(int(settings.DB_POOL_OVERFLOW or 0), 0),
            pool_timeout=max(settings.DB_POOL_TIMEOUT_SEC, 1),
            **_ENGINE_KW,
        )
        self._async_engine: Optional[AsyncEngine] = None

    @staticmethod
    def _adapt_params(params: Optional[dict]) -> dict:
        if not params:
            return {}
        out: dict[str, Any] = {}
        for key, value in params.items():
            if isinstance(value, (dict, list)):
                out[key] = Jsonb(value)
            else:
                out[key] = value
        return out

    @staticmethod
    def _normalize_cell(value: Any) -> Any:
        if isinstance(value, uuid.UUID):
            return str(value)
        if isinstance(value, memoryview):
            return bytes(value)
        return value

    @classmethod
    def _rows_from_result(cls, result: Result) -> List[dict]:
        rows: List[dict] = []
        for mapping in result.mappings():
            rows.append({k: cls._normalize_cell(v) for k, v in mapping.items()})
        return rows

    @staticmethod
    def _stmt(sql: str):
        return text(_CAST_BIND.sub(r"CAST(:\1 AS \2)", sql))

    def query(self, sql: str, params: Optional[dict] = None) -> List[dict]:
        with self.engine.connect() as conn:
            result = conn.execute(self._stmt(sql), self._adapt_params(params))
            return self._rows_from_result(result)

    def execute(self, sql: str, params: Optional[Union[dict, List[dict]]] = None) -> int:
        with self.engine.connect() as conn:
            affected = 0
            stmt = self._stmt(sql)
            if params is None:
                result = conn.execute(stmt)
                rc = result.rowcount
                if rc and rc > 0:
                    affected = rc
            else:
                batch = [params] if isinstance(params, dict) else params
                for row in batch:
                    result = conn.execute(stmt, self._adapt_params(row))
                    rc = result.rowcount
                    if rc and rc > 0:
                        affected += rc
            conn.commit()
            return affected

    def execute_returning(self, sql: str, params: Optional[dict] = None) -> Optional[dict]:
        with self.engine.connect() as conn:
            result = conn.execute(self._stmt(sql), self._adapt_params(params))
            rows = self._rows_from_result(result)
            conn.commit()
            return rows[0] if rows else None

    @contextmanager
    def transaction(self):
        with self.engine.connect() as conn:
            tx = _Tx(self, conn)
            try:
                yield tx
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def ping(self) -> bool:
        try:
            self.query("SELECT 1 AS ok")
            return True
        except Exception:
            return False

    def _ensure_async_engine(self) -> AsyncEngine:
        if self._async_engine is None:
            self._async_engine = create_async_engine(
                settings.db_url,
                pool_size=max(int(settings.DB_ASYNC_POOL_MAX or 1), 1),
                max_overflow=max(int(settings.DB_ASYNC_POOL_OVERFLOW or 0), 0),
                pool_timeout=max(settings.DB_POOL_TIMEOUT_SEC, 1),
                **_ENGINE_KW,
            )
        return self._async_engine

    async def aquery(self, sql: str, params: Optional[dict] = None) -> List[dict]:
        shared = _shared_async_tx.get()
        if shared is not None:
            return await shared.query(sql, params)
        engine = self._ensure_async_engine()
        async with engine.connect() as conn:
            result = await conn.execute(self._stmt(sql), self._adapt_params(params))
            return self._rows_from_result(result)

    async def aexecute(self, sql: str, params: Optional[Union[dict, List[dict]]] = None) -> int:
        engine = self._ensure_async_engine()
        async with engine.connect() as conn:
            affected = 0
            stmt = self._stmt(sql)
            if params is None:
                result = await conn.execute(stmt)
                rc = result.rowcount
                if rc and rc > 0:
                    affected = rc
            else:
                batch = [params] if isinstance(params, dict) else params
                for row in batch:
                    result = await conn.execute(stmt, self._adapt_params(row))
                    rc = result.rowcount
                    if rc and rc > 0:
                        affected += rc
            await conn.commit()
            return affected

    async def aexecute_returning(self, sql: str, params: Optional[dict] = None) -> Optional[dict]:
        engine = self._ensure_async_engine()
        async with engine.connect() as conn:
            result = await conn.execute(self._stmt(sql), self._adapt_params(params))
            rows = self._rows_from_result(result)
            await conn.commit()
            return rows[0] if rows else None

    @asynccontextmanager
    async def atransaction(self):
        shared = _shared_async_tx.get()
        if shared is not None:
            yield shared
            return
        engine = self._ensure_async_engine()
        async with engine.connect() as conn:
            tx = _ATx(self, conn)
            try:
                yield tx
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise

    @asynccontextmanager
    async def ashared_transaction(self):
        """讓多個既有的讀寫函式共用同一個交易，任一步失敗就全部回復。"""
        async with self.atransaction() as tx:
            token = _shared_async_tx.set(tx)
            try:
                yield tx
            finally:
                _shared_async_tx.reset(token)

    async def aquery_readonly(self, sql: str, timeout_ms: int = 5000) -> List[dict]:
        """在唯讀交易中執行已通過守衛的查詢。timeout_ms 只接受正整數。"""
        timeout = max(int(timeout_ms), 1)
        engine = self._ensure_async_engine()
        async with engine.connect() as conn:
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            await conn.execute(text(f"SET LOCAL statement_timeout = {timeout}"))
            result = await conn.execute(self._stmt(sql))
            rows = self._rows_from_result(result)
            await conn.rollback()
            return rows

    async def aping(self) -> bool:
        try:
            await self.aquery("SELECT 1 AS ok")
            return True
        except Exception:
            return False

    async def awarm(self, n: int = 2) -> None:
        count = max(int(n), 1)

        async def _one():
            await self.aquery("SELECT 1 AS ok")

        await asyncio.gather(*[_one() for _ in range(count)])

    def dispose(self, close: bool = False) -> None:
        self.engine.dispose(close=close)

    async def adispose(self) -> None:
        if self._async_engine is not None:
            engine = self._async_engine
            self._async_engine = None
            await engine.dispose()
        self.engine.dispose()


class _Tx:
    def __init__(self, manager: DatabaseManager, conn: Connection):
        self._m = manager
        self._conn = conn

    def query(self, sql: str, params: Optional[dict] = None) -> List[dict]:
        result = self._conn.execute(self._m._stmt(sql), self._m._adapt_params(params))
        return self._m._rows_from_result(result)

    def execute(self, sql: str, params: Optional[dict] = None) -> int:
        stmt = self._m._stmt(sql)
        if params is None:
            result = self._conn.execute(stmt)
        else:
            result = self._conn.execute(stmt, self._m._adapt_params(params))
        rc = result.rowcount
        return rc if rc and rc > 0 else 0

    def execute_returning(self, sql: str, params: Optional[dict] = None) -> Optional[dict]:
        result = self._conn.execute(self._m._stmt(sql), self._m._adapt_params(params))
        rows = self._m._rows_from_result(result)
        return rows[0] if rows else None


class _ATx:
    def __init__(self, manager: DatabaseManager, conn: AsyncConnection):
        self._m = manager
        self._conn = conn

    async def query(self, sql: str, params: Optional[dict] = None) -> List[dict]:
        result = await self._conn.execute(self._m._stmt(sql), self._m._adapt_params(params))
        return self._m._rows_from_result(result)

    async def execute(self, sql: str, params: Optional[dict] = None) -> int:
        stmt = self._m._stmt(sql)
        if params is None:
            result = await self._conn.execute(stmt)
        else:
            result = await self._conn.execute(stmt, self._m._adapt_params(params))
        rc = result.rowcount
        return rc if rc and rc > 0 else 0

    async def execute_many(self, sql: str, rows: list[dict]) -> int:
        if not rows:
            return 0
        result = await self._conn.execute(self._m._stmt(sql), [self._m._adapt_params(row) for row in rows])
        rc = result.rowcount
        return rc if rc and rc > 0 else 0

    async def execute_returning(self, sql: str, params: Optional[dict] = None) -> Optional[dict]:
        result = await self._conn.execute(self._m._stmt(sql), self._m._adapt_params(params))
        rows = self._m._rows_from_result(result)
        return rows[0] if rows else None


db_manager = DatabaseManager()
