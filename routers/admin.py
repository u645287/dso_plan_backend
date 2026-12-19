import re

from fastapi import APIRouter, Depends, Request

from api_response import ApiError, ok
from config import get_settings
from dependencies.auth import require_permission
from repository import admin_rbac
from repository import admin_users
from repository import api_keys as api_key_repo
from repository import audit as audit_repo
from schemas.admin_schemas import (
    CreateApiKeyRequest,
    CreatePermissionRequest,
    CreateRoleRequest,
    CreateUserRequest,
    UpdatePermissionRequest,
    UpdateRolePermissionsRequest,
    UpdateRoleRequest,
    UpdateUserRequest,
)

settings = get_settings()
router = APIRouter(prefix=settings.API_PREFIX, tags=["系統管理"])

_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9._-]{2,64}$")
_ROLE_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
_PERM_RE = re.compile(r"^[a-z][a-z0-9._-]{1,63}$")

_ERRORS = {
    "ROLE_NOT_FOUND": (400, "角色不存在", "ROLE_NOT_FOUND"),
    "ROLE_EXISTS": (400, "角色代碼或名稱已存在", "ROLE_EXISTS"),
    "ROLE_IN_USE": (400, "仍有帳號使用此角色，無法刪除", "ROLE_IN_USE"),
    "SYSTEM_ROLE": (400, "系統保留角色不可刪除", "SYSTEM_ROLE"),
    "ADMIN_PERM_REQUIRED": (400, "系統管理員角色必須保留帳號與 API KEY 權限", "ADMIN_PERM_REQUIRED"),
    "PERMISSION_NOT_FOUND": (400, "權限不存在", "PERMISSION_NOT_FOUND"),
    "PERMISSION_EXISTS": (400, "權限代碼已存在", "PERMISSION_EXISTS"),
    "PERMISSION_IN_USE": (400, "選單仍使用此權限，無法刪除", "PERMISSION_IN_USE"),
    "SYSTEM_PERMISSION": (400, "系統保留權限不可刪除", "SYSTEM_PERMISSION"),
    "USER_NOT_FOUND": (404, "帳號不存在", "USER_NOT_FOUND"),
    "ACCOUNT_EXISTS": (400, "帳號已存在", "ACCOUNT_EXISTS"),
    "LAST_ADMIN": (400, "至少要保留一位可管理帳號的使用者", "LAST_ADMIN"),
    "SELF_DENIED": (400, "不可刪除或停用目前登入的帳號", "SELF_DENIED"),
}


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _raise(exc: ValueError) -> None:
    status, message, code = _ERRORS.get(str(exc), (400, "操作失敗", str(exc)))
    raise ApiError(status, message, code) from exc


