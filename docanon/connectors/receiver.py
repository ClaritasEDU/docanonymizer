"""For an application that receives approved files. Copy or import it.

    r = Receiver(audience="reports", public_key=KEY_SHOWN_BY_THE_ADMINISTRATOR, seen=MyTable())
    status = r.check(envelope, data)      # "accepted" or "duplicate"; raises otherwise

`seen` remembers request ids and must survive a restart (`add(id) -> bool`,
False when it was there). What the file means and who may see it is yours to
decide. The signature says who approved the bytes, not that they are anonymous.
"""

from __future__ import annotations

import base64
import threading

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ..core.errors import Conflict, NotAuthorized
from ..core.release import _body, now, parse, verify_release

SCHEMAS = {"docanon-handoff/1"}


class SeenInMemory:
    def __init__(self):
        self._s, self._lock = set(), threading.Lock()

    def add(self, rid: str) -> bool:
        with self._lock:
            if rid in self._s:
                return False
            self._s.add(rid)
            return True


def verify_envelope(env: dict, data: bytes, audience: str, public_key: str) -> None:
    if not isinstance(env, dict) or env.get("schema") not in SCHEMAS:
        raise Conflict("this handoff uses a format this version does not accept", code="incompatible_schema")
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key)).verify(base64.b64decode(env["signature"]["value"]), _body(env))
    except (InvalidSignature, KeyError, TypeError, ValueError):
        raise NotAuthorized("the handoff signature is not valid", code="bad_signature") from None
    if env.get("audience") != audience:
        raise NotAuthorized("this handoff is for another application", code="wrong_audience")
    if env.get("data_class") != "sanitized":
        raise NotAuthorized("only sanitized files are accepted", code="wrong_data_class")
    if parse(env["expires_at"]) <= now():
        raise Conflict("this handoff has expired", code="expired")
    verify_release(env["manifest"], data, public_key)
    if env["manifest"]["policy"]["local_only"]:
        raise NotAuthorized("this file must stay on the appliance", code="local_only")


class Receiver:
    def __init__(self, audience: str, public_key: str, seen=None):
        self.audience, self.public_key, self.seen = audience, public_key, seen or SeenInMemory()

    def check(self, env: dict, data: bytes) -> str:
        verify_envelope(env, data, self.audience, self.public_key)
        return "accepted" if self.seen.add(env["request_id"]) else "duplicate"
