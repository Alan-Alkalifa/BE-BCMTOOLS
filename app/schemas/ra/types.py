"""Types shared by the RA request bodies."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from ..common import Long, Medium, Name, Schema, Short


def text(max_length: int | None = None, min_length: int = 0):
    return Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=max_length, min_length=min_length),
    ]


Required = text(255, min_length=1)
# A hazard's free text (existing mitigation, action plan): at most 3,000 characters.
HazardText = text(3000)
Count = Annotated[int, Field(ge=0, le=100_000)]
Latitude = Annotated[float, Field(ge=-90, le=90)]
Longitude = Annotated[float, Field(ge=-180, le=180)]
# "N/A" (not applicable), 1-5, or null while not filled in yet.
Rating = Literal["N/A"] | Annotated[int, Field(ge=1, le=5)] | None

__all__ = [
    "Count",
    "HazardText",
    "Latitude",
    "Long",
    "Longitude",
    "Medium",
    "Name",
    "Rating",
    "Required",
    "Schema",
    "Short",
    "text",
]
