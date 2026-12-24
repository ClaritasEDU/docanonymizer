"""A small client for the service API. Optional: any HTTPS client works.

A person (a script run by staff):

    with Client("https://docs.example.internal", ca_file="ca.pem") as c:
        c.sign_in("ann", password)
        case = c.create_case(profile="general")
        doc = c.add(case, data, "roster.xlsx")
        c.review(case)                                 # questions and findings, for a person to answer
        checked = c.build(doc)                         # {"state", "digest", "issues"}
        release = c.approve(doc, checked["digest"])    # only when the state says ready

Another product, with the token an administrator gave it:

    env, data = Client(url, ca_file=..., token=TOKEN).collect(reference)
    receiver.check(env, data)                          # docanon.connectors.receiver

It connects only to private addresses, over https, and follows no redirect.
Nothing here answers a question or approves on its own.
"""

from __future__ import annotations

import base64
import json
import logging
import time
from typing import Any, Optional
from urllib.parse import quote

import requests

from .core.errors import DocAnonError
from .security.netguard import LocalHTTP

log = logging.getLogger("docanon.client")


class Client:
    def __init__(self, url: str, *, ca_file: Optional[str] = None, token: str = "", timeout_s: int = 120):
        self._http, self._timeout = LocalHTTP(url, ca_file=ca_file), timeout_s
        self._h = {"Authorization": f"Bearer {token}"} if token else {}

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *_) -> None:
        if "Cookie" in self._h:
            try:
                self.call("DELETE", "/session")
            except DocAnonError:
                pass
            self._h = {}

    def call(self, method: str, path: str, body: Any = None, *, data: Optional[bytes] = None, headers: Optional[dict] = None):
        """Any endpoint of /v1. JSON answers come back parsed, files as bytes."""
        try:
            r = self._http.request(method, "/v1" + path, json=body, data=data, headers={**self._h, **(headers or {})}, timeout=self._timeout)
        except requests.RequestException:
            raise DocAnonError("the service cannot be reached", code="service_unavailable") from None
        log.info("%s status=%d", method, r.status_code)
        kind = r.headers.get("Content-Type", "")
        if not r.ok:
            try:
                e = r.json()["error"]
                code, text = str(e["code"]), str(e["message"])
            except (ValueError, KeyError, TypeError):
                code, text = "service_error", f"the service answered with status {r.status_code}"
            raise DocAnonError(text, code=code)
        if method == "POST" and path == "/session":
            self._h = {"Cookie": r.headers["Set-Cookie"].split(";")[0], "X-CSRF": r.json()["csrf"]}
        return json.loads(r.content) if "json" in kind and "attachment" not in r.headers.get("Content-Disposition", "") else r.content

    def sign_in(self, user: str, password: str) -> None:
        self.call("POST", "/session", {"user": user, "password": password})

    def create_case(self, **options) -> str:
        return self.call("POST", "/cases", options)["id"]

    def wait(self, job: str, limit_s: int = 3600) -> dict:
        end, pause = time.monotonic() + limit_s, 0.2
        while time.monotonic() < end:
            j = self.call("GET", f"/jobs/{job}")
            if j["status"] == "done":
                return j
            if j["status"] not in ("queued", "running"):
                e = j.get("error") or {}
                raise DocAnonError(e.get("message") or f"the job ended as {j['status']}", code=e.get("code") or "job_" + j["status"])
            time.sleep(pause)
            pause = min(2.0, pause * 1.3)
        raise DocAnonError("the job is still running", code="timeout")

    def add(self, case: str, data: bytes, name: str) -> str:
        r = self.call("POST", f"/cases/{case}/documents", data=data, headers={"X-Document-Name": quote(name)})
        self.wait(r["job"])
        return r["document"]

    def review(self, case: str) -> dict:
        return self.call("GET", f"/cases/{case}/review")

    def build(self, document: str, target: Optional[str] = None) -> dict:
        return self.call("POST", f"/documents/{document}/build", {"target": target} if target else {})

    def approve(self, document: str, digest: str) -> dict:
        return self.call("POST", f"/releases/{document}/approve", {"digest": digest})

    def artifact(self, release: str) -> bytes:
        return self.call("GET", f"/releases/{release}/artifact")

    def restore_text(self, case: str, text: str) -> dict:
        return self.call("POST", "/restorations", {"case": case, "text": text})

    def collect(self, reference: str) -> tuple[dict, bytes]:
        """For a receiving product: works once. Check the envelope before using the bytes."""
        o = self.call("POST", "/handoffs/collect", {"reference": reference})
        return o["envelope"], base64.b64decode(o["data"])
