"""計劃組後端 API 入口。APP_ROLE=web 只收 JWT；APP_ROLE=operator 只收 X-API-KEY。"""
import asyncio
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, ORJSONResponse

from api_response import ApiError, fail
from config import get_settings
from health_checks import acollect_deps
from logsetting.log_utils import log_error
from routers.admin import router as admin_router
from routers.assistant import router as assistant_router
from routers.auth import router as auth_router
from routers.demo import operator_router as demo_operator_router
from routers.demo import router as demo_router
from routers.home import router as home_router
from routers.menu import router as menu_router
from routers.outage import router as outage_router
from routers.outage_reserve import router as outage_reserve_router
from routers.power_units import router as power_units_router
from routers.sections import router as sections_router

settings = get_settings()
_role = settings.app_role

_WEB_ROUTERS = (
    auth_router,
    home_router,
    assistant_router,
    menu_router,
    admin_router,
    sections_router,
    demo_router,
    power_units_router,
    outage_router,
    outage_reserve_router,
)
_OPERATOR_ROUTERS = (demo_operator_router,)


@asynccontextmanager
async def lifespan(app: FastAPI):
    print(f"=== dso_plan API 啟動（APP_ROLE={_role} port={settings.listen_port}）===")
    from database.manager import db_manager

    await db_manager.awarm(2)
    if _role == "web":
        from repository.reserve_scenario import awarm_inputs

        await awarm_inputs()
        from repository.outage_vcs import awarm_screen

        await awarm_screen()
        from assistant.help import apreheat

        await apreheat()
        from assistant.llm import schedule_warm

        schedule_warm()
    try:
        yield
    finally:
        from assistant.help.embed import aclose as close_embed
        from assistant.llm import aclose as close_llm
        from database.manager import db_manager

        await close_embed()
        await close_llm()
        await db_manager.adispose()
        print(f"=== dso_plan API 關閉（APP_ROLE={_role}）===")


app = FastAPI(
    title="計劃組 Web API" if _role == "web" else "計劃組 Operator API",
    version="0.1.0",
    lifespan=lifespan,
    default_response_class=ORJSONResponse,
)

class _SkipSseGzip:
    def __init__(self, app):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=1000)

    async def __call__(self, scope, receive, send):
        path = scope.get("path") or ""
        if scope.get("type") == "http" and path.endswith("/messages") and scope.get("method") == "POST":
            await self.app(scope, receive, send)
            return
        await self.gzip(scope, receive, send)


app.add_middleware(_SkipSseGzip)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

for _router in _WEB_ROUTERS if _role == "web" else _OPERATOR_ROUTERS:
    app.include_router(_router)


@app.exception_handler(ApiError)
async def api_error_handler(_request: Request, exc: ApiError):
    return JSONResponse(
        status_code=exc.status_code,
        content=fail(exc.message, exc.error_code, exc.data),
    )


def _jsonable_errors(errors: list) -> list:
    out = []
    for err in errors:
        item = dict(err)
        ctx = item.get("ctx")
        if isinstance(ctx, dict):
            item["ctx"] = {k: (str(v) if isinstance(v, Exception) else v) for k, v in ctx.items()}
        out.append(item)
    return out


@app.exception_handler(RequestValidationError)
async def validation_handler(_request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content=fail("請求格式錯誤", "VALIDATION_ERROR", _jsonable_errors(exc.errors())),
    )


@app.exception_handler(Exception)
async def unhandled_handler(_request: Request, exc: Exception):
    log_error(f"unhandled: {exc}")
    return JSONResponse(status_code=500, content=fail("系統錯誤", "INTERNAL_ERROR"))


@app.get("/health")
async def health():
    return {"status": "ok", "role": _role}


@app.get("/health/deps")
async def health_deps():
    payload = await acollect_deps()
    status = 200 if payload["ok"] else 503
    return JSONResponse(status_code=status, content=payload)


if __name__ == "__main__":
    uvicorn.run("app:app", host="0.0.0.0", port=settings.listen_port, reload=False, loop="asyncio")
