from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from config import get_settings
from database.manager import db_manager
from security import hash_password, hash_token, verify_password

settings = get_settings()
_ME_TTL = 20.0
_me_cache: dict[str, tuple[float, dict]] = {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _profile_from_row(row: dict) -> dict[str, Any]:
    perms = row.get("permissions") or []
    if isinstance(perms, str):
        perms = []
    return {
        "user_id": str(row["user_id"]),
        "account": row["account"],
        "user_name": row["user_name"],
        "role_code": row["role_code"],
        "role_name": row["role_name"],
        "permissions": list(perms),
        "must_change_password": bool(row["must_change_password"]),
        "is_active": bool(row["is_active"]),
        "auth_method": "jwt",
    }


_PROFILE_SQL = """
SELECT
    u.user_id,
    u.account,
    u.user_name,
    u.must_change_password,
    u.is_active,
    r.role_code,
    r.role_name,
    COALESCE(
        ARRAY(
            SELECT p.permission_name
            FROM role_permission rp
            JOIN permission p ON p.permission_id = rp.permission_id
            WHERE rp.role_id = r.role_id
            ORDER BY p.permission_name
        ),
        ARRAY[]::varchar[]
    ) AS permissions
FROM "user" u
JOIN role r ON r.role_id = u.role_id
WHERE u.account = :account
"""

_LOGIN_SQL = """
SELECT
    u.user_id,
    u.account,
    u.user_name,
    u.must_change_password,
    u.is_active,
    u.failed_login_count,
    u.locked_until,
    u.password_hash,
    r.role_code,
    r.role_name,
    COALESCE(
        ARRAY(
            SELECT p.permission_name
            FROM role_permission rp
            JOIN permission p ON p.permission_id = rp.permission_id
            WHERE rp.role_id = r.role_id
            ORDER BY p.permission_name
        ),
        ARRAY[]::varchar[]
    ) AS permissions
FROM "user" u
JOIN role r ON r.role_id = u.role_id
WHERE u.account = :account
"""


def invalidate_me(account: Optional[str] = None) -> None:
    if account:
        _me_cache.pop(account, None)
        return
    _me_cache.clear()


async def aget_user_row(account: str) -> Optional[dict]:
    rows = await db_manager.aquery(_LOGIN_SQL, {"account": account})
    return rows[0] if rows else None


async def aget_me(account: str) -> Optional[dict]:
    now = time.monotonic()
    cached = _me_cache.get(account)
    if cached and now - cached[0] < _ME_TTL:
        return dict(cached[1])
    rows = await db_manager.aquery(_PROFILE_SQL, {"account": account})
    row = rows[0] if rows else None
    if not row or not row["is_active"]:
        _me_cache.pop(account, None)
        return None
    profile = _profile_from_row(row)
    _me_cache[account] = (now, profile)
    return dict(profile)


def _lock_active(locked_until) -> bool:
    if not locked_until:
        return False
    if isinstance(locked_until, str):
        locked_until = datetime.fromisoformat(locked_until)
    if locked_until.tzinfo is None:
        locked_until = locked_until.replace(tzinfo=timezone.utc)
    return locked_until > _now()


async def alogin(account: str, password: str) -> dict:
    row = await aget_user_row(account)
    if not row or not row["is_active"]:
        raise ValueError("INVALID_CREDENTIALS")
    if _lock_active(row.get("locked_until")):
        raise ValueError("ACCOUNT_LOCKED")
    if not await asyncio.to_thread(verify_password, password, row["password_hash"]):
        fails = int(row["failed_login_count"] or 0) + 1
        locked_until = None
        if fails >= settings.LOGIN_MAX_FAILURES:
            locked_until = _now() + timedelta(minutes=settings.LOGIN_LOCKOUT_MINUTES)
        await db_manager.aexecute(
            """
            UPDATE "user"
            SET failed_login_count = :fails,
                locked_until = :locked_until,
                updated_at = now()
            WHERE account = :account
            """,
            {"fails": fails, "locked_until": locked_until, "account": account},
        )
        if locked_until:
            raise ValueError("ACCOUNT_LOCKED")
        raise ValueError("INVALID_CREDENTIALS")
    if int(row["failed_login_count"] or 0) or row.get("locked_until"):
        await db_manager.aexecute(
            """
            UPDATE "user"
            SET failed_login_count = 0, locked_until = NULL, updated_at = now()
            WHERE account = :account
            """,
            {"account": account},
        )
    profile = _profile_from_row(row)
    _me_cache[account] = (time.monotonic(), profile)
    return dict(profile)


async def apurge_expired_refresh() -> None:
    await db_manager.aexecute(
        "DELETE FROM refresh_token WHERE expires_at < now() OR (revoked_at IS NOT NULL AND revoked_at < now() - interval '7 days')"
    )


async def astore_refresh(user_id: str, jti: str, raw_token: str) -> None:
    await apurge_expired_refresh()
    expires = _now() + timedelta(hours=settings.REFRESH_TOKEN_TTL_HOURS)
    await db_manager.aexecute(
        """
        INSERT INTO refresh_token (jti, user_id, token_hash, expires_at)
        VALUES (CAST(:jti AS uuid), :user_id, :token_hash, :expires_at)
        """,
        {
            "jti": jti,
            "user_id": user_id,
            "token_hash": hash_token(raw_token),
            "expires_at": expires,
        },
    )


async def aconsume_refresh(jti: str, raw_token: str) -> Optional[dict]:
    rows = await db_manager.aquery(
        """
        SELECT rt.jti, rt.user_id, rt.token_hash, rt.expires_at, rt.revoked_at, u.account
        FROM refresh_token rt
        JOIN "user" u ON u.user_id = rt.user_id
        WHERE rt.jti = CAST(:jti AS uuid)
        """,
        {"jti": jti},
    )
    if not rows:
        return None
    row = rows[0]
    if row.get("revoked_at"):
        return None
    expires = row["expires_at"]
    if isinstance(expires, str):
        expires = datetime.fromisoformat(expires)
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires <= _now():
        return None
    if row["token_hash"] != hash_token(raw_token):
        return None
    await db_manager.aexecute(
        "UPDATE refresh_token SET revoked_at = now() WHERE jti = CAST(:jti AS uuid)",
        {"jti": jti},
    )
    return await aget_me(row["account"])


async def arevoke_refresh(jti: str) -> None:
    await db_manager.aexecute(
        "UPDATE refresh_token SET revoked_at = now() WHERE jti = CAST(:jti AS uuid)",
        {"jti": jti},
    )


async def achange_password(account: str, old_password: str, new_password: str) -> None:
    row = await aget_user_row(account)
    if not row or not await asyncio.to_thread(verify_password, old_password, row["password_hash"]):
        raise ValueError("INVALID_CREDENTIALS")
    if len(new_password) < 8:
        raise ValueError("PASSWORD_TOO_SHORT")
    await db_manager.aexecute(
        """
        UPDATE "user"
        SET password_hash = :pwd,
            must_change_password = false,
            updated_at = now()
        WHERE account = :account
        """,
        {"pwd": await asyncio.to_thread(hash_password, new_password), "account": account},
    )
    invalidate_me(account)
