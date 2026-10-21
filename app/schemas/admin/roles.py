"""Administration > Roles and permissions."""

from typing import Annotated

from pydantic import Field, StringConstraints

from ..common import Schema, text

Code = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z][a-z0-9_.]{1,63}$")]


class RoleIn(Schema):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    code: Code | None = None
    description: text(1000) | None = None
    permissions: list[str] = Field(default_factory=list)
