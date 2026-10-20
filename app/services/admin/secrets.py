"""Encrypt secrets stored in the database (SMTP password, later the LDAP bind password).

Fernet with a key derived from `SETTINGS_ENCRYPTION_KEY` (any string; required in deployed
environments, falls back to `SECRET_KEY` locally). Changing the key makes stored secrets
unreadable, so rotate it with `flask settings rotate-key`.
"""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app


def _fernet(key: str | None = None) -> Fernet:
    raw = key or current_app.config["SETTINGS_ENCRYPTION_KEY"]
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest()))


def encrypt(value: str, key: str | None = None) -> str:
    return _fernet(key).encrypt(value.encode()).decode()


def decrypt(token: str, key: str | None = None) -> str:
    try:
        return _fernet(key).decrypt(token.encode()).decode()
    except InvalidToken as error:
        raise ValueError("The stored secret cannot be decrypted with this key.") from error
