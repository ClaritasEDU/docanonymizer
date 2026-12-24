"""Sign-in for the service. Local accounts and service tokens, kept in the
sealed store. An address on the LAN, a header, or a known id is never a login.

Passwords: scrypt. Tokens: 256 random bits, stored as a digest, with an expiry
and only the `service` role. Sessions live in memory: a restart signs
everybody out.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import logging
import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Optional

from ..core.access import ROLES, Actor
from ..core.errors import Conflict, DocAnonError, NotAuthorized, NotFound
from ..core.release import iso, now, parse

log = logging.getLogger("docanon.auth")
IDLE_S, MAX_S = 30 * 60, 10 * 60 * 60
MIN_PASSWORD = 12
_USER = re.compile(r"[a-z0-9][a-z0-9._-]{1,39}")
_N, _R, _P = 2 ** 15, 8, 1


class SignInFailed(DocAnonError):
    """Wrong name or password."""
    code = "sign_in_failed"


class TooMany(DocAnonError):
    """Too many requests. Wait a moment."""
    code = "too_many_requests"


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P, maxmem=128 * _N * _R * 2, dklen=32)


@dataclass
class Session:
    user: str
    csrf: str
    started: float
    seen: float
    mark: str = ""                       # changes with the password, also when the CLI resets it


class RateLimit:
    """`n` events per `per` seconds for a key. In memory, bounded."""

    def __init__(self, n: int, per: float):
        self.n, self.per, self._d, self._lock = n, per, {}, threading.Lock()

    def hit(self, key: str) -> None:
        t = time.monotonic()
        with self._lock:
            if len(self._d) > 10_000:
                self._d = {k: v for k, v in self._d.items() if v and t - v[-1] < self.per}
            q = [x for x in self._d.get(key, []) if t - x < self.per]
            if len(q) >= self.n:
                self._d[key] = q
                raise TooMany()
            self._d[key] = q + [t]

    def clear(self, key: str) -> None:
        with self._lock:
            self._d.pop(key, None)


class Accounts:
    def __init__(self, store):
        self.store = store
        self._sessions: dict[str, Session] = {}
        self._lock = threading.RLock()
        self._tries = RateLimit(8, 300)
        # Higher: behind some load balancers a whole office has one address.
        self._peers = RateLimit(60, 300)
        self._decoy = secrets.token_bytes(16)

    # ---- users
    def users(self) -> list[dict]:
        out = []
        for u in self.store.ids("user"):
            r = self.store.get("user", u)
            out.append({"name": r["name"], "roles": r["roles"], "disabled": r["disabled"], "created_at": r["created_at"]})
        return out

    @staticmethod
    def _id(name: str) -> str:
        return "u" + hashlib.sha256(name.encode()).hexdigest()[:32]

    def add_user(self, name: str, password: str, roles: list[str]) -> None:
        name = (name or "").strip().lower()
        if not _USER.fullmatch(name):
            raise DocAnonError("a user name is 2 to 40 letters, digits, dots or dashes", code="invalid_request")
        self._check(password, roles)
        with self._lock:
            if self.store.get("user", self._id(name)):
                raise Conflict("that user already exists")
            salt = secrets.token_bytes(16)
            self.store.put("user", self._id(name), {
                "name": name, "roles": sorted(set(roles)), "disabled": False, "created_at": iso(now()),
                "salt": base64.b64encode(salt).decode(), "hash": base64.b64encode(_hash(password, salt)).decode()})
        log.info("user added roles=%s", ",".join(sorted(set(roles))))

    @staticmethod
    def _check(password: Optional[str], roles: Optional[list[str]]) -> None:
        if password is not None and (not isinstance(password, str) or not MIN_PASSWORD <= len(password) <= 256):
            raise DocAnonError(f"the password must have {MIN_PASSWORD} characters or more", code="invalid_request")
        if roles is not None and (not isinstance(roles, list) or not roles or not set(roles) <= set(ROLES) - {"service"}):
            raise DocAnonError("choose valid roles", code="invalid_request")

    def change_user(self, name: str, *, password: Optional[str] = None, roles: Optional[list[str]] = None,
                    disabled: Optional[bool] = None) -> None:
        self._check(password, roles)
        with self._lock:
            u = self.store.get("user", self._id(name))
            if u is None:
                raise NotFound()
            if password is not None:
                salt = secrets.token_bytes(16)
                u.update(salt=base64.b64encode(salt).decode(), hash=base64.b64encode(_hash(password, salt)).decode())
            if roles is not None:
                u["roles"] = sorted(set(roles))
            if disabled is not None:
                u["disabled"] = bool(disabled)
            admins = [x for x in self.users() if "administrator" in x["roles"] and not x["disabled"] and x["name"] != name]
            if not admins and not ("administrator" in u["roles"] and not u["disabled"]):
                raise Conflict("the last administrator cannot be removed")
            self.store.put("user", self._id(name), u)
            for k in [k for k, s in self._sessions.items() if s.user == name]:
                del self._sessions[k]
        log.info("user changed password=%s roles=%s disabled=%s", password is not None, roles is not None, disabled)

    # ---- sessions
    def sign_in(self, name: str, password: str, peer: str) -> tuple[str, Session]:
        name = str(name or "").strip().lower()[:64]
        # Per account and per address: a guesser cannot lock everyone out by
        # name alone from one address, nor try many names quickly.
        self._peers.hit(peer)
        self._tries.hit(f"n|{name}|{peer}")
        u = self.store.get("user", self._id(name))
        salt = base64.b64decode(u["salt"]) if u else self._decoy
        good = hmac.compare_digest(_hash(str(password or "")[:256], salt), base64.b64decode(u["hash"]) if u else b"\0" * 32)
        if not good or not u or u["disabled"]:
            log.warning("sign-in failed")
            raise SignInFailed()
        self._tries.clear(f"n|{name}|{peer}")
        t = time.monotonic()
        sid, s = secrets.token_urlsafe(32), Session(name, secrets.token_urlsafe(32), t, t, u["hash"])
        with self._lock:
            self._sessions[sid] = s
        log.info("signed in")
        return sid, s

    def session(self, sid: Optional[str]) -> Optional[tuple[Session, Actor]]:
        t = time.monotonic()
        with self._lock:
            s = self._sessions.get(sid or "")
            if s is None:
                return None
            if t - s.seen > IDLE_S or t - s.started > MAX_S:
                del self._sessions[sid]
                return None
            u = self.store.get("user", self._id(s.user))
            if u is None or u["disabled"] or u["hash"] != s.mark:
                del self._sessions[sid]
                return None
            s.seen = t
            return s, Actor(self._id(s.user), frozenset(u["roles"]))

    def sign_out(self, sid: Optional[str]) -> None:
        with self._lock:
            self._sessions.pop(sid or "", None)

    # ---- service tokens
    def add_token(self, label: str, days: int = 90) -> dict:
        if not isinstance(days, int) or not 1 <= days <= 365:
            raise DocAnonError("a token lasts between 1 and 365 days", code="invalid_request")
        tid, secret = "t" + secrets.token_hex(16), secrets.token_urlsafe(32)
        exp = iso(now() + dt.timedelta(days=days))
        self.store.put("token", tid, {"digest": hashlib.sha256(secret.encode()).hexdigest(), "label": str(label)[:80],
                                      "expires_at": exp, "created_at": iso(now())})
        log.info("service token added id=%s days=%d", tid[:9], days)
        return {"id": tid, "token": f"{tid}.{secret}", "expires_at": exp}

    def tokens(self) -> list[dict]:
        return [{"id": t, **{k: v for k, v in self.store.get("token", t).items() if k != "digest"}} for t in self.store.ids("token")]

    def revoke_token(self, tid: str) -> None:
        if not re.fullmatch(r"t[0-9a-f]{32}", tid or "") or not self.store.delete("token", tid):
            raise NotFound()
        log.info("service token revoked id=%s", tid[:9])

    def bearer(self, header: str) -> Actor:
        m = re.fullmatch(r"Bearer (t[0-9a-f]{32})\.([\w-]{20,64})", header or "")
        t = self.store.get("token", m[1]) if m else None
        if t is None or not hmac.compare_digest(t["digest"], hashlib.sha256(m[2].encode()).hexdigest()) \
                or parse(t["expires_at"]) <= now():
            raise NotAuthorized("the token is not valid", code="bad_token")
        return Actor(m[1], frozenset({"service"}))

    def resolve_user(self, name: str) -> str:
        """The id to grant a case to: a user name or a token id."""
        name = str(name or "").strip().lower()
        if re.fullmatch(r"t[0-9a-f]{32}", name) and self.store.get("token", name):
            return name
        if self.store.get("user", self._id(name)):
            return self._id(name)
        raise NotFound()
