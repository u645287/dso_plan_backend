from fastapi import APIRouter, Depends

from api_response import ok
from config import get_settings
from dependencies.auth import get_current_user
from repository import home as repo

settings = get_settings()
router = APIRouter(prefix=settings.API_PREFIX, tags=["首頁"])


@router.get("/home")
async def home(current_user: dict = Depends(get_current_user)):
    perms = set(current_user.get("permissions") or [])
    today = await repo.atoday()
    data: dict = {"today": today.isoformat(), "user_name": current_user.get("user_name")}
    if "data.view" in perms:
        data["data"] = {"status": "planning"}
    if "power.outage.view" in perms:
        data["outage"] = {"years": await repo.aoutage_years()}
    if "power.unit.manage" in perms:
        data["units"] = await repo.aunit_counts(today)
    if perms & {"admin.users", "admin.api_keys"}:
        data["admin"] = await repo.aadmin_counts("admin.users" in perms, "admin.api_keys" in perms)
    return ok(data)
