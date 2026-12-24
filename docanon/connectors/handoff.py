"""Optional: hand one approved, sanitized file to one enrolled application.

Nothing here runs unless an administrator lists a destination in the
connectors file. A handoff carries the exact approved bytes and a signed
envelope for one audience. Never the decoder, an original, a restored value
or a source file name.

  pull  the destination collects with its own service token and a one-time
        reference that lasts ten minutes
  push  the service delivers over verified TLS to the one enrolled address

A failed handoff leaves the file where it was. There is no other route.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import requests

from ..core.access import Actor
from ..core.engine import Engine
from ..core.errors import Conflict, DocAnonError, EgressDenied, NotFound
from ..core.release import digest, iso, now, parse
from ..security.netguard import LocalHTTP

log = logging.getLogger("docanon.handoff")
SCHEMA = "docanon-handoff/1"
REFERENCE_MINUTES = 10
_NOT_VALID = "this reference is not valid, was already used, or has expired"
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,39}")


@dataclass(frozen=True)
class Destination:
    name: str
    mode: str                               # pull | push | external
    audience: str                           # the token id that may collect, or the receiver's name
    title: str = ""
    url: str = ""
    ca_file: Optional[str] = None
    client_cert: Optional[tuple] = None
    secret_file: Optional[str] = None
    formats: tuple = ("xlsx", "csv", "docx", "pdf", "txt", "md", "json")


def load(path: Optional[Path]) -> dict[str, Destination]:
    """The administrator's file. Missing file: no destinations."""
    if not path or not Path(path).exists():
        return {}
    out = {}
    for d in json.loads(Path(path).read_text("utf-8")).get("destinations", []):
        if set(d) - set(Destination.__dataclass_fields__):
            raise DocAnonError("unknown setting in the connectors file", code="bad_configuration")
        for k in ("client_cert", "formats"):
            if d.get(k) is not None:
                d[k] = tuple(d[k])
        x = Destination(**d)
        if not _NAME.fullmatch(x.name) or x.mode not in ("pull", "push", "external") or not x.audience or (x.mode != "pull") != bool(x.url):
            raise DocAnonError("a destination in the connectors file is not valid", code="bad_configuration")
        if x.mode != "pull" and not (x.client_cert or x.secret_file):
            raise DocAnonError("a push destination needs a client certificate or a secret file", code="bad_configuration")
        out[x.name] = x
    return out


