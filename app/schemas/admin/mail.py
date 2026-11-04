"""Administration > Email settings."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from ...models.admin.mail import SMTP_KINDS, SMTP_SECURITY
from ..auth.account import Email, Secret
from ..common import Name, Schema


class SmtpProviderIn(Schema):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    kind: Literal[SMTP_KINDS] = "custom"
    host: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    port: int = Field(ge=1, le=65535)
    security: Literal[SMTP_SECURITY]
    username: Name | None = None
    # App password (Gmail) or API key (Resend). Left out: keep the stored one; "": clear it.
    password: Secret | None = None
    from_address: Email
    from_name: Name | None = None


class MailTestIn(Schema):
    to: Email | None = None
