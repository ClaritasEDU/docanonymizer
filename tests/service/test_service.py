"""The service as a stranger, a colleague, an application and an owner see it."""

import json
import re
from pathlib import Path

import pytest

from docanon.service import auth
from tests.core_helpers import steady
from tests.service.helpers import PW, ROSTER, Client, make


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    monkeypatch.setattr(auth, "_N", 2 ** 10)


@pytest.fixture
def app(tmp_path):
    a = make(tmp_path)
    yield a
    a.extensions["docanon"]["stop"].set()


@pytest.fixture
def ann(app):
    return Client(app, "ann")


def test_round_trip(ann):
    cid = ann.ok("POST", "/v1/cases", 201, json={"profile": "academic", "label": "Term 1"})["id"]
    did = ann.upload(cid)
    rv = ann.ok("GET", f"/v1/cases/{cid}/review")
    assert rv["documents"][did]["findings"]
    man = ann.approve(cid, did)
    r = ann("GET", f"/v1/releases/{man['artifact_id']}/artifact")
    assert b"Lee" not in r.data and b"91" in r.data and r.headers["X-Content-Digest"] == man["digest"]
    assert "roster" not in r.headers["Content-Disposition"]
    p = ann.ok("GET", f"/v1/releases/{man['artifact_id']}/prompt")["prompt"]
    assert "Score" in p and "Lee" not in p
    text = ann.ok("POST", "/v1/restorations", json={"case": cid, "text": r.data.decode("utf-8-sig")})
    assert "Ava Lee" in text["text"] and text["report"]["complete"] and text["data_class"] == "restored-personal-data"
    j = ann.ok("POST", f"/v1/restorations/{cid}/file", 202, data=r.data, headers={"X-Document-Name": "answer.csv"})["job"]
    assert ann.wait(j)["result"]["report"]["complete"]
    out = ann("GET", f"/v1/jobs/{j}/output")
    assert b"Ava Lee" in out.data and out.headers["X-Data-Class"] == "restored-personal-data"
    assert ann("GET", f"/v1/jobs/{j}/output").status_code == 404                    # once
    j = ann.wait(ann.ok("POST", "/v1/jobs", 202, json={"intent": "analyze", "case": cid, "operation": {"op": "average", "column": "Score"}})["job"])
    assert j["result"]["results"][0]["value"] == "84.50"
    ann.ok("DELETE", f"/v1/cases/{cid}")
    assert ann("GET", f"/v1/releases/{man['artifact_id']}/artifact").status_code == 404


def test_nothing_without_sign_in(app):
    c = Client(app)
    routes = app.extensions["docanon"]["api"].routes
    assert len(routes) > 40
    for r in routes:
        path = "/v1" + re.sub(r"\{\w+\}", "c" + "0" * 32, r["path"])
        got = c(r["method"], path, json={} if r["body"] is not None else None)
        assert got.status_code == 401, (r["method"], path, got.status_code)
        assert got.json["error"]["code"] == "sign_in_required"
    for h in ({"X-Forwarded-For": "127.0.0.1"}, {"X-User": "ann"}, {"Remote-User": "ann"}, {"Cookie": "__Host-docanon=ann"}):
        assert c("GET", "/v1/cases", headers=h).status_code == 401
    for bad in ("Bearer x", "Bearer t" + "0" * 32 + "." + "a" * 43, "Basic YW5uOng="):
        assert c("GET", "/v1/cases", headers={"Authorization": bad}).status_code == 401
    assert c("GET", "/healthz").data == b"ok\n" and c("GET", "/readyz").data == b"ready\n"


def test_transport_and_host_are_enforced(app, ann):
    assert ann("GET", "/v1/cases", headers={"X-Forwarded-Proto": "http"}).status_code == 403
    assert ann("GET", "/v1/cases", headers={"Host": "evil.test"}).status_code == 403
    assert ann.c.get("/v1/cases", headers=ann.h, base_url=ann.base, environ_overrides={"REMOTE_ADDR": "10.1.2.3"}).status_code == 403
    r = ann("GET", "/v1/cases")
    assert r.headers["Cache-Control"] == "no-store" and "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    r = Client(app)("POST", "/v1/session", json={"user": "ann", "password": PW})
    ck = r.headers["Set-Cookie"]
    assert ck.startswith("__Host-") and all(x in ck for x in ("Secure", "HttpOnly", "SameSite=Strict"))