def _require_text(value: str, message: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ApiError(400, message, "INVALID_INPUT")
    return text


@router.get("/admin/roles")
async def list_roles(current_user: dict = Depends(require_permission("admin.users"))):
    return ok(await admin_rbac.alist_roles())


@router.post("/admin/roles")
async def create_role(
    body: CreateRoleRequest,
    request: Request,
    current_user: dict = Depends(require_permission("admin.users")),
):
    role_code = _require_text(body.role_code, "請填寫角色代碼")
    role_name = _require_text(body.role_name, "請填寫角色名稱")
    if not _ROLE_RE.match(role_code):
        raise ApiError(400, "角色代碼只能用小寫英文、數字、底線或連字號", "INVALID_ROLE")
    try:
        row = await admin_rbac.acreate_role(role_code, role_name, body.description.strip())
    except ValueError as exc:
        _raise(exc)
    await audit_repo.awrite_audit(
        current_user["account"], "role_create", target=role_code, ip=_ip(request)
    )
    return ok(row, "角色已建立")


@router.get("/admin/roles/{role_id}")
async def get_role(role_id: str, current_user: dict = Depends(require_permission("admin.users"))):
    row = await admin_rbac.aget_role(role_id)
    if not row:
        raise ApiError(404, "角色不存在", "ROLE_NOT_FOUND")
    return ok(row)


@router.patch("/admin/roles/{role_id}")
async def update_role(
    role_id: str,
    body: UpdateRoleRequest,
    request: Request,
    current_user: dict = Depends(require_permission("admin.users")),
):
    role_name = body.role_name.strip() if body.role_name is not None else None
    if body.role_name is not None and not role_name:
        raise ApiError(400, "請填寫角色名稱", "INVALID_INPUT")
    try:
        row = await admin_rbac.aupdate_role(
            role_id,
            role_name=role_name,
            description=body.description.strip() if body.description is not None else None,
        )
    except ValueError as exc:
        _raise(exc)
    await audit_repo.awrite_audit(
        current_user["account"], "role_update", target=role_id, ip=_ip(request)
    )
    return ok(row, "角色已更新")


@router.put("/admin/roles/{role_id}/permissions")
async def update_role_permissions(
    role_id: str,
    body: UpdateRolePermissionsRequest,
    request: Request,
    current_user: dict = Depends(require_permission("admin.users")),
):
    try:
        row = await admin_rbac.aupdate_role_permissions(role_id, body.permissions)
    except ValueError as exc:
        _raise(exc)
    await audit_repo.awrite_audit(
        current_user["account"],
        "role_permissions_update",
        target=role_id,
        detail={"permissions": body.permissions},
        ip=_ip(request),
    )
    return ok(row, "角色權限已更新")


@router.delete("/admin/roles/{role_id}")
async def delete_role(
    role_id: str,
    request: Request,
    current_user: dict = Depends(require_permission("admin.users")),
):
    try:
        await admin_rbac.adelete_role(role_id)
    except ValueError as exc:
        _raise(exc)
    await audit_repo.awrite_audit(
        current_user["account"], "role_delete", target=role_id, ip=_ip(request)
    )
    return ok(message="角色已刪除")


@router.get("/admin/permissions")
async def list_permissions(current_user: dict = Depends(require_permission("admin.users"))):
    return ok(await admin_rbac.alist_permissions())


@router.post("/admin/permissions")
async def create_permission(
    body: CreatePermissionRequest,
    request: Request,
    current_user: dict = Depends(require_permission("admin.users")),
):
    permission_name = _require_text(body.permission_name, "請填寫權限代碼")
    display_name = _require_text(body.display_name, "請填寫權限名稱")
    if not _PERM_RE.match(permission_name):
        raise ApiError(400, "權限代碼只能用小寫英文、數字、點、底線或連字號", "INVALID_PERMISSION")
    try:
        row = await admin_rbac.acreate_permission(
            permission_name, display_name, body.description.strip()
        )
    except ValueError as exc:
        _raise(exc)
    await audit_repo.awrite_audit(
        current_user["account"], "permission_create", target=permission_name, ip=_ip(request)
    )
    return ok(row, "權限已建立")


@router.patch("/admin/permissions/{permission_id}")
async def update_permission(
    permission_id: str,
    body: UpdatePermissionRequest,
    request: Request,
    current_user: dict = Depends(require_permission("admin.users")),
):
    display_name = body.display_name.strip() if body.display_name is not None else None
    if body.display_name is not None and not display_name:
        raise ApiError(400, "請填寫權限名稱", "INVALID_INPUT")
    try:
        row = await admin_rbac.aupdate_permission(
            permission_id,
            display_name=display_name,
            description=body.description.strip() if body.description is not None else None,
        )
    except ValueError as exc:
        _raise(exc)
    await audit_repo.awrite_audit(
        current_user["account"], "permission_update", target=permission_id, ip=_ip(request)
    )
    return ok(row, "權限已更新")


@router.delete("/admin/permissions/{permission_id}")
async def delete_permission(
    permission_id: str,
    request: Request,
    current_user: dict = Depends(require_permission("admin.users")),
):
    try:
        await admin_rbac.adelete_permission(permission_id)
    except ValueError as exc:
        _raise(exc)
    await audit_repo.awrite_audit(
        current_user["account"], "permission_delete", target=permission_id, ip=_ip(request)
    )
    return ok(message="權限已刪除")


@router.get("/admin/users")
async def list_users(current_user: dict = Depends(require_permission("admin.users"))):
    return ok(await admin_users.alist_users())


@router.post("/admin/users")
async def create_user(
    body: CreateUserRequest,
    request: Request,
    current_user: dict = Depends(require_permission("admin.users")),
):
    account = _require_text(body.account, "請填寫帳號")
    user_name = _require_text(body.user_name, "請填寫姓名")
    if not _ACCOUNT_RE.match(account):
        raise ApiError(400, "帳號只能用英文、數字、點、底線或連字號", "INVALID_ACCOUNT")
    if len(body.password) < 8:
        raise ApiError(400, "密碼至少 8 碼", "PASSWORD_TOO_SHORT")
    try:
        row = await admin_users.acreate_user(account, user_name, body.password, body.role_code)
    except ValueError as exc:
        _raise(exc)
    await audit_repo.awrite_audit(
        current_user["account"],
        "user_create",
        target=account,
        detail={"role_code": body.role_code},
        ip=_ip(request),
    )
    return ok(row, "帳號已建立")


@router.patch("/admin/users/{user_id}")
async def update_user(
    user_id: str,
    body: UpdateUserRequest,
    request: Request,
    current_user: dict = Depends(require_permission("admin.users")),
):
    if body.password is not None and len(body.password) < 8:
        raise ApiError(400, "密碼至少 8 碼", "PASSWORD_TOO_SHORT")
    if body.is_active is False and str(current_user.get("user_id")) == user_id:
        raise ApiError(400, "不可停用目前登入的帳號", "SELF_DENIED")
    if body.user_name is not None and not body.user_name.strip():
        raise ApiError(400, "請填寫姓名", "INVALID_INPUT")
    try:
        await admin_users.aupdate_user(
            user_id,
            user_name=body.user_name.strip() if body.user_name is not None else None,
            role_code=body.role_code,
            is_active=body.is_active,
            password=body.password,
        )
    except ValueError as exc:
        _raise(exc)
    await audit_repo.awrite_audit(
        current_user["account"],
        "user_update",
        target=user_id,
        detail=body.model_dump(exclude_none=True, exclude={"password"}),
        ip=_ip(request),
    )
    return ok(message="帳號已更新")


@router.delete("/admin/users/{user_id}")
async def delete_user(
    user_id: str,
    request: Request,
    current_user: dict = Depends(require_permission("admin.users")),
):
    if str(current_user.get("user_id")) == user_id:
        raise ApiError(400, "不可刪除目前登入的帳號", "SELF_DENIED")
    try:
        await admin_users.adelete_user(user_id)
    except ValueError as exc:
        _raise(exc)
    await audit_repo.awrite_audit(
        current_user["account"], "user_delete", target=user_id, ip=_ip(request)
    )
    return ok(message="帳號已刪除")


@router.get("/admin/api-keys")
async def list_api_keys(current_user: dict = Depends(require_permission("admin.api_keys"))):
    return ok(await api_key_repo.alist_keys())


@router.get("/admin/api-keys/scopes")
async def list_api_key_scopes(current_user: dict = Depends(require_permission("admin.api_keys"))):
    return ok(api_key_repo.list_scope_catalog())


@router.post("/admin/api-keys")
async def create_api_key(
    body: CreateApiKeyRequest,
    request: Request,
    current_user: dict = Depends(require_permission("admin.api_keys")),
):
    try:
        row = await api_key_repo.acreate_key(
            body.name.strip(),
            body.scopes,
            current_user.get("user_id"),
            body.allowed_ips,
        )
    except ValueError as exc:
        code = str(exc)
        messages = {
            "NAME_REQUIRED": "請填寫名稱",
            "SCOPE_REQUIRED": "請至少選擇一個 SCOPE",
            "INVALID_SCOPE": "SCOPE 無效",
        }
        raise ApiError(400, messages.get(code, "建立失敗"), code) from exc
    await audit_repo.awrite_audit(
        current_user["account"],
        "api_key_create",
        target=row.get("key_prefix"),
        ip=_ip(request),
    )
    return ok(row, "API KEY 已建立，明文只顯示一次")


@router.post("/admin/api-keys/{api_key_id}/revoke")
async def revoke_api_key(
    api_key_id: str,
    request: Request,
    current_user: dict = Depends(require_permission("admin.api_keys")),
):
    await api_key_repo.arevoke_key(api_key_id)
    await audit_repo.awrite_audit(
        current_user["account"],
        "api_key_revoke",
        target=api_key_id,
        ip=_ip(request),
    )
    return ok(message="API KEY 已撤銷")
