"""Sealed secrets: passwords travel encrypted inside the request body, not as plain JSON.

HTTPS already encrypts the whole request on the wire. Sealing adds a second layer so a
password never appears as readable text in the request body: not in the browser's developer
tools, not in a TLS-terminating proxy, load balancer or WAF log, and not in a captured request.

How it works (hybrid encryption, the browser's Web Crypto API on the other side):

1. The browser asks `GET /api/auth/seal-key` for the server's RSA public key and a one-time
   nonce. The key pair lives in Redis (shared by every worker), its private half encrypted
   with `SETTINGS_ENCRYPTION_KEY`; a new pair is made every 12 hours.
2. It encrypts `{"purpose", "nonce", "fields"}` with a fresh AES-256-GCM key and wraps that
   key with RSA-OAEP (SHA-256), then sends `{"sealed": {"v", "kid", "key", "iv", "data"}}`.
3. The endpoint opens the envelope: right key, right purpose (a sealed login can't be replayed
   as a password change) and a nonce that exists and is used once (a captured request can't be
   sent again).

`SEAL_SECRETS=required` (the default in dev, test and prod) refuses plain passwords;
`optional` (local) also takes them, so API tests and scripts keep working.
"""

from __future__ import annotations

import base64
import json
import secrets as random
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from flask import current_app

from ..admin import secrets

KEY_LIFETIME = 12 * 3600  # a new key pair every 12 hours
KEY_GRACE = 3600  # an old key still opens envelopes for an hour
NONCE_LIFETIME = 300  # a nonce is good for 5 minutes, once
PREFIX = "bcm:seal:"

# Which fields each endpoint takes sealed. Anything else in the envelope is refused.
PURPOSES: dict[str, set[str]] = {
    "login": {"username", "password"},
    "change_password": {"current_password", "password"},
    "reset_password": {"token", "password"},
    "user_password": {"password"},
    "smtp_password": {"password"},
}

_memory: dict[str, tuple[str, float]] = {}


class SealError(Exception):
    """The envelope can't be opened. The client fetches a new key and nonce and tries again."""

    def __init__(self, message: str = "The form expired. Try again."):
        super().__init__(message)
        self.message = message


# --- storage (Redis when sessions are in Redis, else memory for tests) ---------------------


def _redis():
    if current_app.config.get("SESSION_TYPE") == "redis":
        return current_app.config.get("SESSION_REDIS")
    return None


def _set(key: str, value: str, ttl: int, only_new: bool = False) -> bool:
    client = _redis()
    if client is not None:
        return bool(client.set(PREFIX + key, value, ex=ttl, nx=only_new))
    now = time.monotonic()
    current = _memory.get(key)
    if only_new and current and current[1] > now:
        return False
    _memory[key] = (value, now + ttl)
    return True


def _get(key: str) -> str | None:
    client = _redis()
    if client is not None:
        value = client.get(PREFIX + key)
        return value.decode() if isinstance(value, bytes) else value
    current = _memory.get(key)
    if current is None or current[1] <= time.monotonic():
        return None
    return current[0]


def _take(key: str) -> bool:
    """Delete `key`; True only for the one caller that found it (one-time use)."""
    client = _redis()
    if client is not None:
        return client.delete(PREFIX + key) == 1
    current = _memory.pop(key, None)
    return current is not None and current[1] > time.monotonic()


def reset() -> None:
    _memory.clear()


# --- keys ----------------------------------------------------------------------------------


def _new_key() -> str:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    kid = random.token_urlsafe(9)
    _set(f"key:{kid}", secrets.encrypt(pem), KEY_LIFETIME + KEY_GRACE)
    if _set("current", kid, KEY_LIFETIME, only_new=True):
        return kid
    return _get("current") or kid  # another worker made one at the same moment


def _private(kid: str):
    stored = _get(f"key:{kid}")
    if stored is None:
        raise SealError()
    try:
        pem = secrets.decrypt(stored)
    except ValueError as error:  # SETTINGS_ENCRYPTION_KEY changed: make a new pair
        raise SealError() from error
    return serialization.load_pem_private_key(pem.encode(), password=None)


def issue() -> dict:
    """The current public key and a fresh one-time nonce."""
    kid = _get("current") or _new_key()
    try:
        public = _private(kid).public_key()
    except SealError:
        kid = _new_key()
        public = _private(kid).public_key()
    nonce = random.token_urlsafe(18)
    _set(f"nonce:{nonce}", "1", NONCE_LIFETIME)
    der = public.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return {
        "v": 1,
        "kid": kid,
        "public_key": base64.b64encode(der).decode(),
        "algorithm": "RSA-OAEP-256+A256GCM",
        "nonce": nonce,
        "expires_in": NONCE_LIFETIME,
    }


# --- opening -------------------------------------------------------------------------------


def _b64(value) -> bytes:
    if not isinstance(value, str):
        raise SealError()
    try:
        return base64.b64decode(value, validate=True)
    except ValueError as error:
        raise SealError() from error


def open_envelope(envelope, purpose: str) -> dict[str, str]:
    """The sealed fields, after checking the key, the purpose and the one-time nonce."""
    if not isinstance(envelope, dict) or envelope.get("v") != 1:
        raise SealError()
    kid = envelope.get("kid")
    if not isinstance(kid, str):
        raise SealError()
    private = _private(kid)
    try:
        key = private.decrypt(
            _b64(envelope.get("key")),
            padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
        )
        plain = AESGCM(key).decrypt(_b64(envelope.get("iv")), _b64(envelope.get("data")), None)
        content = json.loads(plain)
    except (ValueError, InvalidTag) as error:
        raise SealError() from error
    if not isinstance(content, dict) or content.get("purpose") != purpose:
        raise SealError()
    nonce = content.get("nonce")
    if not isinstance(nonce, str) or not _take(f"nonce:{nonce}"):
        raise SealError()
    fields = content.get("fields")
    allowed = PURPOSES[purpose]
    if not isinstance(fields, dict) or not set(fields) <= allowed:
        raise SealError()
    if not all(isinstance(value, str) for value in fields.values()):
        raise SealError()
    return fields


def required() -> bool:
    return current_app.config.get("SEAL_SECRETS", "optional") == "required"


def unseal(body: dict, purpose: str) -> dict:
    """The request body with its sealed fields opened. With `SEAL_SECRETS=required` a secret
    sent in plain JSON is refused."""
    body = dict(body or {})
    envelope = body.pop("sealed", None)
    secret_fields = PURPOSES[purpose]
    if envelope is None:
        if required() and any(body.get(name) for name in secret_fields if name != "username"):
            raise SealError("Send the password sealed. Reload the page and try again.")
        return body
    for name in secret_fields:
        body.pop(name, None)
    body.update(open_envelope(envelope, purpose))
    return body
