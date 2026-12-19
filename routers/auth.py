from fastapi import APIRouter, Depends, Request, Response

from api_response import ApiError, ok
from config import get_settings
from dependencies.auth import get_current_user
from repository import audit as audit_repo
from repository import auth as auth_repo
from schemas.auth_schemas import ChangePasswordRequest, LoginRequest
from security import TokenError, create_access_token, create_refresh_token, decode_token

settings = get_settings()
router = APIRouter(prefix=settings.API_PREFIX, tags=["認證"])


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _set_refresh_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=settings.COOKIE_REFRESH_NAME,
        value=token,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite=settings.COOKIE_SAMESITE,
        path=settings.COOKIE_PATH,
        max_age=settings.REFRESH_TOKEN_TTL_HOURS * 3600,
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(settings.COOKIE_REFRESH_NAME, path=settings.COOKIE_PATH)


@router.post("/auth/login")
async def login(body: LoginRequest, request: Request, response: Response):
    try:
        profile = await auth_repo.alogin(body.account.strip(), body.password)
    except ValueError as exc:
        code = str(exc)
        await audit_repo.awrite_audit(
            body.account.strip() or "-",
            "login_failed",
            detail={"error_code": code},
            ip=_client_ip(request),
        )
        if code == "ACCOUNT_LOCKED":
            raise ApiError(423, "帳號已鎖定，請稍後再試", code) from exc
        raise ApiError(401, "帳號或密碼錯誤", "INVALID_CREDENTIALS") from exc

    access = create_access_token(profile["account"], extra={"role": profile["role_code"]})
    refresh, jti = create_refresh_token(profile["account"])
    await auth_repo.astore_refresh(profile["user_id"], jti, refresh)
    _set_refresh_cookie(response, refresh)
    await audit_repo.awrite_audit(profile["account"], "login_success", ip=_client_ip(request))
    return ok({"access_token": access, "token_type": "bearer", "user": profile}, "登入成功")


@router.post("/auth/refresh")
async def refresh(request: Request, response: Response):
    raw = request.cookies.get(settings.COOKIE_REFRESH_NAME)
    if not raw:
        raise ApiError(401, "缺少 refresh token", "MISSING_TOKEN")
    try:
        payload = decode_token(raw, expected_type="refresh")
    except TokenError as exc:
        _clear_refresh_cookie(response)
        raise ApiError(401, "refresh token 無效", str(exc)) from exc
    profile = await auth_repo.aconsume_refresh(payload.get("jti") or "", raw)
    if not profile:
        _clear_refresh_cookie(response)
        raise ApiError(401, "refresh token 無效", "TOKEN_INVALID")
    access = create_access_token(profile["account"], extra={"role": profile["role_code"]})
    new_refresh, jti = create_refresh_token(profile["account"])
    await auth_repo.astore_refresh(profile["user_id"], jti, new_refresh)
    _set_refresh_cookie(response, new_refresh)
    return ok({"access_token": access, "token_type": "bearer", "user": profile})


@router.post("/auth/logout")
async def logout(request: Request, response: Response):
    raw = request.cookies.get(settings.COOKIE_REFRESH_NAME)
    if raw:
        try:
            payload = decode_token(raw, expected_type="refresh")
            await auth_repo.arevoke_refresh(payload.get("jti") or "")
            await audit_repo.awrite_audit(payload.get("sub") or "-", "logout", ip=_client_ip(request))
        except TokenError:
            pass
    _clear_refresh_cookie(response)
    return ok(message="已登出")


@router.get("/auth/me")
async def me(current_user: dict = Depends(get_current_user)):
    return ok(current_user)


@router.post("/auth/change-password")
async def change_password(
    body: ChangePasswordRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    try:
        await auth_repo.achange_password(
            current_user["account"], body.old_password, body.new_password
        )
    except ValueError as exc:
        code = str(exc)
        if code == "PASSWORD_TOO_SHORT":
            raise ApiError(400, "新密碼至少 8 碼", code) from exc
        raise ApiError(400, "舊密碼不正確", "INVALID_CREDENTIALS") from exc
    await audit_repo.awrite_audit(
        current_user["account"], "change_password", ip=_client_ip(request)
    )
    profile = await auth_repo.aget_me(current_user["account"])
    return ok(profile, "密碼已更新")
