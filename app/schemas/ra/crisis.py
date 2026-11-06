"""Crisis events on the location map and the crisis playbook."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, model_validator

from ...models.ra import CRISIS_MAX_RADIUS_M, PLAYBOOK_PHASES
from .types import Latitude, Long, Longitude, Schema, text

HazardCode = text(8, min_length=1)
Radius = Annotated[int, Field(ge=50, le=CRISIS_MAX_RADIUS_M)]


class CrisisUpdate(Schema):
    """Fields omitted from the body are left unchanged. The point is a location (its pin is
    used) or explicit coordinates; coordinates win when both are sent."""

    hazard_code: HazardCode = None
    location_id: int | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    radius_m: Radius = None
    started_at: datetime = None
    description: Long | None = None
    # The update (required on PUT, checked when saving): what is happening now, or why it
    # changed, kept in the history. On declaring: an optional note.
    note: Long | None = None

    @model_validator(mode="after")
    def _pair(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Send both latitude and longitude, or neither.")
        return self


class CrisisCreate(CrisisUpdate):
    hazard_code: HazardCode
    radius_m: Radius = 1000
    started_at: datetime | None = None


class CrisisNoteIn(Schema):
    note: text(20_000, min_length=1)


class CrisisCloseIn(Schema):
    note: Long | None = None


class DecisionIn(Schema):
    """Approving a building or an incident someone else asked for; the note is optional."""

    note: Long | None = None


class RejectIn(Schema):
    """Rejecting one: say why, so the requester can fix it."""

    note: text(20_000, min_length=1)


class PlaybookStepIn(Schema):
    phase: Literal[PLAYBOOK_PHASES]
    text: text(2_000, min_length=1)


class PlaybookIn(Schema):
    steps: Annotated[list[PlaybookStepIn], Field(max_length=60)]
