"""One test per finding of the independent security review (2026-12-24)."""

import base64
import json
import threading

import pytest

from docanon import Anonymizer, verify_release
from docanon.core.errors import DocAnonError, ReleaseBlocked, VaultError
from docanon.security import vault as V
from docanon.security.vault import SealedStore, StaticKey, Vault
from docanon.service import auth
from tests.core_helpers import StubModel, engine, release
from tests.service.helpers import PW, ROSTER, Client, make

PASS = "a long enough passphrase"


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    monkeypatch.setattr(auth, "_N", 2 ** 10)


@pytest.fixture
def app(tmp_path):
    a = make(tmp_path)
    yield a
    a.extensions["docanon"]["stop"].set()


def case(c, **kw):
    return c.ok("POST", "/v1/cases", 201, json=kw)["id"]


def test_a_word_masked_while_a_file_is_read_is_masked_in_that_file():
    go, reading = threading.Event(), threading.Event()

    class Slow(StubModel):
        def complete(self, prompt, schema=None):
            reading.set()
            go.wait(10)
            return "[]"
    e = engine(model=Slow())
    cid = e.create_case()
    data = b"The Zorblaxia grant was renewed."
    did = e.add_document(cid, data, "n.txt")
    t = threading.Thread(target=e.process, args=(cid, did, data))
    t.start()
    reading.wait(10)
    e.mask(cid, "Zorblaxia", "ORG")
    go.set()
    t.join(20)
    out, _ = release(e, cid, did)
    assert b"Zorblaxia" not in out


def bundle(e, cid, change):
    b = V.import_sealed(e.export_case(cid, PASS), PASS, "case")
    change(b)
    return V.export_sealed(b, PASS, "case")


@pytest.mark.parametrize("change", [
    lambda b: b["case"].update(docs={k: "x" for k in b["case"]["docs"]}),
    lambda b: b["case"].update(tokens=[]),
    lambda b: b["case"].update(decisions=[{"mentions": 3}]),
    lambda b: b["case"].update(expires_at="soon"),
    lambda b: b["case"].update(terms=[["PERSON"]]),
    lambda b: [r["found"].append({"loc": "nowhere", "start": 0, "end": 3, "text": "x", "type": "PERSON", "source": "names"}) for r in b["records"].values()],
    lambda b: [r["ir"].update(sections="x") for r in b["records"].values()],
    lambda b: [r.update(lineage=None, ir={"family": "text"}) for r in b["records"].values()],
])
def test_a_bad_bundle_leaves_nothing_behind(change):
    e = engine()
    cid = e.create_case()
    e.run(cid, ROSTER, "roster.csv")
    raw = bundle(e, cid, change)
    e2 = engine()
    with pytest.raises(DocAnonError):
        e2.import_case(raw, PASS)
    assert not [k for k in e2.store.d if k[0] != "system"]


def test_one_damaged_case_does_not_stop_the_start_or_the_others():
    e = engine()
    cid = e.create_case()
    did = e.run(cid, ROSTER, "roster.csv")
    _, man = release(e, cid, did)
    e.store.put("case", "c" + "0" * 32, {"id": "c" + "0" * 32, "docs": {"d": "x"}})
    assert e.recover() == 0 and e.expire() == 0
    assert e.find_release(man["artifact_id"]) == (cid, did)


def test_an_approval_does_not_travel_with_a_bundle():
    e = engine()
    cid = e.create_case()
    did = e.run(cid, ROSTER, "roster.csv")
    _, man = release(e, cid, did)

    def forge(b):
        for d in b["case"]["docs"].values():
            d.update(status="approved", release="r" + "1" * 32)
        for r in b["records"].values():
            r["artifact"] = {"id": "r" + "1" * 32, "data": base64.b64encode(ROSTER).decode(), "manifest": man}
    new = e.import_case(bundle(e, cid, forge), PASS)
    d2 = e.case(new)["documents"][0]
    assert d2["status"] == "review" and not d2["release"]
    with pytest.raises(ReleaseBlocked):
        e.artifact(new, d2["id"])
    assert e.find_release(man["artifact_id"]) == (cid, did)               # the original is still the one found
    release(e, new, d2["id"])                                             # and the copy can be approved again


def test_stored_bytes_need_a_signature_from_here():
    e = engine()
    cid = e.create_case()
    did = e.run(cid, ROSTER, "roster.csv")
    _, man = release(e, cid, did)
    from docanon.core.release import Signer, digest
    forged = Signer().sign({**{k: v for k, v in man.items() if k != "signature"}, "digest": digest(ROSTER)})
    e.store.put("artifact", did, {"id": man["artifact_id"], "data": base64.b64encode(ROSTER).decode(), "manifest": forged})
    with pytest.raises(ReleaseBlocked):
        e.artifact(cid, did)
    with pytest.raises(DocAnonError):
        verify_release(forged, ROSTER, e.public_key())


