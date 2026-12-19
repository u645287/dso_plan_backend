from fastapi import APIRouter, Depends

from api_response import ok
from config import get_settings
from dependencies.auth import require_permission

settings = get_settings()
router = APIRouter(prefix=settings.API_PREFIX, tags=["課別"])


@router.get("/data/home")
async def data_home(current_user: dict = Depends(require_permission("data.view"))):
    return ok(
        {
            "section": "data",
            "title": "資料課",
            "summary": "骨架階段：後續承接全台發電電源實際發電資料。",
        }
    )


@router.get("/power/home")
async def power_home(current_user: dict = Depends(require_permission("power.view"))):
    return ok(
        {
            "section": "power",
            "title": "電源課",
            "summary": "骨架階段：後續承接燃料計劃與機組大修排程。",
        }
    )
