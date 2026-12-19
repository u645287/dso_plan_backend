from typing import Optional

from fastapi import Depends, Header, Request

from api_response import ApiError
from config import get_settings
from repository import api_keys as api_key_repo
from repository import auth as auth_repo
from security import TokenError, decode_token

_settings = get_settings()
_APP_ROLE = _settings.app_role
_API_PREFIX = (_settings.API_PREFIX or "/api/v1").rstrip("/")

_MUST_CHANGE_ALLOWPATHS = frozenset(
    {
        f"{_API_PREFIX}/auth/me",
        f"{_API_PREFIX}/auth/change-password",
        f"{_API_PREFIX}/auth/logout",
    }
)


def _client_ip(request: Request) -> str:
    if request.client and request.client.host:
        return request.client.host
    return ""


def _enforce_must_change_password(request: Request, profile: dict) -> None:
    if not profile.get("must_change_password"):
        return
    path = (request.url.path or "").rstrip("/") or "/"
    if path not in _MUST_CHANGE_ALLOWPATHS:
        raise ApiError(403, "請先修改密碼後再使用系統", "MUST_CHANGE_PASSWORD")


def _extract_bearer(authorization: Optional[str]) -> str:
    if not authorization:
        raise ApiError(401, "缺少授權標頭", "MISSING_TOKEN")
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise ApiError(401, "授權標頭格式錯誤", "INVALID_AUTH_HEADER")
    return parts[1].strip()


def _map_api_key_error(code: str) -> ApiError:
    mapping = {
        "API_KEY_INVALID": (401, "API-KEY 無效", "API_KEY_INVALID"),
        "API_KEY_REVOKED": (401, "API-KEY 已撤銷", "API_KEY_REVOKED"),
        "API_KEY_NOT_EFFECTIVE": (401, "API-KEY 尚未生效", "API_KEY_NOT_EFFECTIVE"),
        "API_KEY_EXPIRED": (401, "API-KEY 已過期", "API_KEY_EXPIRED"),
        "API_KEY_IP_DENIED": (403, "來源 IP 不在此 API-KEY 白名單", "API_KEY_IP_DENIED"),
    }
    status, msg, err = mapping.get(code, (401, "API-KEY 驗證失敗", "API_KEY_INVALID"))
    return ApiError(status, msg, err)


if _APP_ROLE == "operator":

    async def get_current_user(
        request: Request,
        x_api_key: Optional[str] = Header(None, alias="X-API-KEY"),
    ) -> dict:
        raw_key = (x_api_key or "").strip()
        if not raw_key:
            raise ApiError(401, "Operator API 須使用 X-API-KEY", "API_KEY_MISSING")
        try:
            return await api_key_repo.aauthenticate_api_key(raw_key, _client_ip(request))
        except ValueError as exc:
            raise _map_api_key_error(str(exc)) from exc

else:

    async def get_current_user(
        request: Request,
        authorization: Optional[str] = Header(None),
    ) -> dict:
        raw_key = (request.headers.get("X-API-KEY") or "").strip()
        if raw_key:
            raise ApiError(401, "網頁 API 不接受 X-API-KEY，請使用 Bearer JWT", "AUTH_METHOD_DENIED")
        token = _extract_bearer(authorization)
        try:
            payload = decode_token(token, expected_type="access")
        except TokenError as exc:
            code = str(exc)
            msg = "登入已過期，請重新整理" if code == "TOKEN_EXPIRED" else "登入憑證無效"
            raise ApiError(401, msg, code) from exc
        account = payload.get("sub")
        if not account:
            raise ApiError(401, "登入憑證無效", "TOKEN_INVALID")
        profile = await auth_repo.aget_me(account)
        if not profile:
            raise ApiError(401, "登入已失效或帳號不可用", "SESSION_INVALID")
        _enforce_must_change_password(request, profile)
        return profile


def require_permission(permission: str):
    def _dep(current_user: dict = Depends(get_current_user)) -> dict:
        perms = current_user.get("permissions") or []
        if permission not in perms:
            raise ApiError(403, f"權限不足：需要 {permission}", "PERMISSION_DENIED")
        return current_user

    return _dep
