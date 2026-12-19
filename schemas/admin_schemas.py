from typing import Optional

from schemas.base import StrictModel


class CreateUserRequest(StrictModel):
    account: str
    user_name: str
    password: str
    role_code: str


class UpdateUserRequest(StrictModel):
    user_name: Optional[str] = None
    role_code: Optional[str] = None
    is_active: Optional[bool] = None
    password: Optional[str] = None


class CreateRoleRequest(StrictModel):
    role_code: str
    role_name: str
    description: str = ""


class UpdateRoleRequest(StrictModel):
    role_name: Optional[str] = None
    description: Optional[str] = None


class UpdateRolePermissionsRequest(StrictModel):
    permissions: list[str]


class CreatePermissionRequest(StrictModel):
    permission_name: str
    display_name: str
    description: str = ""


class UpdatePermissionRequest(StrictModel):
    display_name: Optional[str] = None
    description: Optional[str] = None


class CreateApiKeyRequest(StrictModel):
    name: str
    scopes: list[str]
    allowed_ips: list[str] = []
