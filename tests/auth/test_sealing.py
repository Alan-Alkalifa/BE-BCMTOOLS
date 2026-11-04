"""Sealed passwords: encrypted in the request body the way the browser does it (Web Crypto)."""

import base64
import json
import os

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.extensions import db
from app.models import User
from tests.conftest import ALAN, CSRF, PASSWORD, make_user, sign_in


def seal(client, purpose: str, fields: dict, key: dict | None = None) -> dict:
    """What the frontend's `sealSecrets` sends: AES-256-GCM data, its key wrapped with RSA-OAEP."""
    key = key or client.get("/api/auth/seal-key").json
    public = serialization.load_der_public_key(base64.b64decode(key["public_key"]))
    aes = os.urandom(32)
    iv = os.urandom(12)
    plain = json.dumps({"purpose": purpose, "nonce": key["nonce"], "fields": fields}).encode()
    wrapped = public.encrypt(
        aes,
        padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    )
    return {
        "v": 1,
        "kid": key["kid"],
        "key": base64.b64encode(wrapped).decode(),
        "iv": base64.b64encode(iv).decode(),
        "data": base64.b64encode(AESGCM(aes).encrypt(iv, plain, None)).decode(),
    }


@pytest.fixture
def required(app):
    app.config["SEAL_SECRETS"] = "required"
    yield
    app.config["SEAL_SECRETS"] = "optional"


def test_seal_key_gives_a_public_key_and_a_fresh_nonce(client):
    first = client.get("/api/auth/seal-key")
    second = client.get("/api/auth/seal-key").json
    assert first.headers["Cache-Control"] == "no-store"
    assert first.json["algorithm"] == "RSA-OAEP-256+A256GCM"
    assert first.json["kid"] == second["kid"]
    assert first.json["nonce"] != second["nonce"]


def test_sealed_login_signs_in_and_cannot_be_replayed(client, required):
    make_user(ALAN, password=PASSWORD)
    body = {"sealed": seal(client, "login", {"username": ALAN["email"], "password": PASSWORD})}
    assert client.post("/api/auth/login", json=body).status_code == 200
    replay = client.post("/api/auth/login", json=body)
    assert replay.status_code == 400
    assert replay.json["error"] == "sealed_invalid"


def test_plain_password_is_refused_when_required(client, required):
    make_user(ALAN, password=PASSWORD)
    plain = client.post("/api/auth/login", json={"username": ALAN["email"], "password": PASSWORD})
    assert plain.status_code == 400
    assert plain.json["error"] == "sealed_invalid"


def test_plain_password_still_works_when_optional(client):
    make_user(ALAN, password=PASSWORD)
    plain = client.post("/api/auth/login", json={"username": ALAN["email"], "password": PASSWORD})
    assert plain.status_code == 200


def test_a_sealed_login_cannot_be_used_for_another_purpose(client, required):
    make_user(ALAN, password=PASSWORD)
    sign_in(client, ALAN)
    envelope = seal(client, "login", {"password": "New-password-2026-x"})
    refused = client.post(
        "/api/auth/password", json={"sealed": envelope}, headers={"X-CSRF-Token": CSRF}
    )
    assert refused.status_code == 400


def test_tampered_or_unknown_envelopes_are_refused(client, required):
    make_user(ALAN, password=PASSWORD)
    envelope = seal(client, "login", {"username": ALAN["email"], "password": PASSWORD})
    data = bytearray(base64.b64decode(envelope["data"]))
    data[0] ^= 1
    tampered = {**envelope, "data": base64.b64encode(bytes(data)).decode()}
    assert client.post("/api/auth/login", json={"sealed": tampered}).status_code == 400
    unknown = {**seal(client, "login", {"username": "x", "password": "y"}), "kid": "nope"}
    assert client.post("/api/auth/login", json={"sealed": unknown}).status_code == 400
    extra = seal(client, "login", {"username": ALAN["email"], "password": PASSWORD, "role": "x"})
    assert client.post("/api/auth/login", json={"sealed": extra}).status_code == 400


def test_sealed_change_password(client, required):
    make_user(ALAN, password=PASSWORD)
    sign_in(client, ALAN)
    new = "Another-password-2026"
    envelope = seal(client, "change_password", {"current_password": PASSWORD, "password": new})
    response = client.post(
        "/api/auth/password", json={"sealed": envelope}, headers={"X-CSRF-Token": CSRF}
    )
    assert response.status_code == 200, response.json
    client.post("/api/auth/logout", headers={"X-CSRF-Token": CSRF})
    body = {"sealed": seal(client, "login", {"username": ALAN["email"], "password": new})}
    assert client.post("/api/auth/login", json=body).status_code == 200


def test_sealed_admin_temporary_password(client, required):
    sign_in(client, ALAN, roles=["administrator"])
    other = make_user({"email": "budi@example.co.id", "name": "Budi"})
    envelope = seal(client, "user_password", {"password": "Temporary-pass-1"})
    response = client.post(
        f"/api/admin/users/{other.id}/reset-password",
        json={"sealed": envelope},
        headers={"X-CSRF-Token": CSRF},
    )
    assert response.status_code == 200, response.json
    assert db.session.get(User, other.id).password_hash is not None
