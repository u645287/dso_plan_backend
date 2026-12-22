from math import isfinite
from typing import Annotated, Optional

from pydantic import Field, field_validator

from schemas.base import StrictModel

Id = Annotated[int, Field(ge=1)]
DateStr = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
LoadMw = Annotated[float, Field(gt=0, le=1_000_000)]
NonNegMw = Annotated[float, Field(ge=0, le=1_000_000)]
Pct = Annotated[float, Field(ge=0, le=1000)]


def _finite(value: float) -> float:
    if not isfinite(value):
        raise ValueError("必須是有限數值")
    return round(float(value), 2)


class PeriodSpan(StrictModel):
    effective_from: DateStr
    effective_to: Optional[DateStr] = None


class DemandPeriod(PeriodSpan):
    day_load_mw: LoadMw
    night_load_mw: LoadMw
    day_solar_mw: NonNegMw = 0
    night_solar_mw: NonNegMw = 0
    day_wind_mw: NonNegMw = 0
    night_wind_mw: NonNegMw = 0

    @field_validator(
        "day_load_mw",
        "night_load_mw",
        "day_solar_mw",
        "night_solar_mw",
        "day_wind_mw",
        "night_wind_mw",
    )
    @classmethod
    def finite_mw(cls, value: float) -> float:
        return _finite(value)


class ScenarioCreateBody(StrictModel):
    name: str = Field(min_length=1, max_length=64)
    note: str = Field("", max_length=500)
    default_threshold_pct: Pct = 10
    copy_from: Optional[Id] = None

    @field_validator("default_threshold_pct")
    @classmethod
    def finite_pct(cls, value: float) -> float:
        return _finite(value)

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("名稱不可空白")
        return name


class ScenarioSaveBody(StrictModel):
    name: str = Field(min_length=1, max_length=64)
    note: str = Field("", max_length=500)
    default_threshold_pct: Pct = 10
    demand: list[DemandPeriod] = []

    @field_validator("default_threshold_pct")
    @classmethod
    def finite_pct(cls, value: float) -> float:
        return _finite(value)

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("名稱不可空白")
        return name


class BlockIn(StrictModel):
    block_id: str = Field(min_length=1, max_length=64)
    unit_id: Id
    start: DateStr
    end: DateStr
    outage_mw: Optional[float] = Field(None, gt=0, le=100000)
    note: str = Field("", max_length=200)


class AdjustIn(StrictModel):
    adj_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=64)
    start: DateStr
    end: DateStr
    day_mw: float = Field(0, ge=-1_000_000, le=1_000_000)
    night_mw: float = Field(0, ge=-1_000_000, le=1_000_000)
    note: str = Field("", max_length=200)


class ReserveComputeBody(StrictModel):
    scenario_id: Id
    blocks: Optional[list[BlockIn]] = None
    adjustments: Optional[list[AdjustIn]] = None
    commit_id: Optional[Id] = None
