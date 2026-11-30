from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


ScenarioCode = Annotated[
    str,
    Field(min_length=1, max_length=50, pattern=r"^[a-z][a-z0-9_]*$"),
]
ScenarioName = Annotated[str, Field(min_length=1, max_length=255)]
TenorYears = Annotated[Decimal, Field(gt=0, le=100)]
ShiftBasisPoints = Annotated[Decimal, Field(ge=-10_000, le=10_000)]


class ScenarioShiftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenor_years: TenorYears
    shift_bp: ShiftBasisPoints


class ScenarioCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: ScenarioCode
    name: ScenarioName
    scenario_type: Literal["custom"]
    is_regulatory: Literal[False] = False
    description: Annotated[str | None, Field(max_length=2_000)] = None
    shifts: Annotated[list[ScenarioShiftIn], Field(min_length=1, max_length=100)]

    @field_validator("code")
    @classmethod
    def code_is_not_reserved(cls, value: str) -> str:
        if value == "base":
            raise ValueError("Код base зарезервирован")
        return value

    @model_validator(mode="after")
    def shifts_have_unique_tenors(self):
        tenors = [shift.tenor_years for shift in self.shifts]
        if len(tenors) != len(set(tenors)):
            raise ValueError("Сроки сдвигов должны быть уникальными")
        return self


class ScenarioOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    code: str
    name: str
    scenario_type: str
    is_regulatory: bool
    is_active: bool
