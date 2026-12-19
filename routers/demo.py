from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query

from api_response import ok
from config import get_settings
from dependencies.auth import require_permission
from repository import demo_timeseries
from schemas.demo_schemas import DemoSampleIn

settings = get_settings()
router = APIRouter(prefix=settings.API_PREFIX, tags=["示範時序"])
operator_router = APIRouter(prefix=settings.API_PREFIX, tags=["示範時序"])


async def _write(body: DemoSampleIn):
    ts = body.ts or datetime.now(timezone.utc)
    row = await demo_timeseries.ainsert_sample(ts, body.source, body.metric, body.value)
    return ok(row, "已寫入示範時序")


async def _read(limit: int, source: str | None):
    rows = await demo_timeseries.alist_samples(limit=limit, source=source)
    return ok(rows)


@router.post("/demo/timeseries")
async def web_write(
    body: DemoSampleIn,
    current_user: dict = Depends(require_permission("demo.timeseries")),
):
    return await _write(body)


@router.get("/demo/timeseries")
async def web_read(
    limit: int = Query(50, ge=1, le=500),
    source: str | None = None,
    current_user: dict = Depends(require_permission("demo.timeseries")),
):
    return await _read(limit, source)


@operator_router.post("/demo/timeseries")
async def operator_write(
    body: DemoSampleIn,
    current_user: dict = Depends(require_permission("demo.timeseries")),
):
    return await _write(body)


@operator_router.get("/demo/timeseries")
async def operator_read(
    limit: int = Query(50, ge=1, le=500),
    source: str | None = None,
    current_user: dict = Depends(require_permission("demo.timeseries")),
):
    return await _read(limit, source)