class Handoffs:
    def __init__(self, engine: Engine, destinations: dict[str, Destination], trusted_internal=frozenset()):
        self.engine, self.destinations, self._trusted = engine, destinations, frozenset(trusted_internal)
        self._guard, self._locks = threading.Lock(), {}

    def _lock(self, hid: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(hid, threading.Lock())

    def listing(self) -> list[dict]:
        return [{"name": d.name, "title": d.title or d.name, "mode": d.mode, "formats": list(d.formats)} for d in self.destinations.values()]

    def _envelope(self, hid: str, d: Destination, manifest: dict, minutes: int, extra: Optional[dict] = None) -> dict:
        t = now()
        return self.engine.sign({"schema": SCHEMA, "request_id": hid, "audience": d.audience, "issued_at": iso(t),
                                 "expires_at": iso(t + dt.timedelta(minutes=minutes)), "data_class": "sanitized", "manifest": manifest,
                                 **(extra or {})})

    def create(self, rid: str, name: str, expected_digest: str, *, actor: Actor) -> dict:
        d = self.destinations.get(name)
        if d is None or d.mode == "external":
            raise NotFound("that destination is not set up here")
        cid, did = self.engine.find_release(rid, actor=actor)
        data, man = self.engine.artifact(cid, did, actor=actor, leaving=True)
        if man["digest"] != expected_digest:
            raise Conflict("the release is not the one that was confirmed", code="digest_mismatch")
        if man["target"] not in d.formats:
            raise DocAnonError("that destination does not take this file type", code="invalid_request")
        hid, secret = "h" + secrets.token_hex(16), secrets.token_urlsafe(32)
        rec = {"id": hid, "by": actor.id, "case": cid, "document": did, "release": rid, "destination": name, "digest": man["digest"],
               "status": "ready", "created_at": iso(now()), "expires_at": iso(now() + dt.timedelta(minutes=REFERENCE_MINUTES)),
               "secret": hashlib.sha256(secret.encode()).hexdigest() if d.mode == "pull" else None, "receipt": None}
        self._put(rec)
        log.info("handoff=%s created mode=%s", hid[:9], d.mode)
        if d.mode == "push":
            return self.deliver(hid, actor=actor)
        return {**self._public(rec), "reference": f"{hid}.{secret}"}

    def _put(self, rec: dict) -> None:
        self.engine.store.put("handoff", rec["id"], rec, rec["by"])

    def _mine(self, hid: str, actor: Actor) -> dict:
        r = self.engine.store.get("handoff", hid) if re.fullmatch(r"h[0-9a-f]{32}", hid or "") else None
        if r is None or r["by"] != actor.id:
            raise NotFound()
        return r

    @staticmethod
    def _public(r: dict) -> dict:
        return {k: r[k] for k in ("id", "release", "destination", "digest", "status", "created_at", "expires_at", "receipt")}

    def get(self, hid: str, *, actor: Actor) -> dict:
        return self._public(self._mine(hid, actor))

    def collect(self, reference: str, *, actor: Actor) -> tuple[dict, bytes]:
        """For the destination. Wrong audience, used or late: "not found"."""
        hid, _, secret = str(reference or "").partition(".")
        if not re.fullmatch(r"h[0-9a-f]{32}", hid) or self.engine.store.get("handoff", hid) is None:
            raise NotFound(_NOT_VALID)
        with self._lock(hid):
            r = self.engine.store.get("handoff", hid)
            d = self.destinations.get(r["destination"]) if r else None
            if r is None or d is None or d.mode != "pull" or r["status"] != "ready" or d.audience != actor.id \
                    or not hmac.compare_digest(r["secret"], hashlib.sha256(secret.encode()).hexdigest()) or parse(r["expires_at"]) <= now():
                raise NotFound(_NOT_VALID)
            # The right to release stays with the person who made the handoff:
            # a revoked or changed file is gone for the destination too.
            data, man = self._current(r)
            r.update(status="collected", secret="", receipt={"at": iso(now()), "status": "collected"})
            self._put(r)
        log.info("handoff=%s collected", hid[:9])
        return self._envelope(hid, d, man, REFERENCE_MINUTES), data

    def _current(self, r: dict) -> tuple[bytes, dict]:
        c = self.engine.store.get("case", r["case"])
        # The person who offered it must still be allowed to.
        if c is None or r["by"] != c["owner"] and "release" not in c["grants"].get(r["by"], []):
            raise NotFound()
        data, man = self.engine.artifact(r["case"], r["document"], actor=Actor(c["owner"], frozenset({"operator"})), leaving=True)
        if man["artifact_id"] != r["release"]:
            raise Conflict("the file was approved again since - make a new handoff", code="stale_release")
        return data, man

    def deliver(self, hid: str, *, actor: Actor) -> dict:
        """Send, or send again. The receiver drops a repeat by request id."""
        self._mine(hid, actor)
        with self._lock(hid):
            r = self._mine(hid, actor)
            d = self.destinations.get(r["destination"])
            if d is None or d.mode != "push":
                raise NotFound("that destination is not set up here")
            if r["status"] == "delivered":
                return self._public(r)
            data, man = self._current(r)
            answer = _send(d, "/docanon/v1/artifacts", {"envelope": self._envelope(hid, d, man, REFERENCE_MINUTES),
                                                        "data": base64.b64encode(data).decode()}, self._trusted, timeout=60)
            status = {"accepted": "delivered", "duplicate": "delivered", "rejected": "rejected"}.get(answer.get("status"), "failed")
            code = str(answer.get("code") or "")
            r.update(status=status, receipt={"at": iso(now()), "status": status, "code": code if re.fullmatch(r"[a-z_]{0,40}", code) else "other"})
            self._put(r)
        log.info("handoff=%s %s", hid[:9], status)
        return self._public(r)

    def ask_external(self, rid: str, name: str, question: str, expected_digest: str, *, actor: Actor) -> dict:
        """Send approved content and a checked question to the separate
        outbound worker. This process never talks to the provider."""
        d = self.destinations.get(name)
        if d is None or d.mode != "external":
            raise NotFound("that destination is not set up here")
        cid, did = self.engine.find_release(rid, actor=actor)
        data, man = self.engine.artifact(cid, did, actor=actor, leaving=True)
        if man["digest"] != expected_digest:
            raise Conflict("the release is not the one that was confirmed", code="digest_mismatch")
        hits = self.engine.check_outgoing(cid, question, actor=actor)
        if hits:
            raise DocAnonError("the question holds personal information - use the tokens from the file instead", code="question_not_clean")
        hid = "h" + secrets.token_hex(16)
        env = self._envelope(hid, d, man, REFERENCE_MINUTES, {"question_digest": digest(question.encode())})
        log.info("handoff=%s external question chars=%d", hid[:9], len(question))
        a = _send(d, "/v1/ask", {"envelope": env, "data": base64.b64encode(data).decode(), "question": question}, self._trusted, timeout=600)
        if a.get("status") != "answered":
            raise DocAnonError("the outside service did not answer; nothing else was tried", code="external_failed")
        return {"id": hid, "answer": str(a.get("answer") or "")[:1_000_000],
                "notice": "Written by an outside AI service from the approved file. Tokens stay in place until you restore them."}


def _send(d: Destination, path: str, body: dict, trusted, timeout: int) -> dict:
    h = {"Authorization": "Bearer " + Path(d.secret_file).read_text("utf-8").strip()} if d.secret_file else {}
    try:
        r = LocalHTTP(d.url, ca_file=d.ca_file, client_cert=d.client_cert, trusted_internal=trusted).request(
            "POST", path, json=body, headers=h, timeout=(10, timeout))
        a = r.json() if len(r.content) < 4_000_000 else {}
        return a if isinstance(a, dict) else {}
    except EgressDenied:
        return {"status": "failed", "code": "address_not_allowed"}
    except (requests.RequestException, ValueError):
        return {"status": "failed", "code": "no_answer"}
