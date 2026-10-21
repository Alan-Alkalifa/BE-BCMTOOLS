"""Pydantic base and text types shared by every request body."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints


def text(max_length: int | None = None):
    return Annotated[str, StringConstraints(strip_whitespace=True, max_length=max_length)]


Short = text(32)
Medium = text(64)
Name = text(255)
Long = text(20_000)


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")
