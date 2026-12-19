from typing import Any, Optional

from database.manager import db_manager


def write_audit(
    actor: str,
    action: str,
    *,
    target: Optional[str] = None,
    detail: Optional[dict[str, Any]] = None,
    ip: Optional[str] = None,
) -> None:
    db_manager.execute(
        """
        INSERT INTO audit_logs (actor, action, target, detail, ip)
        VALUES (:actor, :action, :target, :detail, :ip)
        """,
        {
            "actor": actor,
            "action": action,
            "target": target,
            "detail": detail or {},
            "ip": ip,
        },
    )


async def awrite_audit(
    actor: str,
    action: str,
    *,
    target: Optional[str] = None,
    detail: Optional[dict[str, Any]] = None,
    ip: Optional[str] = None,
) -> None:
    await db_manager.aexecute(
        """
        INSERT INTO audit_logs (actor, action, target, detail, ip)
        VALUES (:actor, :action, :target, :detail, :ip)
        """,
        {
            "actor": actor,
            "action": action,
            "target": target,
            "detail": detail or {},
            "ip": ip,
        },
    )
