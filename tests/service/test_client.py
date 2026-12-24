"""The client library against a running service, over a real connection."""
import base64
import os
import socket
import threading

import pytest

from docanon import Anonymizer
from docanon.client import Client
from docanon.connectors.handoff import Destination
from docanon.connectors.receiver import Receiver
from docanon.core.errors import DocAnonError
from docanon.security.vault import FileKey, SealedStore, Vault
from docanon.service import auth
from docanon.service.app import Settings, create_app
from tests.core_helpers import StubModel
from tests.service.helpers import PW, ROSTER


@pytest.fixture
def live(tmp_path, monkeypatch):
    from waitress.server import create_server
    monkeypatch.setattr(auth, "_N", 2 ** 10)
    key = tmp_path / "k"
    key.write_text(base64.b64encode(os.urandom(32)).decode())
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    st = Settings(data_dir=tmp_path / "d", key_file=key, hosts=frozenset({"127.0.0.1"}), dev=True, bind=f"127.0.0.1:{port}")
    e = Anonymizer(store=SealedStore(st.data_dir / "cases", Vault(FileKey(key))), isolate=False, model=StubModel([("Ava Lee", "PERSON"), ("Noah Lee", "PERSON")]))
    app = create_app(st, e)
    app.extensions["docanon"]["accounts"].add_user("ann", PW, ["operator"])
    srv = create_server(app, host="127.0.0.1", port=port)
    threading.Thread(target=srv.run, daemon=True).start()
    yield app, f"http://127.0.0.1:{port}"
    srv.close()
    app.extensions["docanon"]["stop"].set()


def test_from_file_to_restored_answer(live):
    app, url = live
    with Client(url) as c:
        with pytest.raises(DocAnonError) as x:
            c.create_case()
        assert x.value.code in ("not_authenticated", "not_authorized", "sign_in_required")
        c.sign_in("ann", PW)
        case = c.create_case(profile="general")
        doc = c.add(case, ROSTER, "r\u00f3ster.csv")
        assert len(c.review(case)["people"]) == 2
        b = c.build(doc)
        assert b["state"] == "READY FOR APPROVED AI"
        with pytest.raises(DocAnonError):
            c.approve(doc, "sha256:0")
        rel = c.approve(doc, b["digest"])["artifact_id"]
        out = c.artifact(rel)
        assert isinstance(out, bytes) and b"Ava" not in out
        code = out.decode("utf-8-sig").splitlines()[1].split(",")[0]
        assert "Ava Lee" in c.restore_text(case, f"{code} leads")["text"]
        with pytest.raises(DocAnonError):
            c.add(case, b"PK\x03\x04", "bad.xlsx")

        tok = app.extensions["docanon"]["accounts"].add_token("reports")
        app.extensions["docanon"]["api"].handoffs.destinations["reports"] = Destination("reports", "pull", tok["id"])
        h = c.call("POST", "/handoffs", {"release": rel, "destination": "reports", "digest": b["digest"]})
        other = Client(url, token=tok["token"])
        env, data = other.collect(h["reference"])
        assert data == out and Receiver(tok["id"], c.call("GET", "/public-key")["public_key"]).check(env, data) == "accepted"
        with pytest.raises(DocAnonError):
            other.collect(h["reference"])
        with pytest.raises(DocAnonError):
            other.review(case)
    with pytest.raises(DocAnonError):
        c.review(case)


def test_only_private_addresses():
    with pytest.raises(DocAnonError):
        Client("https://93.184.216.34").call("GET", "/info")
    with pytest.raises(DocAnonError):
        Client("http://10.1.2.3").call("GET", "/info")
