"""Bodies of the RA assessment windows: the Assessment windows tab of a draft version and the
window exceptions (RA / RA Branch > Window exceptions). The window itself is SCCA's."""

from datetime import date
from typing import Literal

from ...models.ra import REASONS
from ..common import Schema
from ..scca.config import WindowsIn
from ..scca.window import AppName, Note


class RaWindowsIn(WindowsIn):
    """The draft's windows (all of them), and optionally the availability of the reasons for
    assessment; a reason left out of `availability` is open all year."""

    availability: (
        dict[Literal[tuple(REASONS)], Literal["all_year", "windows"]]  # type: ignore[valid-type]  # codes
        | None
    ) = None


class RaExceptionCreate(Schema):
    """One building or branch, one reason, until `ends_on`. A new building not registered yet
    is named by `location_name` instead of `location_id` (New building only)."""

    reason: Literal[tuple(REASONS)]  # type: ignore[valid-type]  # the codes
    location_id: int | None = None
    location_name: AppName | None = None
    ends_on: date
    note: Note


class RaExceptionUpdate(Schema):
    """Extend or shorten an exception, or change its note."""

    ends_on: date | None = None
    note: Note | None = None
