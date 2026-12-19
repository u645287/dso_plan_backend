from typing import Optional

from database.manager import db_manager

SYSTEM_ADMIN_PERMS = ("admin.users", "admin.api_keys")


async def alist_roles() -> list[dict]:
    return await db_manager.aquery(
        """
        SELECT r.role_id, r.role_code, r.role_name, r.description, r.is_system,
               COUNT(DISTINCT u.user_id) AS user_count,
               COUNT(DISTINCT rp.permission_id) AS permission_count
        FROM role r
        LEFT JOIN "user" u ON u.role_id = r.role_id
        LEFT JOIN role_permission rp ON rp.role_id = r.role_id
        GROUP BY r.role_id, r.role_code, r.role_name, r.description, r.is_system
        ORDER BY r.is_system DESC, r.role_code
        """
    )


async def aget_role(role_id: str) -> Optional[dict]:
    rows = await db_manager.aquery(
        """
        SELECT r.role_id, r.role_code, r.role_name, r.description, r.is_system,
               COUNT(DISTINCT u.user_id) AS user_count
        FROM role r
        LEFT JOIN "user" u ON u.role_id = r.role_id
        WHERE r.role_id = CAST(:role_id AS uuid)
        GROUP BY r.role_id, r.role_code, r.role_name, r.description, r.is_system
        """,
        {"role_id": role_id},
    )
    if not rows:
        return None
    role = rows[0]
    perms = await db_manager.aquery(
        """
        SELECT p.permission_name
        FROM role_permission rp
        JOIN permission p ON p.permission_id = rp.permission_id
        WHERE rp.role_id = CAST(:role_id AS uuid)
        ORDER BY p.permission_name
        """,
        {"role_id": role_id},
    )
    role["permissions"] = [row["permission_name"] for row in perms]
    role["permission_catalog"] = await alist_permissions()
    return role


async def acreate_role(role_code: str, role_name: str, description: str) -> dict:
    exists = await db_manager.aquery(
        "SELECT 1 AS ok FROM role WHERE role_code = :role_code OR role_name = :role_name",
        {"role_code": role_code, "role_name": role_name},
    )
    if exists:
        raise ValueError("ROLE_EXISTS")
    row = await db_manager.aexecute_returning(
        """
        INSERT INTO role (role_code, role_name, description, is_system)
        VALUES (:role_code, :role_name, :description, false)
        RETURNING role_id
        """,
        {
            "role_code": role_code,
            "role_name": role_name,
            "description": description or None,
        },
    )
    detail = await aget_role(str(row["role_id"]))
    if not detail:
        raise ValueError("ROLE_NOT_FOUND")
    return detail


async def aupdate_role(role_id: str, *, role_name: Optional[str], description: Optional[str]) -> dict:
    current = await aget_role(role_id)
    if not current:
        raise ValueError("ROLE_NOT_FOUND")
    if role_name is not None:
        dup = await db_manager.aquery(
            """
            SELECT 1 AS ok FROM role
            WHERE role_name = :role_name AND role_id <> CAST(:role_id AS uuid)
            """,
            {"role_name": role_name, "role_id": role_id},
        )
        if dup:
            raise ValueError("ROLE_EXISTS")
        await db_manager.aexecute(
            "UPDATE role SET role_name = :role_name WHERE role_id = CAST(:role_id AS uuid)",
            {"role_name": role_name, "role_id": role_id},
        )
    if description is not None:
        await db_manager.aexecute(
            "UPDATE role SET description = :description WHERE role_id = CAST(:role_id AS uuid)",
            {"description": description or None, "role_id": role_id},
        )
    detail = await aget_role(role_id)
    if not detail:
        raise ValueError("ROLE_NOT_FOUND")
    return detail


async def adelete_role(role_id: str) -> None:
    current = await aget_role(role_id)
    if not current:
        raise ValueError("ROLE_NOT_FOUND")
    if current["is_system"]:
        raise ValueError("SYSTEM_ROLE")
    if int(current["user_count"] or 0) > 0:
        raise ValueError("ROLE_IN_USE")
    await db_manager.aexecute(
        "DELETE FROM role WHERE role_id = CAST(:role_id AS uuid)",
        {"role_id": role_id},
    )


