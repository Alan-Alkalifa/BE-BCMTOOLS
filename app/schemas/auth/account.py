from typing import Annotated

from pydantic import StringConstraints

from ..common import Schema

Secret = Annotated[str, StringConstraints(max_length=256)]
Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, max_length=255, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
    ),
]


class LoginIn(Schema):
    username: Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)]
    password: Secret


class ChangePasswordIn(Schema):
    current_password: Secret
    password: Secret


class ForgotIn(Schema):
    username: Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)]


class ResetIn(Schema):
    token: Annotated[str, StringConstraints(max_length=128)]
    password: Secret