def test_csrf(ann):
    assert ann("POST", "/v1/cases", json={}, headers={"X-CSRF": ""}).json["error"]["code"] == "csrf"
    assert ann("POST", "/v1/cases", json={}, headers={"Origin": "https://evil.test"}).status_code == 403
    assert ann("POST", "/v1/cases", json={}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_another_users_objects_do_not_exist(app, ann):
    cid = ann.ok("POST", "/v1/cases", 201, json={})["id"]
    r = ann.ok("POST", f"/v1/cases/{cid}/documents", 202, data=ROSTER, headers={"X-Document-Name": "r.csv"})
    ann.wait(r["job"])
    did, jid = r["document"], r["job"]
    rid = ann.approve(cid, did)["artifact_id"]
    bob, root = Client(app, "bob"), Client(app, "root")
    ids = {"cid": cid, "did": did, "rid": rid, "jid": jid}
    n = 0
    for who in (bob, root):
        for x in app.extensions["docanon"]["api"].routes:
            names = re.findall(r"\{(\w+)\}", x["path"])
            if not names or names[0] not in ids or (who is root and x["name"] == "delete_case"):
                continue
            b = {k: {str: "PERSON", list: [], bool: True, int: 1, dict: {}}[t] for k, (t, need, _) in (x["body"] or {}).items() if need}
            got = who(x["method"], "/v1" + x["path"].format(**ids), data=b"x" if x["raw"] else None, headers={"X-Document-Name": "a.csv"},
                      json=None if x["raw"] or x["body"] is None else b)
            assert got.status_code in (403, 404), (x["name"], got.status_code, got.json)
            assert "Lee" not in got.get_data(as_text=True)
            n += 1
    assert n > 40
    assert bob.ok("GET", "/v1/cases") == {"cases": []}
    for body in ({"case": cid, "text": "x"},):
        assert bob("POST", "/v1/restorations", json=body).status_code == 404
    meta = root.ok("GET", "/v1/admin/cases")
    assert meta["cases"][0]["id"] == cid and "label" not in meta["cases"][0]


def test_roles_and_grants(app, ann):
    cid = ann.ok("POST", "/v1/cases", 201, json={})["id"]
    did = ann.upload(cid)
    man = ann.approve(cid, did)
    rita, rob, root = Client(app, "rita"), Client(app, "rob"), Client(app, "root")
    assert rita("POST", "/v1/cases", json={}).status_code == 403
    ann.ok("POST", f"/v1/cases/{cid}/grants", json={"user": "rita", "actions": ["read", "review", "approve", "release"]})
    ann.ok("POST", f"/v1/cases/{cid}/grants", json={"user": "rob", "actions": ["read", "restore"]})
    rita.ok("GET", f"/v1/cases/{cid}/review")
    assert rita("POST", "/v1/restorations", json={"case": cid, "text": "x"}).status_code == 403
    rob.ok("POST", "/v1/restorations", json={"case": cid, "text": "x"})
    assert rob("GET", f"/v1/cases/{cid}/review").status_code == 403
    assert rita("POST", f"/v1/cases/{cid}/grants", json={"user": "bob", "actions": ["read"]}).status_code in (403, 404)
    t = root.ok("POST", "/v1/admin/tokens", 201, json={"label": "reports"})
    app_ = Client(app, token=t["token"])
    path = f"/v1/releases/{man['artifact_id']}/artifact"
    assert app_("GET", path).status_code == 404
    ann.ok("POST", f"/v1/cases/{cid}/grants", json={"user": t["id"], "actions": ["release"]})
    assert b"Lee" not in app_.ok("GET", path)
    assert app_("GET", f"/v1/cases/{cid}/review").status_code == 403
    assert app_("POST", "/v1/restorations", json={"case": cid, "text": "x"}).status_code == 403
    root.ok("DELETE", f"/v1/admin/tokens/{t['id']}")
    assert app_("GET", path).status_code == 401
    for c in (ann, rita, app_):
        assert c("GET", "/v1/admin/users").status_code in (401, 403)
        assert c("POST", "/v1/admin/tokens", json={"label": "x"}).status_code in (401, 403)


def test_accounts(app, ann, monkeypatch):
    root = Client(app, "root")
    assert root("POST", "/v1/admin/users", json={"name": "zed", "password": "short", "roles": ["operator"]}).status_code == 400
    assert root("POST", "/v1/admin/users", json={"name": "zed", "password": PW, "roles": ["service"]}).status_code == 400
    assert root("POST", "/v1/admin/users/root", json={"disabled": True}).status_code == 409
    root.ok("POST", "/v1/admin/users/ann", json={"disabled": True})
    assert ann("GET", "/v1/cases").status_code == 401
    c = Client(app)
    codes = [c("POST", "/v1/session", json={"user": "bob", "password": "wrong"}).status_code for _ in range(9)]
    assert codes[:8] == [401] * 8 and codes[8] == 429
    rob = Client.__new__(Client)
    rob.c, rob.h = app.test_client(), {"X-Forwarded-Proto": "https", "Host": "docs.test", "X-Forwarded-For": "10.0.0.9"}
    r = rob("POST", "/v1/session", json={"user": "rob", "password": PW})
    rob.h["X-CSRF"] = r.json["csrf"]
    rob.ok("GET", "/v1/cases")
    t = auth.time.monotonic()
    monkeypatch.setattr(auth.time, "monotonic", lambda: t + auth.IDLE_S + 1)
    assert rob("GET", "/v1/cases").status_code == 401


def test_idempotency_belongs_to_caller_and_intent(app, ann):
    h = {"Idempotency-Key": "abc-12345"}
    a = ann.ok("POST", "/v1/cases", json={"label": "x"}, headers=h)
    assert ann.ok("POST", "/v1/cases", json={"label": "x"}, headers=h)["id"] == a["id"]
    assert ann("POST", "/v1/cases", json={"label": "y"}, headers=h).json["error"]["code"] == "idempotency_conflict"
    assert Client(app, "bob").ok("POST", "/v1/cases", json={"label": "x"}, headers=h)["id"] != a["id"]
    u = {**h, "Idempotency-Key": "upload-0001", "X-Document-Name": "r.csv"}
    one = ann.ok("POST", f"/v1/cases/{a['id']}/documents", data=ROSTER, headers=u)
    assert ann.ok("POST", f"/v1/cases/{a['id']}/documents", data=ROSTER, headers=u) == one
    assert ann("POST", f"/v1/cases/{a['id']}/documents", data=ROSTER + b"x", headers=u).status_code == 409
    assert len(ann.ok("GET", f"/v1/cases/{a['id']}")["documents"]) == 1


def test_bad_requests_are_refused(ann):
    cid = ann.ok("POST", "/v1/cases", 201, json={})["id"]
    for b in ({"profile": 3}, {"path": "/etc/passwd"}, {"label": "x" * 100}, [], {"retention_days": True}, {"profile": "nope"}):
        assert ann("POST", "/v1/cases", json=b).status_code == 400, b
    for name in ("", "../x.csv", "a%2Fb.csv", "x" * 300 + ".csv", "a%00.csv"):
        assert ann("POST", f"/v1/cases/{cid}/documents", data=b"x", headers={"X-Document-Name": name}).status_code == 400
    assert ann("POST", f"/v1/cases/{cid}/documents", data=b"x", headers={"X-Document-Name": "x.exe"}).status_code == 415
    assert ann("POST", f"/v1/cases/{cid}/documents", data=b"x" * (51 << 20), headers={"X-Document-Name": "x.csv"}).status_code == 413
    for path in ("/v1/cases/../../etc", "/v1/cases/c%2e%2e", "/v1/jobs/x", "/v1/nope", "/workspace/app.py"):
        assert ann("GET", path).status_code in (404, 400), path
    r = ann.ok("POST", f"/v1/cases/{cid}/documents", 202, data=b"%PDF-1.4 Ava Lee broken", headers={"X-Document-Name": "Ava Lee.pdf"})
    j = ann.wait(r["job"])
    assert j["status"] == "error" and "Ava" not in json.dumps(j)
    assert ann("POST", f"/v1/releases/{r['document']}/approve", json={"digest": "sha256:0"}).status_code == 409


def test_a_restart_fails_open_work_and_keeps_approved_files(tmp_path, app, ann):
    cid = ann.ok("POST", "/v1/cases", 201, json={})["id"]
    rid = ann.approve(cid, ann.upload(cid))["artifact_id"]
    from docanon.core.access import Actor
    owner = Actor(app.extensions["docanon"]["accounts"].resolve_user("ann"))
    app.extensions["docanon"]["engine"].add_document(cid, b"Student: Ava Lee", "late.txt", actor=owner)
    again = make(tmp_path)
    assert ann("GET", "/v1/cases").status_code == 200
    new = Client(again, "ann")
    docs = new.ok("GET", f"/v1/cases/{cid}")["documents"]
    assert [d["error"] for d in docs] == [None, "interrupted"]
    assert b"91" in new.ok("GET", f"/v1/releases/{rid}/artifact")
    again.extensions["docanon"]["stop"].set()


def test_cancel_and_queue_limits(tmp_path):
    import threading
    gate = threading.Event()

    class Slow:
        name = "slow"

        def complete(self, p, s=None):
            gate.wait(20)
            return "[]"
    app = make(tmp_path, model=Slow(), workers=1, max_waiting=1)
    c = Client(app, "ann")
    cid = c.ok("POST", "/v1/cases", 201, json={})["id"]
    up = lambda: c("POST", f"/v1/cases/{cid}/documents", data=ROSTER, headers={"X-Document-Name": "r.csv"})
    a, b, full = up(), up(), up()
    assert (a.status_code, b.status_code, full.status_code) == (202, 202, 503) and full.headers["Retry-After"]
    assert len(c.ok("GET", f"/v1/cases/{cid}")["documents"]) == 2
    c.ok("DELETE", f"/v1/jobs/{b.json['job']}")
    c.ok("DELETE", f"/v1/jobs/{a.json['job']}")
    gate.set()
    assert c.wait(a.json["job"])["status"] == "cancelled"
    assert c.ok("GET", f"/v1/cases/{cid}")["documents"] == []
    app.extensions["docanon"]["stop"].set()


def test_logs_and_disk_hold_no_personal_data(tmp_path, app, ann):
    import logging
    from docanon.logs import setup
    root = logging.getLogger("docanon")
    keep = root.handlers[:], root.propagate, root.level
    f = tmp_path / "s.log"
    setup(f, "DEBUG")
    try:
        cid = ann.ok("POST", "/v1/cases", 201, json={"label": "Ava file"})["id"]
        did = ann.upload(cid, name="Ava%20Lee%20roster.csv")
        ann.ok("PUT", "/v1/dictionary", json={"terms": [["PERSON", "Ava Lee"]]})
        man = ann.approve(cid, did)
        ann.ok("POST", "/v1/restorations", json={"case": cid, "text": "[PERSON_" + "A1" * 16 + "] Ava Lee"})
        ann.ok("GET", f"/v1/releases/{man['artifact_id']}/artifact")
    finally:
        root.handlers[:], root.propagate = keep[0], keep[1]
        root.setLevel(keep[2])
    text = f.read_text()
    assert "approved" in text and "[engine]" in text
    for v in ("Ava", "Lee", "example.com", "00123", "roster", PW, "PERSON_"):
        assert v not in steady(text), v
    for p in (tmp_path / "data").rglob("*"):
        assert not p.is_file() or b"Ava Lee" not in p.read_bytes()


def test_openapi_is_current(app, ann):
    f = Path(auth.__file__).parent / "openapi.json"
    assert json.loads(f.read_text()) == ann.ok("GET", "/v1/openapi.json"), "run: python -m tests.service.write_openapi"


def test_settings_refuse_unsafe_starts(tmp_path):
    from docanon.service.app import Settings
    ok = {"DOCANON_DATA_DIR": str(tmp_path / "d"), "DOCANON_VAULT_KEY_FILE": str(tmp_path / "k"), "DOCANON_ALLOWED_HOSTS": "docs.test",
          "DOCANON_TRUSTED_PROXIES": "10.0.0.0/24"}
    assert Settings.from_env(ok).hosts == {"docs.test"}
    for ch in ({"DOCANON_ALLOWED_HOSTS": ""}, {"DOCANON_ALLOWED_HOSTS": "*"}, {"DOCANON_TRUSTED_PROXIES": ""}, {"DOCANON_TRUSTED_PROXIES": "0.0.0.0/0"},
               {"DOCANON_VAULT_KEY_FILE": str(tmp_path / "d" / "k")}, {"DOCANON_VAULT_KEY_FILE": ""}, {"DOCANON_DEV": "1", "DOCANON_BIND": "0.0.0.0:80"},
               {"DOCANON_PARSER_URL": "http://p:1"}):
        with pytest.raises(SystemExit):
            Settings.from_env({**ok, **ch})