def test_an_interrupted_key_rotation_can_be_finished(tmp_path, monkeypatch):
    old, new = StaticKey(), StaticKey()
    s = SealedStore(tmp_path, Vault(old))
    for i in range(6):
        s.put("case", f"c{i}", {"n": i})
    real, n = V.write_private, []

    def full(p, b):
        n.append(1)
        if len(n) == 4:
            raise OSError("disk full")
        real(p, b)
    monkeypatch.setattr(V, "write_private", full)
    with pytest.raises(OSError):
        s.rotate(new)
    monkeypatch.setattr(V, "write_private", real)
    with pytest.raises(VaultError):
        SealedStore(tmp_path, Vault(StaticKey())).rotate(StaticKey())      # neither key: nothing is touched
    assert SealedStore(tmp_path, Vault(old)).rotate(new) == 6
    assert [SealedStore(tmp_path, Vault(new)).get("case", f"c{i}")["n"] for i in range(6)] == list(range(6))


def test_large_bodies_are_refused_before_they_are_parsed(app):
    c = Client(app)
    big = b"[" + b"[]," * 400_000 + b"[]]"
    assert c("POST", "/v1/session", data=big).status_code == 413
    assert c("POST", "/v1/cases", data=big).status_code == 401
    ann = Client(app, "ann")
    assert ann("POST", "/v1/cases", data=big * 4).status_code == 413


def test_a_giant_exponent_is_not_a_number():
    e = Anonymizer(model=StubModel(), isolate=False)
    cid = e.create_case()
    did = e.run(cid, b"Item,Score\nA,1e400000000\nB,2\n", "n.csv")
    release(e, cid, did)
    r = e.calculate(cid, {"op": "max", "column": "Score"})
    assert r["results"][0]["value"] == "2" and len(json.dumps(r)) < 5000


def test_a_restored_file_goes_with_the_right_to_it(app):
    ann, rob = Client(app, "ann"), Client(app, "rob")
    cid = case(ann, label="Ava's term")
    did = ann.upload(cid)
    out = ann.approve(cid, did)
    data = ann("GET", f"/v1/releases/{out['artifact_id']}/artifact").data
    ann.ok("POST", f"/v1/cases/{cid}/grants", json={"user": "rob", "actions": ["read", "restore"]})

    def ask():
        j = rob.ok("POST", f"/v1/restorations/{cid}/file", 202, data=data, headers={"X-Document-Name": "a.csv"})["job"]
        rob.wait(j)
        return j
    j1 = ask()
    ann.ok("POST", f"/v1/cases/{cid}/grants", json={"user": "rob", "actions": []})
    assert rob("GET", f"/v1/jobs/{j1}/output").status_code == 404 and rob("GET", f"/v1/jobs/{j1}").status_code == 404
    ann.ok("POST", f"/v1/cases/{cid}/grants", json={"user": "rob", "actions": ["read", "restore"]})
    j2 = ask()
    ann.ok("DELETE", f"/v1/cases/{cid}")
    assert rob("GET", f"/v1/jobs/{j2}/output").status_code == 404


def test_deleting_a_case_deletes_its_remembered_answers(app):
    ann, store = Client(app, "ann"), app.extensions["docanon"]["engine"].store
    cid = ann.ok("POST", "/v1/cases", 201, json={"label": "Ava's term"}, headers={"Idempotency-Key": "make-a-case-1"})["id"]
    assert store.ids("idempotency")
    ann.ok("DELETE", f"/v1/cases/{cid}")
    assert not store.ids("idempotency")


def test_a_service_token_cannot_take_a_file_that_must_stay(app):
    ann = Client(app, "ann")
    cid = case(ann, profile="enrollment_iep")
    man = ann.approve(cid, ann.upload(cid))
    t = Client(app, "root").ok("POST", "/v1/admin/tokens", 201, json={"label": "app"})
    ann.ok("POST", f"/v1/cases/{cid}/grants", json={"user": t["id"], "actions": ["release"]})
    r = Client(app, token=t["token"])("GET", f"/v1/releases/{man['artifact_id']}/artifact")
    assert r.status_code >= 400 and r.json["error"]["code"] == "local_only"
    assert ann("GET", f"/v1/releases/{man['artifact_id']}/artifact").status_code == 200


def test_a_parser_cannot_write_its_own_words_into_the_log():
    from docanon.workers.isolated import raise_code
    with pytest.raises(DocAnonError) as x:
        raise_code("ava_lee\nfake log line", "Ava Lee")
    assert x.value.code == "unreadable_document" and "Ava" not in str(x.value)


def test_a_password_reset_from_the_command_line_ends_sessions(app):
    ann = Client(app, "ann")
    auth.Accounts(app.extensions["docanon"]["engine"].store).change_user("ann", password=PW + "2")
    assert ann("GET", "/v1/cases").status_code == 401


def test_one_guesser_does_not_lock_the_office_out(app):
    c = Client(app)
    for _ in range(12):
        c("POST", "/v1/session", json={"user": "mallory", "password": "x" * 12})
    assert c("POST", "/v1/session", json={"user": "ann", "password": PW}).status_code == 200
