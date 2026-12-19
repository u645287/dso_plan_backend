from typing import Any, Optional


def ok(data: Any = None, message: str = "操作成功") -> dict:
    return {"success": True, "message": message, "data": data, "error_code": None}


def fail(message: str, error_code: Optional[str] = None, data: Any = None) -> dict:
    return {"success": False, "message": message, "data": data, "error_code": error_code}


class ApiError(Exception):
    def __init__(
        self,
        status_code: int,
        message: str,
        error_code: Optional[str] = None,
        data: Any = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.error_code = error_code
        self.data = data
