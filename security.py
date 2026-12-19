import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHash, VerifyMismatchError

from config import get_settings

settings = get_settings()
_ph = PasswordHasher()


class TokenError(Exception):
    pass


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, stored_hash: Optional[str]) -> bool:
    if not stored_hash:
        return False
    try:
        return _ph.verify(stored_hash, password)
    except (VerifyMismatchError, InvalidHash):
        return False


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def hash_api_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def new_api_key() -> tuple[str, str]:
    raw = "dso_" + secrets.token_urlsafe(32)
    return raw, raw[:12]


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def create_access_token(sub: str, extra: Optional[dict[str, Any]] = None) -> str:
    payload: dict[str, Any] = {
        "sub": sub,
        "type": "access",
        "jti": str(uuid.uuid4()),
        "iat": _now_utc(),
        "exp": _now_utc() + timedelta(minutes=settings.ACCESS_TOKEN_TTL_MIN),
    }
    if extra:
        payload.update(extra)
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALG)


def create_refresh_token(sub: str) -> tuple[str, str]:
    jti = str(uuid.uuid4())
    payload = {
        "sub": sub,
        "type": "refresh",
        "jti": jti,
        "iat": _now_utc(),
        "exp": _now_utc() + timedelta(hours=settings.REFRESH_TOKEN_TTL_HOURS),
    }
    token = jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALG)
    return token, jti


def decode_token(token: str, expected_type: str) -> dict[str, Any]:
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALG])
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("TOKEN_EXPIRED") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenError("TOKEN_INVALID") from exc
    if payload.get("type") != expected_type:
        raise TokenError("TOKEN_INVALID")
    return payload
