import asyncio
from typing import Optional

from database.manager import db_manager
from repository.auth import invalidate_me
from security import hash_password

_USER_SQL = """
SELECT u.user_id, u.account, u.user_name, u.is_active, u.must_change_password,
       r.role_id, r.role_code, r.role_name, u.created_at
FROM "user" u
JOIN role r ON r.role_id = u.role_id
"""


async def alist_users() -> list[dict]:
    return await db_manager.aquery(_USER_SQL + " ORDER BY u.account")


async def aget_user(user_id: str) -> Optional[dict]:
    rows = await db_manager.aquery(
        _USER_SQL + " WHERE u.user_id = :user_id",
        {"user_id": user_id},
    )
    return rows[0] if rows else None


async def _role_exists(role_code: str) -> bool:
    rows = await db_manager.aquery(
        "SELECT 1 AS ok FROM role WHERE role_code = :role_code",
        {"role_code": role_code},
    )
    return bool(rows)


async def _active_admin_count(exclude_user_id: Optional[str] = None) -> int:
    sql = """
        SELECT COUNT(*) AS n
        FROM "user" u
        JOIN role_permission rp ON rp.role_id = u.role_id
        JOIN permission p ON p.permission_id = rp.permission_id
        WHERE u.is_active = true
          AND p.permission_name = 'admin.users'
    """
    params: dict = {}
    if exclude_user_id:
        sql += " AND u.user_id <> :user_id"
        params["user_id"] = exclude_user_id
    rows = await db_manager.aquery(sql, params)
    return int(rows[0]["n"])


async def _user_has_admin_users(user_id: str) -> bool:
    rows = await db_manager.aquery(
        """
        SELECT 1 AS ok
        FROM "user" u
        JOIN role_permission rp ON rp.role_id = u.role_id
        JOIN permission p ON p.permission_id = rp.permission_id
        WHERE u.user_id = :user_id
          AND u.is_active = true
          AND p.permission_name = 'admin.users'
        """,
        {"user_id": user_id},
    )
    return bool(rows)


async def _assert_keeps_admin(user_id: str) -> None:
    if await _user_has_admin_users(user_id) and await _active_admin_count(user_id) < 1:
        raise ValueError("LAST_ADMIN")


async def acreate_user(account: str, user_name: str, password: str, role_code: str) -> dict:
    if not await _role_exists(role_code):
        raise ValueError("ROLE_NOT_FOUND")
    exists = await db_manager.aquery(
        'SELECT 1 AS ok FROM "user" WHERE account = :account',
        {"account": account},
    )
    if exists:
        raise ValueError("ACCOUNT_EXISTS")
    row = await db_manager.aexecute_returning(
        """
        INSERT INTO "user" (account, user_name, password_hash, role_id, must_change_password)
        SELECT :account, :user_name, :pwd, r.role_id, true
        FROM role r
        WHERE r.role_code = :role_code
        RETURNING user_id, account, user_name
        """,
        {
            "account": account,
            "user_name": user_name,
            "pwd": await asyncio.to_thread(hash_password, password),
            "role_code": role_code,
        },
    )
    if not row:
        raise ValueError("ROLE_NOT_FOUND")
    return row


async def aupdate_user(
    user_id: str,
    *,
    user_name: Optional[str] = None,
    role_code: Optional[str] = None,
    is_active: Optional[bool] = None,
    password: Optional[str] = None,
) -> None:
    current = await aget_user(user_id)
    if not current:
        raise ValueError("USER_NOT_FOUND")
    if role_code is not None and not await _role_exists(role_code):
        raise ValueError("ROLE_NOT_FOUND")
    next_active = current["is_active"] if is_active is None else is_active
    next_role = current["role_code"] if role_code is None else role_code
    will_be_admin = False
    if next_active:
        rows = await db_manager.aquery(
            """
            SELECT 1 AS ok
            FROM role r
            JOIN role_permission rp ON rp.role_id = r.role_id
            JOIN permission p ON p.permission_id = rp.permission_id
            WHERE r.role_code = :role_code AND p.permission_name = 'admin.users'
            """,
            {"role_code": next_role},
        )
        will_be_admin = bool(rows)
    if await _user_has_admin_users(user_id) and not will_be_admin:
        await _assert_keeps_admin(user_id)
    if user_name is not None:
        await db_manager.aexecute(
            'UPDATE "user" SET user_name = :user_name, updated_at = now() WHERE user_id = :user_id',
            {"user_name": user_name, "user_id": user_id},
        )
    if role_code is not None:
        await db_manager.aexecute(
            """
            UPDATE "user" u
            SET role_id = r.role_id, updated_at = now()
            FROM role r
            WHERE u.user_id = :user_id AND r.role_code = :role_code
            """,
            {"user_id": user_id, "role_code": role_code},
        )
    if is_active is not None:
        await db_manager.aexecute(
            'UPDATE "user" SET is_active = :is_active, updated_at = now() WHERE user_id = :user_id',
            {"is_active": is_active, "user_id": user_id},
        )
    if password:
        await db_manager.aexecute(
            """
            UPDATE "user"
            SET password_hash = :pwd, must_change_password = true, updated_at = now()
            WHERE user_id = :user_id
            """,
            {"pwd": await asyncio.to_thread(hash_password, password), "user_id": user_id},
        )
    invalidate_me(current["account"])


async def adelete_user(user_id: str) -> None:
    current = await aget_user(user_id)
    if not current:
        raise ValueError("USER_NOT_FOUND")
    await _assert_keeps_admin(user_id)
    await db_manager.aexecute(
        'DELETE FROM "user" WHERE user_id = :user_id',
        {"user_id": user_id},
    )
    invalidate_me(current["account"])
