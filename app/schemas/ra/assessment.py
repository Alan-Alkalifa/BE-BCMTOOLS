"""RA assessments: header, hazard ratings and the sign-off workflow."""

from datetime import date
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from ...models.ra import COMMENT_TABS, REASONS
from .location import CallTreeEntryIn, ContactIn, LocationCreate, OccupantIn, RecoveryTeamMemberIn
from .types import HazardText, MobilePhone, Rating, Schema, text

# A sign-off step code (RA configuration > Sign-off steps), e.g. prepared_by.
StepCode = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=2, max_length=32, pattern=r"^[a-z0-9_]+$"),
]


class RatingIn(Schema):
    """One hazard. Only the fields sent are changed, so a single hazard can be saved."""

    code: text(8, min_length=1)
    historical: Rating = None
    probability: Rating = None
    monetary: Rating = None
    human: Rating = None
    reputation: Rating = None
    infrastructure: Rating = None
    mitigation: HazardText | None = None
    residual_probability: Rating = None
    residual_monetary: Rating = None
    residual_human: Rating = None
    residual_reputation: Rating = None
    residual_infrastructure: Rating = None
    action_plan: HazardText | None = None
    # The years the hazard's past occurrences were reviewed over, both included.
    review_from_year: Annotated[int, Field(ge=1900, le=2100)] | None = None
    review_to_year: Annotated[int, Field(ge=1900, le=2100)] | None = None


class RatingsIn(Schema):
    ratings: list[RatingIn]


class SignoffIn(Schema):
    """Who signs a step (its code in the RA's configuration version): a BCM Tools user
    (users.id). Their designation is their job title in the user directory. Approvals are given
    through the sign-off endpoints, not here."""

    role: StepCode
    signer_id: int | None = None


class ApproveIn(Schema):
    comment: text(2_000) | None = None


class ReturnIn(Schema):
    comment: text(2_000, min_length=1)


class CommentIn(Schema):
    """A review comment on one tab of an RA in approval, as SCCA's (2,000 characters at most)."""

    tab: Literal[COMMENT_TABS]  # type: ignore[valid-type]  # a tuple of literals, as SCCA's
    body: text(2_000, min_length=1)  # type: ignore[valid-type]  # Annotated built at runtime


class ChangeSignerIn(Schema):
    """BCM board: the new signer of the waiting step (users.id) and whyyy."""

    user_id: int | None = None
    reason: text(2_000) | None = None


class AssessmentUpdate(Schema):
    """Fields omitted from the body are left unchanged. The location incident team (LIC and
    LICOM: a BCM Tools user each, users.id, and a mobile number) is required: it can be changed
    but not cleared. Their names come from the user directory. The LIC is always the assessor
    (the person who makes the RA): `lic_user_id` may be left out, and any other user is a 422."""

    period_year: Annotated[int, Field(ge=2000, le=2100)] = None
    assessment_date: date = None
    due_date: date | None = None
    # Why the RA is made. Left out on a new RA: Annual review when the building has a final
    # RA, otherwise New building.
    reason: Literal[tuple(REASONS)] = None
    lic_user_id: int = None
    lic_phone: MobilePhone = None
    licom_user_id: int = None
    licom_phone: MobilePhone = None
    signoffs: list[SignoffIn] | None = None


class AssessmentCreate(AssessmentUpdate):
    location_id: int
    period_year: Annotated[int, Field(ge=2000, le=2100)]
    assessment_date: date
    copy_from_id: int | None = None


class NewBuildingAssessmentCreate(AssessmentUpdate):
    """RA › New with the reason New building: the building with its map pin and profile, and
    the RA's header. The reason is always New building."""

    location: LocationCreate
    contacts: list[ContactIn] = []
    occupants: list[OccupantIn] = []
    recovery_team: list[RecoveryTeamMemberIn] = []
    call_tree: list[CallTreeEntryIn] = []
    period_year: Annotated[int, Field(ge=2000, le=2100)]
    assessment_date: date
