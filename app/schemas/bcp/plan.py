"""Request bodies of BCP > Manage: create, the summary tab and a condition tab."""

import datetime as dt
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


class DecisionIn(Schema):
    note: Long | None = None


class RejectIn(Schema):
    note: Long = Field(min_length=1)


class ReassignIn(Schema):
    user_id: int = Field(ge=1)
    reason: Long = Field(min_length=1)
    step_code: Code | None = None


class CommentIn(Schema):
    tab: Code = Field(min_length=1)
    body: Long = Field(min_length=1)


class MoveVersionIn(Schema):
    revision: int = Field(ge=1)
    # The version the preview showed; another one active since is a conflict.
    version_id: int = Field(ge=1)


class SyncIn(Schema):
    revision: int = Field(ge=1)
    # The BIA the preview showed; a newer one since is a conflict. None only for an RTO-only
    # sync of a BCP whose BIA row is gone.
    bia_id: int | None = Field(default=None, ge=1)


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
    # The condition's priority-unit option (D70); left out, it stays as it is.
    priority_unit: bool | None = None


# --- Template ver.23 tabs (Rencana 5) ----------------------------------------------------


def _rows():
    return Field(default_factory=list, max_length=100)


Source = Literal["config", "bia", "manual"]


class LocationIn(Schema):
    building: Name = ""
    floor_room: Name = ""
    address: Long = ""
    phone: Name = ""
    ext: Name = ""
    fax: Name = ""
    mode: Name | None = None


class LocationsIn(Schema):
    revision: int = Field(ge=1)
    main: LocationIn
    alt: LocationIn
    assembly_note_main: Long = ""
    assembly_note_alt: Long = ""
    layout_note: Long = ""


class RecoveryRowIn(Schema):
    function_id: int
    recovery_priority: int | None = Field(default=None, ge=1, le=999)
    recovery_order: int | None = Field(default=None, ge=1, le=999)
    recovery_unit: Name = ""


class RecoveryIn(Schema):
    revision: int = Field(ge=1)
    rows: list[RecoveryRowIn] = Field(default_factory=list, max_length=200)


class PersonIn(Schema):
    user_id: int | None = Field(default=None, ge=1)
    name: Name = Field(min_length=1)
    position: Name = ""
    crisis_role: Code | None = None
    phone_mobile: Name = ""
    phone_office: Name = ""


class EscalationPersonIn(Schema):
    user_id: int | None = Field(default=None, ge=1)
    name: Name = ""
    position: Name = ""
    phone: Name = ""


class TeamsIn(Schema):
    revision: int = Field(ge=1)
    imt: list[PersonIn] = _rows()
    rtf: list[PersonIn] = _rows()
    director: EscalationPersonIn = Field(default_factory=EscalationPersonIn)
    cct_head: EscalationPersonIn = Field(default_factory=EscalationPersonIn)


class StaffRowIn(Schema):
    function_id: int
    min_staff: int | None = Field(default=None, ge=0, le=9999)
    skills: Long = ""
    staff_note: Long = ""


class StaffIn(Schema):
    revision: int = Field(ge=1)
    alt: list[PersonIn] = _rows()
    main: list[PersonIn] = _rows()
    functions: list[StaffRowIn] = Field(default_factory=list, max_length=200)


class ContactIn(Schema):
    name: Name = Field(min_length=1)
    organization: Name = ""
    service: Name = ""
    phone_mobile: Name = ""
    phone_office: Name = ""
    fax: Name = ""
    email: Name = ""
    source: Source = "manual"


class ContactsIn(Schema):
    revision: int = Field(ge=1)
    internal: list[ContactIn] = _rows()
    external: list[ContactIn] = _rows()
    emergency: list[ContactIn] = _rows()


class ReadinessItemIn(Schema):
    category: Code | None = None
    item: Name = Field(min_length=1)
    note: Long = ""
    quantity: Name = ""
    source: Source = "manual"


class ReadinessIn(Schema):
    revision: int = Field(ge=1)
    needs: list[ReadinessItemIn] = _rows()
    checklist: list[ReadinessItemIn] = _rows()


class HistoryIn(Schema):
    version_label: Name = Field(min_length=1)
    date: dt.date
    changed_sections: Long = Field(min_length=1)
    revised_by: Name = Field(min_length=1)


class ChangeIn(Schema):
    before: Long = ""
    after: Long = ""
    rationale: Long = ""


class DocumentIn(Schema):
    revision: int = Field(ge=1)
    history: list[HistoryIn] = Field(min_length=1, max_length=100)
    rational: Long = ""
    changes: list[ChangeIn] = _rows()


SECTION_SCHEMAS = {
    "locations": LocationsIn,
    "recovery": RecoveryIn,
    "teams": TeamsIn,
    "staff": StaffIn,
    "contacts": ContactsIn,
    "readiness": ReadinessIn,
    "document": DocumentIn,
}
