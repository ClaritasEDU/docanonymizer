"""Signed manifests. The signature says which bytes this installation
approved. It does not say the bytes are anonymous."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
from typing import Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .errors import Conflict, NotAuthorized

SCHEMA = "docanon-release/1"


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(s: str) -> dt.datetime:
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def _body(m: dict) -> bytes:
    return json.dumps({k: v for k, v in m.items() if k != "signature"}, sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class Signer:
    def __init__(self, private_b64: Optional[str] = None):
        self._k = Ed25519PrivateKey.from_private_bytes(base64.b64decode(private_b64)) if private_b64 \
            else Ed25519PrivateKey.generate()

    def private_b64(self) -> str:
        return base64.b64encode(self._k.private_bytes(ser.Encoding.Raw, ser.PrivateFormat.Raw, ser.NoEncryption())).decode()

    def public_b64(self) -> str:
        return base64.b64encode(self._k.public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)).decode()

    def sign(self, manifest: dict) -> dict:
        return {**manifest, "signature": {"alg": "ed25519", "value": base64.b64encode(self._k.sign(_body(manifest))).decode()}}


def verify_release(manifest: dict, data: bytes, public_b64: str, *, at: Optional[dt.datetime] = None) -> None:
    """For a receiving application. Raises unless these are the exact approved
    bytes, signed by the enrolled installation, and not expired."""
    if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA:
        raise Conflict("this release uses a format this version does not accept", code="incompatible_schema")
    try:
        sig = base64.b64decode(manifest["signature"]["value"])
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_b64)).verify(sig, _body(manifest))
    except (InvalidSignature, KeyError, TypeError, ValueError):
        raise NotAuthorized("the release signature is not valid", code="bad_signature") from None
    if manifest.get("digest") != digest(data):
        raise Conflict("the file is not the one that was approved", code="digest_mismatch")
    if manifest.get("state") != "approved":
        raise NotAuthorized("this file was not approved for release", code="not_approved")
    if parse(manifest["expires_at"]) <= (at or now()):
        raise Conflict("this release has expired", code="expired")