async def aupdate_role_permissions(role_id: str, permissions: list[str]) -> dict:
    current = await aget_role(role_id)
    if not current:
        raise ValueError("ROLE_NOT_FOUND")
    wanted = list(dict.fromkeys(permissions))
    if current["role_code"] == "admin":
        for name in SYSTEM_ADMIN_PERMS:
            if name not in wanted:
                raise ValueError("ADMIN_PERM_REQUIRED")
    catalog = await db_manager.aquery("SELECT permission_id, permission_name FROM permission")
    by_name = {row["permission_name"]: row["permission_id"] for row in catalog}
    missing = [name for name in wanted if name not in by_name]
    if missing:
        raise ValueError("PERMISSION_NOT_FOUND")
    async with db_manager.atransaction() as tx:
        await tx.execute(
            "DELETE FROM role_permission WHERE role_id = CAST(:role_id AS uuid)",
            {"role_id": role_id},
        )
        for name in wanted:
            await tx.execute(
                """
                INSERT INTO role_permission (role_id, permission_id)
                VALUES (CAST(:role_id AS uuid), CAST(:permission_id AS uuid))
                """,
                {"role_id": role_id, "permission_id": str(by_name[name])},
            )
    detail = await aget_role(role_id)
    if not detail:
        raise ValueError("ROLE_NOT_FOUND")
    return detail


async def alist_permissions() -> list[dict]:
    return await db_manager.aquery(
        """
        SELECT p.permission_id, p.permission_name, p.display_name, p.description, p.is_system,
               COUNT(rp.role_id) AS role_count
        FROM permission p
        LEFT JOIN role_permission rp ON rp.permission_id = p.permission_id
        GROUP BY p.permission_id, p.permission_name, p.display_name, p.description, p.is_system
        ORDER BY p.permission_name
        """
    )


async def acreate_permission(permission_name: str, display_name: str, description: str) -> dict:
    exists = await db_manager.aquery(
        "SELECT 1 AS ok FROM permission WHERE permission_name = :permission_name",
        {"permission_name": permission_name},
    )
    if exists:
        raise ValueError("PERMISSION_EXISTS")
    row = await db_manager.aexecute_returning(
        """
        INSERT INTO permission (permission_name, display_name, description, is_system)
        VALUES (:permission_name, :display_name, :description, false)
        RETURNING permission_id, permission_name, display_name, description, is_system
        """,
        {
            "permission_name": permission_name,
            "display_name": display_name,
            "description": description or None,
        },
    )
    return row


async def aupdate_permission(
    permission_id: str,
    *,
    display_name: Optional[str],
    description: Optional[str],
) -> dict:
    rows = await db_manager.aquery(
        "SELECT permission_id FROM permission WHERE permission_id = CAST(:permission_id AS uuid)",
        {"permission_id": permission_id},
    )
    if not rows:
        raise ValueError("PERMISSION_NOT_FOUND")
    if display_name is not None:
        await db_manager.aexecute(
            """
            UPDATE permission
            SET display_name = :display_name
            WHERE permission_id = CAST(:permission_id AS uuid)
            """,
            {"display_name": display_name, "permission_id": permission_id},
        )
    if description is not None:
        await db_manager.aexecute(
            """
            UPDATE permission
            SET description = :description
            WHERE permission_id = CAST(:permission_id AS uuid)
            """,
            {"description": description or None, "permission_id": permission_id},
        )
    updated = await db_manager.aquery(
        """
        SELECT permission_id, permission_name, display_name, description, is_system
        FROM permission
        WHERE permission_id = CAST(:permission_id AS uuid)
        """,
        {"permission_id": permission_id},
    )
    return updated[0]


async def adelete_permission(permission_id: str) -> None:
    rows = await db_manager.aquery(
        """
        SELECT permission_name, is_system
        FROM permission
        WHERE permission_id = CAST(:permission_id AS uuid)
        """,
        {"permission_id": permission_id},
    )
    if not rows:
        raise ValueError("PERMISSION_NOT_FOUND")
    if rows[0]["is_system"]:
        raise ValueError("SYSTEM_PERMISSION")
    used = await db_manager.aquery(
        "SELECT 1 AS ok FROM menu WHERE permission_name = :permission_name",
        {"permission_name": rows[0]["permission_name"]},
    )
    if used:
        raise ValueError("PERMISSION_IN_USE")
    await db_manager.aexecute(
        "DELETE FROM permission WHERE permission_id = CAST(:permission_id AS uuid)",
        {"permission_id": permission_id},
    )
