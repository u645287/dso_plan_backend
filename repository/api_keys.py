from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from database.manager import db_manager
from security import hash_api_key, new_api_key

SCOPE_CATALOG = (
    {
        "scope": "demo.timeseries",
        "display_name": "示範時序",
        "description": "讀寫示範時序資料",
    },
)
ALLOWED_SCOPES = frozenset(item["scope"] for item in SCOPE_CATALOG)
SCOPE_PERMS = {"demo.timeseries": ["demo.timeseries"]}


def list_scope_catalog() -> list[dict]:
    return [dict(item) for item in SCOPE_CATALOG]


def normalize_scopes(scopes: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in scopes:
        scope = str(raw).strip()
        if not scope or scope in seen:
            continue
        seen.add(scope)
        cleaned.append(scope)
    if not cleaned:
        raise ValueError("SCOPE_REQUIRED")
    bad = [scope for scope in cleaned if scope not in ALLOWED_SCOPES]
    if bad:
        raise ValueError("INVALID_SCOPE")
    return cleaned


def scopes_to_permissions(scopes: list[str]) -> list[str]:
    out: list[str] = []
    for scope in scopes:
        out.extend(SCOPE_PERMS.get(scope, []))
    return sorted(set(out))


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return list(value)


def _ip_allowed(client_ip: Optional[str], allowed: list[str]) -> bool:
    if not allowed:
        return True
    if not client_ip:
        return False
    return client_ip in allowed


async def alist_keys() -> list[dict]:
    return await db_manager.aquery(
        """
        SELECT api_key_id, name, key_prefix, scopes, allowed_ips, created_at,
               revoked_at, last_used_at, effective_from, effective_to
        FROM api_key
        ORDER BY created_at DESC
        """
    )


async def acreate_key(
    name: str,
    scopes: list[str],
    created_by: Optional[str],
    allowed_ips: Optional[list[str]] = None,
) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("NAME_REQUIRED")
    scopes = normalize_scopes(scopes)
    raw, prefix = new_api_key()
    row = await db_manager.aexecute_returning(
        """
        INSERT INTO api_key (name, key_prefix, key_hash, scopes, allowed_ips, created_by)
        VALUES (:name, :prefix, :key_hash, :scopes, :allowed_ips, CAST(:created_by AS uuid))
        RETURNING api_key_id, name, key_prefix, scopes, created_at
        """,
        {
            "name": name,
            "prefix": prefix,
            "key_hash": hash_api_key(raw),
            "scopes": scopes,
            "allowed_ips": allowed_ips or [],
            "created_by": created_by,
        },
    )
    assert row is not None
    row["api_key"] = raw
    return row


async def arevoke_key(api_key_id: str) -> None:
    await db_manager.aexecute(
        """
        UPDATE api_key
        SET revoked_at = now()
        WHERE api_key_id = CAST(:id AS uuid) AND revoked_at IS NULL
        """,
        {"id": api_key_id},
    )


async def aauthenticate_api_key(raw_key: str, client_ip: Optional[str]) -> dict:
    rows = await db_manager.aquery(
        """
        SELECT api_key_id, name, key_prefix, scopes, allowed_ips,
               revoked_at, effective_from, effective_to
        FROM api_key
        WHERE key_hash = :key_hash
        """,
        {"key_hash": hash_api_key(raw_key)},
    )
    if not rows:
        raise ValueError("API_KEY_INVALID")
    row = rows[0]
    now = datetime.now(timezone.utc)
    if row.get("revoked_at"):
        raise ValueError("API_KEY_REVOKED")
    effective_from = row.get("effective_from")
    effective_to = row.get("effective_to")
    if effective_from and effective_from > now:
        raise ValueError("API_KEY_NOT_EFFECTIVE")
    if effective_to and effective_to <= now:
        raise ValueError("API_KEY_EXPIRED")
    if not _ip_allowed(client_ip, [str(x) for x in _as_list(row.get("allowed_ips"))]):
        raise ValueError("API_KEY_IP_DENIED")
    scopes = [str(s) for s in _as_list(row.get("scopes"))]
    await db_manager.aexecute(
        "UPDATE api_key SET last_used_at = now() WHERE api_key_id = CAST(:id AS uuid)",
        {"id": str(row["api_key_id"])},
    )
    return {
        "user_id": None,
        "account": f"apikey:{row['key_prefix']}",
        "user_name": row["name"],
        "role_code": "operator",
        "role_name": "Operator",
        "permissions": scopes_to_permissions(scopes),
        "must_change_password": False,
        "auth_method": "api_key",
        "api_key_id": str(row["api_key_id"]),
    }
