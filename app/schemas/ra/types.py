"""Types shared by the RA request bodies."""

import re
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, StringConstraints
from pydantic_core import PydanticCustomError

from ..common import Long, Medium, Name, Schema, Short


def text(max_length: int | None = None, min_length: int = 0):
    return Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=max_length, min_length=min_length),
    ]


Required = text(255, min_length=1)

PHONE_CHARACTERS = re.compile(r"^\+?[0-9 ().\-]+$")
PHONE_EXAMPLE = "0813 1226 2739"


def phone_problem(value: str | None) -> str | None:
    """Why `value` isn't a phone number, or None: digits with spaces, brackets, dots or dashes
    and an optional leading +, 8 to 15 digits ("0813 1226 2739", "+62 813-1226-2739")."""
    text = (value or "").strip()
    if not PHONE_CHARACTERS.match(text):
        return f"Use digits only, e.g. {PHONE_EXAMPLE}. Spaces, + ( ) and - are allowed."
    if not 8 <= sum(character.isdigit() for character in text) <= 15:
        return f"A phone number has 8 to 15 digits, e.g. {PHONE_EXAMPLE}."
    return None


def _phone(value: str) -> str:
    problem = phone_problem(value)
    if problem:
        raise PydanticCustomError("phone", problem)
    return value


# The location incident team's mobile numbers (LIC, LICOM): a real number, never a note. (The
# recovery team and call tree take text instead, as their workbook sheets do.)
MobilePhone = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=64),
    AfterValidator(_phone),
]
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
    "MobilePhone",
    "Name",
    "Rating",
    "Required",
    "Schema",
    "Short",
    "text",
]
