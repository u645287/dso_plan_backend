from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal, Optional

from pydantic import Field, field_validator

from schemas.base import StrictModel

HexColor = Field(pattern=r"^#[0-9A-Fa-f]{6}$")
Id = Annotated[int, Field(ge=1)]
DateStr = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]


class FuelBody(StrictModel):
    fuel_code: str = Field(pattern=r"^[a-z][a-z0-9_()]{0,31}$")
    fuel_name: str = Field(min_length=1, max_length=64)
    category: str = Field(min_length=1, max_length=32)
    stack_order: int = 0
    outage_exempt: bool = False
    light_color: str = HexColor
    dark_color: str = HexColor
    light_opacity: int = Field(100, ge=1, le=100)
    dark_opacity: int = Field(100, ge=1, le=100)
    hatched: bool = False


class ManagementBody(StrictModel):
    management_code: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")
    management_name: str = Field(min_length=1, max_length=64)
    ownership: Optional[Literal["own", "ipp"]] = "own"
    management_kind: Literal["plant", "office", "purchase"] = "plant"
    sort_order: int = 0
    county: Optional[str] = Field(None, max_length=16)
    grid_county: Optional[str] = Field(None, max_length=16)
    grid_county_reason: Optional[str] = Field(None, max_length=500)
    grid_connection: Literal["main", "isolated"] = "main"


class RegionScenarioBody(StrictModel):
    scenario_name: str = Field(min_length=1, max_length=64)
    copy_from: Optional[Id] = None


class RegionScenarioUpdateBody(StrictModel):
    scenario_name: str = Field(min_length=1, max_length=64)


class RegionBody(StrictModel):
    region_name: str = Field(min_length=1, max_length=64)
    scenario_id: Optional[Id] = None


class CountyBody(StrictModel):
    county_name: str = Field(min_length=1, max_length=16)


class CountyMoveBody(StrictModel):
    scenario_id: Id
    region_code: Optional[str] = Field(None, min_length=1, max_length=16)


class UnitPeriod(StrictModel):
    effective_from: DateStr
    effective_to: Optional[DateStr] = None
    status: Literal["test", "commercial"]
    capacity_mw: Optional[float] = Field(None, ge=0, le=100000)
    primary_fuel_id: Id
    secondary_fuel_id: Optional[Id] = None


class PhysicalPeriod(StrictModel):
    effective_from: Optional[DateStr] = None
    effective_to: Optional[DateStr] = None
    status: Literal["test", "commercial"]
    capacity_mw: float = Field(ge=0, le=100000)

    @field_validator("capacity_mw", mode="before")
    @classmethod
    def capacity_precision(cls, value):
        try:
            number = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return value
        if number.is_finite() and number != 0:
            digits = list(number.as_tuple().digits)
            exponent = number.as_tuple().exponent
            while exponent < 0 and digits and digits[-1] == 0:
                digits.pop()
                exponent += 1
            if exponent < -6:
                raise ValueError("容量最多只能填到小數點後六位")
        return value
    primary_fuel_id: Optional[Id] = None
    secondary_fuel_id: Optional[Id] = None


UNIT_CODE_PATTERN = r"^[A-Za-z0-9_#&-]{1,32}$"


class UnitBody(StrictModel):
    management_id: Id
    unit_code: str = Field(pattern=UNIT_CODE_PATTERN)
    unit_name: str = Field(min_length=1, max_length=64)
    # 相容舊請求；權屬僅由電廠維護。
    ownership: Optional[Literal["own", "ipp"]] = Field(None, exclude=True)
    review_pending: bool = False
    review_note: Optional[str] = Field(None, max_length=500)
    sort_order: int = 0
    tech_type_id: Optional[Id] = None
    elec_ids: list[str] = []
    county: Optional[str] = Field(None, max_length=16)
    grid_county: Optional[str] = Field(None, max_length=16)
    grid_county_reason: Optional[str] = Field(None, max_length=500)
    grid_connection: Literal["main", "isolated"] = "main"
    wind_site: Optional[Literal["onshore", "offshore"]] = None
    primary_fuel_id: Optional[Id] = None
    secondary_fuel_id: Optional[Id] = None


class PhysicalUnitBody(StrictModel):
    physical_code: str = Field(pattern=UNIT_CODE_PATTERN)
    physical_name: str = Field(min_length=1, max_length=64)
    tech_type_id: Optional[Id] = None
    sort_order: int = 0
    periods: list[PhysicalPeriod] = []


class PhysicalUnitChange(PhysicalUnitBody):
    physical_unit_id: Optional[Id] = None


class UnitWithPhysicalBody(StrictModel):
    unit: UnitBody
    physical_units: list[PhysicalUnitChange] = []
    delete_physical_unit_ids: list[Id] = []


class TechTypeBody(StrictModel):
    type_code: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,31}$")
    type_name: str = Field(min_length=1, max_length=64)
    sort_order: int = 0


class GdisLinkCreate(StrictModel):
    gdis_unit_id: Id
    gdis_unit_number: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")
    link_role: Optional[Literal["B", "C", "L", "K", "T"]] = None
    gdis_unit_name: Optional[str] = Field(None, max_length=128)


class GdisSyncConfirmBody(StrictModel):
    item_ids: list[Id]


class GdisLinkUpdate(StrictModel):
    unit_id: Id
    gdis_unit_number: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")
    link_role: Optional[Literal["B", "C", "L", "K", "T"]] = None
    gdis_unit_name: Optional[str] = Field(None, max_length=128)


class Block(StrictModel):
    block_id: str = Field(min_length=1, max_length=64)
    unit_id: Id
    start: DateStr
    end: DateStr
    outage_mw: Optional[float] = Field(None, gt=0, le=100000)
    note: str = Field("", max_length=200)


class AdjustBlock(StrictModel):
    adj_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=64)
    start: DateStr
    end: DateStr
    day_mw: float = Field(0, ge=-1_000_000, le=1_000_000)
    night_mw: float = Field(0, ge=-1_000_000, le=1_000_000)
    note: str = Field("", max_length=200)


class CreateRepoBody(StrictModel):
    plan_year: int = Field(ge=2000, le=2100)


class SaveWorkspaceBody(StrictModel):
    base_commit_id: Id
    blocks: list[Block]
    adjustments: Optional[list[AdjustBlock]] = None
    expected_version: Optional[str] = None


class CheckoutBody(StrictModel):
    branch: str


class CommitBody(StrictModel):
    message: str = Field(min_length=1, max_length=500)
    expected_head: Id
    expected_version: Optional[str] = None


class MergeBody(StrictModel):
    source: str


class ResolveBody(StrictModel):
    choices: dict[str, Literal["ours", "theirs"]]


class BranchBody(StrictModel):
    name: str = Field(min_length=1, max_length=64)
    commit_id: Id


class TagBody(StrictModel):
    name: str = Field(min_length=1, max_length=64)
    commit_id: Id


class ResetBody(StrictModel):
    branch: str
    commit_id: Id


class RevertBody(StrictModel):
    commit_id: Id
