import os
from functools import lru_cache
from typing import Literal, Optional
from urllib.parse import quote

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings

AppRole = Literal["web", "operator", "worker"]

_ROLE_BUDGETS: dict[str, dict[str, int]] = {
    "web": {
        "DB_POOL_MAX": 5,
        "DB_POOL_OVERFLOW": 5,
        "DB_ASYNC_POOL_MAX": 5,
        "DB_ASYNC_POOL_OVERFLOW": 5,
    },
    "operator": {
        "DB_POOL_MAX": 3,
        "DB_POOL_OVERFLOW": 3,
        "DB_ASYNC_POOL_MAX": 3,
        "DB_ASYNC_POOL_OVERFLOW": 3,
    },
    "worker": {
        "DB_POOL_MAX": 2,
        "DB_POOL_OVERFLOW": 1,
        "DB_ASYNC_POOL_MAX": 1,
        "DB_ASYNC_POOL_OVERFLOW": 0,
    },
}


class Settings(BaseSettings):
    PLAN_HOST: str = "localhost"
    PLAN_PORT: int = 5432
    PLAN_DBNAME: str = "dso_plan"
    PLAN_USER: str
    PLAN_PASSWORD: str

    RABIT_CONN: str = "amqp://guest:guest@localhost:5672//"
    JWT_SECRET: str = "dso-plan-dev-secret-please-override"

    CORS_ORIGINS: str = "http://localhost:3000,http://127.0.0.1:3000"
    COOKIE_SECURE: bool = False
    COOKIE_REFRESH_NAME: str = "dso_plan_refresh_token"
    COOKIE_PATH: str = "/"
    COOKIE_SAMESITE: str = "lax"

    LOG_DIR: str = "logs"
    LOG_FILE_PREFIX: str = "access_"
    LOG_TO_CONSOLE: bool = True
    LOG_LEVEL: str = "INFO"

    APP_ROLE: str = "web"
    API_PORT: Optional[int] = None
    API_PREFIX: str = "/api/v1"

    DB_POOL_MAX: Optional[int] = None
    DB_POOL_OVERFLOW: Optional[int] = None
    DB_ASYNC_POOL_MAX: Optional[int] = None
    DB_ASYNC_POOL_OVERFLOW: Optional[int] = None
    DB_POOL_TIMEOUT_SEC: int = 15

    JWT_ALG: str = "HS256"
    ACCESS_TOKEN_TTL_MIN: int = 30
    REFRESH_TOKEN_TTL_HOURS: int = 24

    LOGIN_MAX_FAILURES: int = 3
    LOGIN_LOCKOUT_MINUTES: int = 15
    CRON_JOBS_RELOAD_SEC: int = 30

    OLLAMA_BASE_URL: str = "http://127.0.0.1:11434"
    OLLAMA_MODEL: str = "gemma4:12b"
    OLLAMA_NUM_CTX: int = 16384
    OLLAMA_KEEP_ALIVE: str = "30m"
    OLLAMA_THINK: bool = False
    OLLAMA_EMBED_MODEL: str = "nomic-embed-text"
    ASSISTANT_ENABLED: bool = True
    ASSISTANT_SQL_TIMEOUT_MS: int = 5000
    ASSISTANT_MAX_TOOL_ROUNDS: int = 4
    ASSISTANT_MAX_ROWS: int = 50
    ASSISTANT_HISTORY_TURNS: int = 6
    ASSISTANT_TIMEOUT_SEC: int = 120
    ASSISTANT_CONCURRENCY: int = 1
    ASSISTANT_RETENTION_DAYS: int = 180

    GDIS_HOST: str = ""
    GDIS_PORT: int = 1433
    GDIS_DB: str = ""
    GDIS_USER: str = ""
    GDIS_PASSWORD: str = ""
    GDIS_UNIT_TABLE: str = "T_Units"
    GDIS_COL_UNIT_ID: str = "UnitID"
    GDIS_COL_UNIT_NUMBER: str = "UnitNumber"
    GDIS_COL_UNIT_NAME: str = "UnitName"
    GDIS_COL_STATUS: str = "UnitStatus"

    @field_validator("APP_ROLE", mode="before")
    @classmethod
    def _normalize_app_role(cls, v):
        if v is None or str(v).strip() == "":
            return "web"
        return str(v).strip().lower()

    @model_validator(mode="after")
    def _require_app_role_and_budgets(self):
        if self.APP_ROLE not in ("web", "operator", "worker"):
            raise ValueError("APP_ROLE 必須為 web、operator 或 worker")
        budget = _ROLE_BUDGETS[self.APP_ROLE]
        for key, default in budget.items():
            if getattr(self, key) is None:
                object.__setattr__(self, key, default)
        return self

    @property
    def app_role(self) -> AppRole:
        return self.APP_ROLE  # type: ignore[return-value]

    @property
    def listen_port(self) -> int:
        if self.API_PORT is not None:
            return int(self.API_PORT)
        if self.APP_ROLE == "operator":
            return 8100
        return 8000

    @property
    def db_url(self) -> str:
        user = quote(self.PLAN_USER, safe="")
        pwd = quote(self.PLAN_PASSWORD, safe="")
        return (
            f"postgresql+psycopg://{user}:{pwd}@{self.PLAN_HOST}:{self.PLAN_PORT}/"
            f"{self.PLAN_DBNAME}"
        )

    @property
    def db_url_celery_backend(self) -> str:
        user = quote(self.PLAN_USER, safe="")
        pwd = quote(self.PLAN_PASSWORD, safe="")
        return (
            f"db+postgresql+psycopg://{user}:{pwd}@"
            f"{self.PLAN_HOST}:{self.PLAN_PORT}/{self.PLAN_DBNAME}"
        )

    @property
    def cors_origin_list(self) -> list[str]:
        raw = (self.CORS_ORIGINS or "").strip()
        if raw == "" or raw == "*":
            return ["http://localhost:3000", "http://127.0.0.1:3000"]
        return [o.strip() for o in raw.split(",") if o.strip()]

    class Config:
        env_file = os.getenv("ENV_FILE", ".env")
        extra = "ignore"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
