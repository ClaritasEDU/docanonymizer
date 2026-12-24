"""The workspace inside the desktop app has the desktop's locks on it."""

import json

import pytest

from tests.service.helpers import ROSTER


@pytest.fixture
def client():
    from app.server import create_app
    return create_app().test_client()


def test_v1_needs_the_launch_link_and_csrf(client):
    stranger = client.application.raw_client()
    for p in ("/v1/cases", "/v1/session", "/workspace", "/v1/info"):
        assert stranger.get(p).status_code == 401, p
    assert stranger.post("/v1/cases", json={}).status_code in (401, 403)
    assert client.post("/v1/cases", json={}, headers={"X-Docanon-CSRF": "x"}).status_code == 403


def test_round_trip_and_storage(client, monkeypatch):
    import time

    import app.workspace as w
    monkeypatch.setattr(w, "llm_call", lambda p, schema=None: json.dumps([{"text": n, "type": "PERSON"} for n in ("Ava Lee", "Noah Lee") if n in p]))
    s = client.get("/v1/session").json
    assert s["csrf_header"] == "X-Docanon-CSRF" and s["roles"] == ["operator"]
    cid = client.post("/v1/cases", json={}).json["id"]
    r = client.post(f"/v1/cases/{cid}/documents", data=ROSTER, headers={"X-Document-Name": "r.csv"}).json
    for _ in range(300):
        j = client.get(f"/v1/jobs/{r['job']}").json
        if j["status"] not in ("queued", "running"):
            break
        time.sleep(0.05)
    assert j["status"] == "done", j
    client.post(f"/v1/cases/{cid}/decisions", json={"action": "leave_unknown"})
    b = client.post(f"/v1/documents/{r['document']}/build", json={}).json
    m = client.post(f"/v1/releases/{r['document']}/approve", json={"digest": b["digest"]}).json
    data = client.get(f"/v1/releases/{m['artifact_id']}/artifact").data
    assert b"Lee" not in data
    assert "Ava Lee" in client.post("/v1/restorations", json={"case": cid, "text": data.decode("utf-8-sig")}).json["text"]
    from app.config import VAULT_DIR
    assert not any(b"Ava Lee" in p.read_bytes() for p in VAULT_DIR.rglob("*") if p.is_file())
    assert "destinations" in client.get("/v1/info").json and client.get("/v1/info").json["destinations"] == []
    assert client.post("/v1/handoffs", json={}).status_code == 404
