"""Who may talk to this app: only the browser that opened the launch link.

Every start creates a random launch secret, printed once in the terminal as a
link. Opening it sets a session cookie (HttpOnly, SameSite=Strict). Requests
that change something also need a CSRF token that only our own page can read.
Another page, another program guessing the port, or another user of this
computer has neither.
"""

from __future__ import annotations

import hmac
import secrets
import threading
import time

COOKIE = "docanon_session"
HEADER = "X-Docanon-CSRF"
IDLE_S = 60 * 60          # a session with no real activity for this long ends


class Gate:
    def __init__(self):
        self.launch = secrets.token_urlsafe(32)
        self._sessions: dict[str, list] = {}       # cookie -> [csrf, last activity]
        self._lock = threading.Lock()

    def open_session(self) -> tuple[str, str]:
        cookie, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self._lock:
            self._sessions[cookie] = [csrf, time.monotonic()]
        return cookie, csrf

    def enter(self, token: str) -> str | None:
        """Exchange the launch secret for a cookie."""
        if token and hmac.compare_digest(token.encode(), self.launch.encode()):
            return self.open_session()[0]
        return None

    def csrf(self, cookie: str | None) -> str | None:
        with self._lock:
            s = self._sessions.get(cookie or "")
            if s is None:
                return None
            if time.monotonic() - s[1] > IDLE_S:
                del self._sessions[cookie]
                return None
            return s[0]

    def touch(self, cookie: str) -> None:
        with self._lock:
            if cookie in self._sessions:
                self._sessions[cookie][1] = time.monotonic()

    def csrf_ok(self, cookie: str | None, sent: str | None) -> bool:
        want = self.csrf(cookie)
        return bool(want and sent and hmac.compare_digest(want.encode(), sent.encode()))

    def close_all(self) -> None:
        with self._lock:
            self._sessions.clear()
