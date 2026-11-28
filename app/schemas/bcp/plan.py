"""Request bodies of BCP > Manage: create, the summary tab and a condition tab."""

from typing import Annotated, Literal

from pydantic import Field

from ..common import Long, Name, Schema
from .config import Code


class CreateIn(Schema):
    bia_id: int = Field(ge=1)


class SummaryIn(Schema):
    revision: int = Field(ge=1)
    name: Name = Field(min_length=1)
    # The signer per sign-off step the coordinator picks (Ketua RTF/IMT and chosen steps).
    # Left out: the picks stay as they are.
    signoff_users: dict[Code, int | None] | None = None


class SubmitIn(Schema):
    revision: int = Field(ge=1)


class WorkaroundRowIn(Schema):
    id: int | None = None
    scenario_code: Code | None = None
    scenario_name: Name = Field(min_length=1)
    procedure: Long = Field(min_length=1)
    form: Long = ""
    pic: Name = Field(min_length=1)
    # "all": every business critical function; else the BcpFunction ids it covers.
    functions: Literal["all"] | Annotated[list[int], Field(min_length=1)] = Field(default="all")


class FunctionFieldsIn(Schema):
    function_id: int
    values: dict[str, Long]


class ConditionIn(Schema):
    revision: int = Field(ge=1)
    rows: list[WorkaroundRowIn] = Field(default_factory=list, max_length=60)
    fields: list[FunctionFieldsIn] = Field(default_factory=list, max_length=200)
