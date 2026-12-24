import base64
import os
import time
from pathlib import Path

from docanon import Anonymizer
from docanon.security.vault import FileKey, SealedStore, Vault
from docanon.service.app import Settings, create_app
from tests.core_helpers import StubModel

ROSTER = b"Student,Student ID,Parent Email,Score\nAva Lee,00123,mia@example.com,91\nNoah Lee,00124,omar@example.com,78\n"
PW = "correct horse battery"


class Client:
    """A signed-in browser: cookie, CSRF, same origin."""
    base = "https://docs.test"

    def __init__(self, app, user=None, token=None):
        self.c, self.h = app.test_client(), {"X-Forwarded-Proto": "https", "Host": "docs.test"}
        if token:
            self.h["Authorization"] = f"Bearer {token}"
        if user:
            r = self("POST", "/v1/session", json={"user": user, "password": PW})
            assert r.status_code == 200, r.json
            self.h["X-CSRF"] = r.json["csrf"]

    def __call__(self, method, path, headers=None, **kw):
        return self.c.open(path, method=method, base_url=self.base, headers={**self.h, **(headers or {})}, **kw)

    def ok(self, method, path, code=None, **kw):
        r = self(method, path, **kw)
        assert r.status_code == code if code else r.status_code < 300, (r.status_code, r.get_data(as_text=True)[:500])
        return r.json if r.is_json else r.data

    def wait(self, jid):
        for _ in range(600):
            j = self.ok("GET", f"/v1/jobs/{jid}")
            if j["status"] in ("done", "error", "cancelled"):
                return j
            time.sleep(0.02)
        raise AssertionError("job did not finish")

    def upload(self, cid, data=ROSTER, name="roster.csv", **kw):
        r = self.ok("POST", f"/v1/cases/{cid}/documents", 202, data=data, headers={"X-Document-Name": name, **kw})
        assert self.wait(r["job"])["status"] == "done"
        return r["document"]

    def approve(self, cid, did):
        self.ok("POST", f"/v1/cases/{cid}/decisions", json={"action": "leave_unknown"})
        b = self.ok("POST", f"/v1/documents/{did}/build", json={})
        assert b["state"] == "READY FOR APPROVED AI", b["issues"]
        return self.ok("POST", f"/v1/releases/{did}/approve", 201, json={"digest": b["digest"]})


def make(tmp_path: Path, *, model=None, connectors="", data="data", **kw):
    key = tmp_path / "vault.key"
    if not key.exists():
        key.write_text(base64.b64encode(os.urandom(32)).decode())
    s = Settings(data_dir=tmp_path / data, key_file=key, hosts=frozenset({"docs.test"}), proxies=(__import__("ipaddress").ip_network("127.0.0.1/32"),),
                 connectors_file=str(connectors), **kw)
    e = Anonymizer(store=SealedStore(s.data_dir / "cases", Vault(FileKey(key))), isolate=False,
                   model=model or StubModel([("Ava Lee", "PERSON"), ("Noah Lee", "PERSON")]))
    app = create_app(s, e)
    acc = app.extensions["docanon"]["accounts"]
    if not acc.users():
        for n, roles in (("root", ["administrator"]), ("ann", ["operator"]), ("bob", ["operator"]), ("rita", ["reviewer"]), ("rob", ["restorer"])):
            acc.add_user(n, PW, roles)
    return app
