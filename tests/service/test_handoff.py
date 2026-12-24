"""Optional handoffs, against pretend applications only."""

import base64
import json
import threading

import pytest

from docanon.connectors.receiver import Receiver, verify_envelope
from docanon.core.errors import DocAnonError
from docanon.service import auth
from examples.mock_receiver import make_server
from tests.core_helpers import steady
from tests.service.helpers import Client, make

SECRET = "r" * 40


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    monkeypatch.setattr(auth, "_N", 2 ** 10)


def approved(c, profile="general"):
    cid = c.ok("POST", "/v1/cases", 201, json={"profile": profile})["id"]
    return cid, c.approve(cid, c.upload(cid))


def config(tmp_path, *dest):
    f = tmp_path / "connectors.json"
    f.write_text(json.dumps({"destinations": list(dest)}))
    return f


def with_push(tmp_path, port):
    (tmp_path / "s").write_text(SECRET)
    return config(tmp_path, {"name": "reports", "mode": "push", "audience": "reports", "url": f"http://127.0.0.1:{port}", "secret_file": str(tmp_path / "s")})


def test_off_by_default(tmp_path):
    c = Client(make(tmp_path), "ann")
    _, man = approved(c)
    assert c.ok("GET", "/v1/info")["destinations"] == []
    for path, b in (("/v1/handoffs", {}), ("/v1/external-analyses", {"question": "x"})):
        r = c("POST", path, json={"release": man["artifact_id"], "destination": "reports", "digest": man["digest"], **b})
        r = c.wait(r.json["job"]) if r.status_code == 202 else r.json
        assert r["error"]["code"] == "not_found"


def test_push_delivers_exact_bytes_once_and_survives_an_outage(tmp_path):
    srv = make_server(None, SECRET)
    app = make(tmp_path, connectors=with_push(tmp_path, srv.server_port))
    c = Client(app, "ann")
    cid, man = approved(c)
    b = {"release": man["artifact_id"], "destination": "reports", "digest": man["digest"]}
    srv.server_close()                                               # the application is down
    h = c.ok("POST", "/v1/handoffs", 201, json=b)
    assert h["status"] == "failed" and h["receipt"]["code"] == "no_answer"
    assert b"Lee" not in c.ok("GET", f"/v1/releases/{man['artifact_id']}/artifact")          # still here to download
    lost = [True]

    def drop():                                                      # accepted, but the answer never arrives
        if lost.pop():
            raise ConnectionResetError
    srv2 = make_server(Receiver("reports", c.ok("GET", "/v1/public-key")["public_key"]), SECRET, before_answer=lambda: drop() if lost else None)
    srv2.handle_error = lambda *a: None
    threading.Thread(target=srv2.serve_forever, daemon=True).start()
    app.extensions["docanon"]["api"].handoffs.destinations["reports"].__dict__["url"] = f"http://127.0.0.1:{srv2.server_port}"
    assert c.ok("POST", f"/v1/handoffs/{h['id']}/retry", json={})["status"] == "failed"
    assert c.ok("POST", f"/v1/handoffs/{h['id']}/retry", json={})["status"] == "delivered"
    assert c.ok("POST", f"/v1/handoffs/{h['id']}/retry", json={})["status"] == "delivered"
    assert len(srv2.files) == 1
    env, data = srv2.files[0]
    assert data == c.ok("GET", f"/v1/releases/{man['artifact_id']}/artifact")
    seen = json.dumps(env) + data.decode()
    for v in (cid, c.ok("GET", f"/v1/cases/{cid}")["documents"][0]["id"]):
        assert v not in seen
    for v in ("Ava", "Lee", "00123", "example.com", "roster"):
        assert v not in steady(seen)
    srv2.shutdown()


def test_the_receiver_refuses_changed_foreign_and_old_files(tmp_path):
    srv = make_server(None, SECRET)
    app = make(tmp_path, connectors=with_push(tmp_path, srv.server_port))
    c = Client(app, "ann")
    key = c.ok("GET", "/v1/public-key")["public_key"]
    srv.server_close()
    srv = make_server(Receiver("reports", key), SECRET)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    app.extensions["docanon"]["api"].handoffs.destinations["reports"].__dict__["url"] = f"http://127.0.0.1:{srv.server_port}"
    _, man = approved(c)
    c.ok("POST", "/v1/handoffs", 201, json={"release": man["artifact_id"], "destination": "reports", "digest": man["digest"]})
    env, data = srv.files[0]
    verify_envelope(env, data, "reports", key)
    e = app.extensions["docanon"]["engine"]
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    other = make(other_dir).extensions["docanon"]["engine"]
    sign = lambda **k: e.sign({**{x: v for x, v in env.items() if x != "signature"}, **k})
    for name, (ev, d, who) in {
        "digest_mismatch": (env, data + b"x", "reports"), "bad_signature": ({**env, "audience": "other"}, data, "other"),
        "wrong_audience": (env, data, "other"), "expired": (sign(expires_at="2020-01-01T00:00:00Z"), data, "reports"),
        "incompatible_schema": (sign(schema="docanon-handoff/2"), data, "reports"), "wrong_data_class": (sign(data_class="restored"), data, "reports"),
        "local_only": (sign(manifest=e.sign({**{k: v for k, v in man.items() if k != "signature"},
                                             "policy": {**man["policy"], "local_only": True}})), data, "reports"),
    }.items():
        with pytest.raises(DocAnonError) as x:
            verify_envelope(ev, d, who, key)
        assert x.value.code == name
    with pytest.raises(DocAnonError):
        verify_envelope(other.sign({k: v for k, v in env.items() if k != "signature"}), data, "reports", key)
    srv.shutdown()


