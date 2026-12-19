from schemas.base import StrictModel


class LoginRequest(StrictModel):
    account: str
    password: str


class ChangePasswordRequest(StrictModel):
    old_password: str
    new_password: str
