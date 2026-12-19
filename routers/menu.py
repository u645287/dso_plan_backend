from fastapi import APIRouter, Depends

from api_response import ok
from config import get_settings
from dependencies.auth import get_current_user
from repository import menu as menu_repo

settings = get_settings()
router = APIRouter(prefix=settings.API_PREFIX, tags=["選單"])


@router.get("/menu")
async def list_menu(current_user: dict = Depends(get_current_user)):
    rows = await menu_repo.alist_menus_for_permissions(
        current_user.get("permissions") or [],
        current_user.get("role_code") or "",
    )
    return ok(rows)