def test_pull_is_one_time_and_for_one_application(tmp_path, monkeypatch):
    app = make(tmp_path)
    acc = app.extensions["docanon"]["accounts"]
    mine, wrong = acc.add_token("reports"), acc.add_token("other")
    from docanon.connectors.handoff import Destination
    app.extensions["docanon"]["api"].handoffs.destinations["reports"] = Destination("reports", "pull", mine["id"])
    c = Client(app, "ann")
    cid, man = approved(c)
    b = {"release": man["artifact_id"], "destination": "reports", "digest": man["digest"]}
    h = c.ok("POST", "/v1/handoffs", 201, json=b)
    get = lambda t, ref: Client(app, token=t["token"])("POST", "/v1/handoffs/collect", json={"reference": ref})
    assert get(wrong, h["reference"]).status_code == 404
    assert get(mine, h["id"] + ".guess").status_code == 404
    assert c("POST", "/v1/handoffs/collect", json={"reference": h["reference"]}).status_code == 404
    r = get(mine, h["reference"])
    verify_envelope(r.json["envelope"], base64.b64decode(r.json["data"]), mine["id"], c.ok("GET", "/v1/public-key")["public_key"])
    assert get(mine, h["reference"]).status_code == 404                           # used
    assert c.ok("GET", f"/v1/handoffs/{h['id']}")["status"] == "collected"
    assert Client(app, "bob")("GET", f"/v1/handoffs/{h['id']}").status_code == 404
    from docanon.connectors import handoff
    late = c.ok("POST", "/v1/handoffs", 201, json=b)
    import datetime as dt
    real = handoff.now
    monkeypatch.setattr(handoff, "now", lambda: real() + dt.timedelta(minutes=11))
    assert get(mine, late["reference"]).status_code == 404
    monkeypatch.setattr(handoff, "now", real)
    gone = c.ok("POST", "/v1/handoffs", 201, json=b)
    c.ok("POST", f"/v1/releases/{man['artifact_id']}/revoke", json={})
    assert get(mine, gone["reference"]).status_code in (403, 409)
    # wrong digest, and a profile that stays home
    _, m2 = approved(c)
    assert c("POST", "/v1/handoffs", json={**b, "release": m2["artifact_id"], "digest": "sha256:0"}).status_code == 409
    _, m3 = approved(c, "payroll_hr")
    r = c("POST", "/v1/handoffs", json={**b, "release": m3["artifact_id"], "digest": m3["digest"]})
    assert r.status_code == 403 and r.json["error"]["code"] == "local_only"


def test_bad_connector_files_stop_the_start(tmp_path):
    base = {"name": "reports", "mode": "pull", "audience": "t1"}
    for d in ({**base, "mode": "webhook"}, {**base, "url": "http://127.0.0.1:1"}, {**base, "name": "../x"}, {**base, "extra": 1},
              {**base, "mode": "push", "url": "http://127.0.0.1:1"}):
        with pytest.raises(DocAnonError):
            make(tmp_path, connectors=config(tmp_path, d))


def test_an_outside_question_carries_only_approved_content(tmp_path):
    from docanon.connectors.outbound import Outbound, make_server as outbound_server, public_https

    class Fake:
        prompts = []

        def ask(self, p):
            self.prompts.append(p)
            return "[PERSON_X] did best"
    (tmp_path / "s").write_text(SECRET)
    app = make(tmp_path)
    c = Client(app, "ann")
    w = Outbound("outside", c.ok("GET", "/v1/public-key")["public_key"], Fake())
    srv = outbound_server(("127.0.0.1", 0), SECRET, w)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    from docanon.connectors.handoff import Destination
    app.extensions["docanon"]["api"].handoffs.destinations["outside"] = Destination(
        "outside", "external", "outside", url=f"http://127.0.0.1:{srv.server_port}", secret_file=str(tmp_path / "s"))
    _, man = approved(c)

    def ask(q, m=man, **k):
        r = c("POST", "/v1/external-analyses", json={"release": m["artifact_id"], "destination": "outside", "digest": m["digest"], "question": q, **k})
        return c.wait(r.json["job"]) if r.status_code == 202 else r.json
    token = "[PERSON_" + c.ok("GET", f"/v1/releases/{man['artifact_id']}/artifact").decode("utf-8-sig").split("[PERSON_")[1][:32] + "]"
    assert ask(f"How did {token} do?")["result"]["answer"] == "[PERSON_X] did best"
    sent = steady(Fake.prompts[0])
    assert "91" in sent and "Lee" not in sent and "00123" not in sent
    for q in ("How did Ava Lee do?", "How did Ava do?", "Write to mia@example.com", "Student 00123?", "Call 512-555-0101"):
        assert ask(q)["error"]["code"] == "question_not_clean", q
    assert ask("Who?", digest="sha256:0")["error"]["code"] == "digest_mismatch"
    _, home = approved(c, "enrollment_iep")
    assert ask("Who?", home)["error"]["code"] == "local_only"
    assert len(Fake.prompts) == 1
    for bad in ("http://api.example.com", "https://127.0.0.1", "https://localhost", "https://u:p@api.example.com"):
        with pytest.raises(DocAnonError):
            public_https(bad)
    srv.shutdown()
