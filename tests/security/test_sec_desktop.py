"""One section per finding of the 2026-12-24 review. Synthetic data only."""

from __future__ import annotations

import io
import json
import logging
import os
import socket
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

PASS = "correct horse battery"
NAME = "Zelda Quimby"
CANARIES = [NAME, "Zelda", "Quimby", "zelda.q@example.org", "4111111111111111", "roster-Quimby"]


# --------------------------------------------------------------------------- helpers

def app_():
    from app.server import create_app
    a = create_app()
    a.config["TESTING"] = True
    return a


def model(*pairs):
    from app import detector
    return patch.object(detector.llm, "llm_call", return_value=json.dumps(
        [{"text": t, "type": k, "linked_to": None} for t, k in pairs]))


def wait(fn, key):
    for _ in range(200):
        r = fn()
        if r.get(key) or r.get("error"):
            return r
        time.sleep(0.03)
    raise AssertionError(f"timed out waiting for {key}: {r}")


def upload(c, data=b"Hello " + NAME.encode(), name="memo.txt", tags="ALL"):
    r = c.post("/api/anonymize/upload", data={"file": (io.BytesIO(data), name), "tags": tags},
               content_type="multipart/form-data")
    assert r.status_code == 200, r.data
    sid = r.get_json()["session_id"]
    s = wait(lambda: c.get(f"/api/anonymize/{sid}/status").get_json(), "detection_complete")
    assert not s.get("error"), s
    return sid


def confirm(c, sid, **kw):
    r = c.post(f"/api/anonymize/{sid}/confirm", json={"deselected": [], **kw})
    assert r.status_code == 200, r.data
    return wait(lambda: c.get(f"/api/anonymize/{sid}/results").get_json(), "verify_result")


def finished(c, **kw):
    with model((NAME, "PERSON")):
        sid = upload(c, **kw)
        return sid, confirm(c, sid)


@pytest.fixture
def server():
    """A local HTTP server that records what reaches it."""
    seen, reply = [], {"status": 200, "body": b"{}", "headers": {}}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen.append((self.command, self.path, self.rfile.read(int(self.headers.get("Content-Length") or 0))))
            self.send_response(reply["status"])
            for k, v in reply["headers"].items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(reply["body"])))
            self.end_headers()
            self.wfile.write(reply["body"])
        do_POST = do_GET
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}", seen, reply
    s.shutdown()
    s.server_close()


# --------------------------------------------------------------------------- SEC-01 maps

def test_sec01_no_file_on_disk_holds_an_original(isolated_root):
    sid, r = finished(app_().test_client())
    assert r["verify_result"]["passed"]
    for p in isolated_root.rglob("*"):
        if p.is_file():
            data = p.read_bytes()
            assert not any(c.encode() in data for c in CANARIES), p


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_sec01_private_modes(isolated_root):
    sid, _ = finished(app_().test_client())
    for d in ("keys", "output", "uploads", "staging", "restored", "vault"):
        assert stat.S_IMODE((isolated_root / d).stat().st_mode) == 0o700, d
    for p in [*(isolated_root / "keys").iterdir(), *(isolated_root / "vault").iterdir(),
              *(isolated_root / "output").iterdir(), isolated_root / "anonymizer.log"]:
        assert stat.S_IMODE(p.stat().st_mode) == 0o600, p


def _saved():
    from app.key_files import save_key_file
    from app.mapper import EntityRegistry
    reg = EntityRegistry()
    reg.add(NAME, "PERSON")
    return save_key_file("a" * 32, "x.txt", {}, ["PERSON"], reg)


@pytest.mark.parametrize("part", ["body", "wrap", "header", "swapped"])
def test_sec01_a_tampered_key_does_not_open(part):
    from app.key_files import load_key_file
    from docanon.core.errors import DocAnonError
    p = _saved()
    env = json.loads(p.read_text())
    if part == "swapped":                                   # one key file renamed as another
        q = p.with_name("key_" + "b" * 32 + ".key.json")
        p.rename(q)
        p = q
    elif part == "header":
        env["created_at"] = "2020-01-01T00:00:00Z"
    else:
        box = env["wrap"] if part == "wrap" else env.get("body", env)
        ct = next(k for k in box if k.startswith("ct"))
        box[ct] = ("A" if box[ct][0] != "A" else "B") + box[ct][1:]
    if part != "swapped":
        p.write_text(json.dumps(env))
    with pytest.raises(DocAnonError) as e:
        load_key_file(p)
    assert NAME not in str(e.value)


def test_sec01_another_vault_cannot_open_it(isolated_root):
    from app import vaultkeeper
    from app.key_files import import_key_file, load_key_file
    from docanon.core.errors import DocAnonError
    p = _saved()
    (isolated_root / "vault" / "vault.key").unlink()
    vaultkeeper._vault = None
    with pytest.raises(DocAnonError):
        load_key_file(p)
    with pytest.raises(ValueError, match="locked to another computer"):
        import_key_file(p)


def test_sec01_export_needs_its_passphrase_and_an_unchanged_file(tmp_path):
    from app.key_files import export_key_file, import_key_file, load_key_file
    from docanon.core.errors import DocAnonError
    raw = export_key_file(_saved().name, PASS)
    assert NAME.encode() not in raw
    f = tmp_path / "in.json"
    f.write_bytes(raw)
    for pw in ("", "wrong passphrase!"):
        with pytest.raises(DocAnonError):
            import_key_file(f, passphrase=pw)
    assert NAME in load_key_file(import_key_file(f, passphrase=PASS))["replacement_map"]
    env = json.loads(raw)
    env["kdf"]["n"] = 2                                       # a downgrade
    f.write_text(json.dumps(env))
    with pytest.raises(DocAnonError):
        import_key_file(f, passphrase=PASS)


def test_sec01_old_keys_are_encrypted_only_on_an_explicit_yes(isolated_root):
    c = app_().test_client()
    old = isolated_root / "keys" / "memo_key_1a2b.key.json"
    payload = {"session_id": "1", "original_filename": "memo.txt", "replacement_map": {NAME: "[PERSON_3A4F9C2B1D0E]"}}
    old.write_text(json.dumps(payload))
    assert c.get("/api/keys").get_json()["keys"][0]["encrypted"] is False
    assert c.post("/api/keys/migrate", json={}).status_code == 400
    assert old.exists()
    assert c.post("/api/keys/migrate", json={"consent": True}).get_json() == {"encrypted": 1, "failed": 0, "backup": 1}
    keys = c.get("/api/keys").get_json()["keys"]
    assert [k["encrypted"] for k in keys] == [True]
    r = c.post("/api/unanonymize/text", json={"text": "hi [PERSON_3A4F9C2B1D0E]", "keys": [keys[0]["name"]]})
    assert r.get_json()["text"] == f"hi {NAME}"
    backup = isolated_root / "keys" / "plaintext-backup" / old.name
    assert backup.exists(), "the original is kept until a separate yes"
    assert c.post("/api/keys/delete-plaintext", json={}).status_code == 400 and backup.exists()
    assert c.post("/api/keys/delete-plaintext", json={"confirm": True}).get_json() == {"deleted": 1}


def test_sec01_passphrase_vault_locks_and_unlocks(monkeypatch):
    monkeypatch.setenv("DOCANON_VAULT", "passphrase")
    a = app_()
    c = a.test_client()
    assert c.get("/api/vault").get_json()["needs_setup"]
    assert c.post("/api/vault/unlock", json={"passphrase": "short"}).status_code == 400
    assert c.post("/api/vault/unlock", json={"passphrase": PASS}).status_code == 200
    _, r = finished(c)
    assert r["verify_result"]["passed"]
    c.post("/api/vault/lock")
    assert c.get("/api/keys").status_code == 401, "locking ends the browser session too"
    c = a.test_client()
    assert c.get("/api/keys").get_json()["locked"] is True
    assert c.post("/api/unanonymize/text", json={"text": "x", "keys": [r["key_filename"]]}).status_code in (400, 423)
    assert c.post("/api/vault/unlock", json={"passphrase": "not the passphrase"}).status_code in (400, 423)
    c.post("/api/vault/unlock", json={"passphrase": PASS})
    assert len(c.get("/api/keys").get_json()["keys"]) == 1


# --------------------------------------------------------------------------- SEC-02 verification

def test_sec02_a_leftover_value_holds_the_file_until_it_is_answered(monkeypatch, isolated_root):
    from app import pipeline
    monkeypatch.setattr(pipeline, "_backstop", lambda s: None)      # as if detection had missed it
    c = app_().test_client()
    with model((NAME, "PERSON")):
        sid = upload(c, f"{NAME} wrote to other.person@example.org".encode())
        r = confirm(c, sid)
    assert not r["verify_result"]["passed"] and r["verify_result"]["state"] == "REVIEW REQUIRED"
    f = [x for x in r["findings"] if x["type"] == "EMAIL"]
    assert len(f) == 1 and not list((isolated_root / "output").iterdir()) and not r["key_filename"]
    for path in ("download/file", "text"):
        assert c.get(f"/api/anonymize/{sid}/{path}").status_code in (400, 403, 409), path
    for bad in ({"id": f[0]["id"], "action": "allow"}, {"id": f[0]["id"], "action": "allow", "reason": "because"},
                {"id": "nope", "action": "mask"}, {"id": f[0]["id"]}):
        assert c.post(f"/api/anonymize/{sid}/resolve", json={"items": [bad]}).status_code == 400
    assert c.post(f"/api/anonymize/{sid}/resolve",
                  json={"items": [{"id": x["id"], "action": "mask"} for x in r["findings"]]}).status_code == 200
    r = wait(lambda: c.get(f"/api/anonymize/{sid}/results").get_json(), "verify_result")
    assert r["verify_result"]["passed"]
    out = c.get(f"/api/anonymize/{sid}/download/file").data
    assert b"example.org" not in out and b"[EMAIL_" in out


def test_sec02_the_downloaded_bytes_are_the_checked_bytes(isolated_root):
    c = app_().test_client()
    sid, r = finished(c)
    out = isolated_root / "output" / r["output_filename"]
    assert c.get(f"/api/anonymize/{sid}/download/file").data == out.read_bytes()
    out.write_bytes(out.read_bytes() + NAME.encode())
    r = c.get(f"/api/anonymize/{sid}/download/file")
    assert r.status_code == 409 and NAME.encode() not in r.data
    assert c.get(f"/api/anonymize/{sid}/text").status_code == 409


# --------------------------------------------------------------------------- SEC-03 egress

@pytest.mark.parametrize("url", [
    "http://8.8.8.8:11434", "https://8.8.8.8", "http://192.168.1.5:11434", "http://169.254.169.254",
    "http://[::ffff:8.8.8.8]", "http://0.0.0.0:1", "http://u:p@127.0.0.1", "ftp://127.0.0.1", "file:///etc/passwd",
    "http://127.0.0.1@8.8.8.8/", "", "http://"])
def test_sec03_refused_addresses(url):
    from docanon.core.errors import EgressDenied
    from docanon.security.netguard import check_origin
    with pytest.raises(EgressDenied):
        check_origin(url)
    c = app_().test_client()
    r = c.post("/api/endpoints", json={"nickname": "x", "base_url": url, "api_style": "ollama", "model": "m",
                                       "allow_nonlocal": True})
    assert r.status_code == 400


def test_sec03_a_name_with_any_public_address_is_refused(monkeypatch):
    from docanon.core.errors import EgressDenied
    from docanon.security import netguard
    monkeypatch.setattr(netguard.socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ("192.168.1.5", "8.8.8.8")])
    with pytest.raises(EgressDenied):
        netguard.check_origin("https://model.example")


def test_sec03_rebinding_cannot_move_the_connection(monkeypatch, server):
    """The first lookup is checked, and its address is the one connected to."""
    from docanon.core.errors import EgressDenied
    from docanon.security import netguard
    url, seen, _ = server
    port = int(url.rsplit(":", 1)[1])
    answers = iter(["127.0.0.1", "8.8.8.8"])
    real, asked = socket.getaddrinfo, []

    def fake(host, *a, **k):
        if host == "model.example":
            asked.append(host)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (next(answers), port))]
        return real(host, *a, **k)
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    c = netguard.LocalHTTP(f"http://model.example:{port}")
    assert c.request("GET", "/one", timeout=3).status_code == 200
    assert asked == ["model.example"] and seen[0][1] == "/one"
    with pytest.raises(EgressDenied):                         # the next call checks again
        c.request("GET", "/two", timeout=3)
    assert len(seen) == 1


def test_sec03_redirects_and_proxies_are_ignored(monkeypatch, server):
    from docanon.core.errors import EgressDenied
    from docanon.security.netguard import LocalHTTP
    url, seen, reply = server
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    assert LocalHTTP(url).request("GET", "/", timeout=3).status_code == 200
    reply.update(status=307, headers={"Location": f"{url}/elsewhere"})
    with pytest.raises(EgressDenied):
        LocalHTTP(url).request("POST", "/api", json={"text": NAME}, timeout=3)
    assert [s[1] for s in seen] == ["/", "/api"]


def test_sec03_a_whole_run_connects_only_to_loopback(monkeypatch):
    """Canary on the socket itself: any other destination fails the test."""
    real, bad = socket.socket.connect, []

    def connect(self, addr):
        if self.family in (socket.AF_INET, socket.AF_INET6) and addr[0] not in ("127.0.0.1", "::1"):
            bad.append(addr)
            raise OSError("blocked by test")
        return real(self, addr)
    monkeypatch.setattr(socket.socket, "connect", connect)
    c = app_().test_client()
    c.post("/api/endpoints/health", json={})
    sid, r = finished(c)
    c.post("/api/unanonymize/text", json={"text": "x", "keys": [r["key_filename"]]})
    assert bad == []


# --------------------------------------------------------------------------- SEC-04 hidden content

def test_sec04_hidden_docx_content_never_leaves(isolated_root):
    import zipfile
    import docx
    b = io.BytesIO()
    d = docx.Document()
    d.add_paragraph(f"Hello {NAME}")
    d.core_properties.author = "Hidden Quimby-Author"
    d.save(b)
    raw = io.BytesIO()
    with zipfile.ZipFile(b) as src, zipfile.ZipFile(raw, "w") as dst:
        for i in src.infolist():
            dst.writestr(i, src.read(i))
        dst.writestr("customXml/item9.xml", "<x>Hidden Quimby-Custom</x>")
        dst.writestr("word/embeddings/oleObject1.bin", b"Hidden Quimby-Ole")
    c = app_().test_client()
    _, r = finished(c, data=raw.getvalue(), name="memo.docx")
    if r["verify_result"]["passed"]:
        out = (isolated_root / "output" / r["output_filename"]).read_bytes()
        with zipfile.ZipFile(io.BytesIO(out)) as z:
            body = b"".join(z.read(n) for n in z.namelist())
            assert not any("customXml" in n or "embeddings" in n for n in z.namelist())
        assert b"Quimby" not in body
        assert r["coverage"], "what was left out is disclosed"
    else:
        assert not list((isolated_root / "output").iterdir())


# --------------------------------------------------------------------------- SEC-05 publishing

def test_sec05_a_cancel_during_the_check_publishes_nothing(monkeypatch, isolated_root):
    from app import pipeline
    real = pipeline.verify_output
    a = app_()
    c = a.test_client()

    def slow(*args, **kw):
        res = real(*args, **kw)
        c2.post(f"/api/anonymize/{sid}/cancel")            # lands after the check, before publishing
        return res
    c2 = a.test_client()
    monkeypatch.setattr(pipeline, "verify_output", slow)
    with model((NAME, "PERSON")):
        sid = upload(c)
        sess = pipeline.get_session(sid)
        c.post(f"/api/anonymize/{sid}/confirm", json={})
        for _ in range(100):
            if sess.error or sess.verify_result:
                break
            time.sleep(0.03)
    assert sess.error == "this file was cancelled"
    for d in ("output", "staging", "uploads"):
        assert not list((isolated_root / d).iterdir()), d
    assert not list((isolated_root / "keys").glob("*.key.json"))


def test_sec05_nothing_is_reachable_by_name_or_foreign_id(isolated_root):
    c = app_().test_client()
    sid, r = finished(c)
    text = c.get(f"/api/anonymize/{sid}/text").get_json()["text"]
    f = c.post("/api/unanonymize", data={"file": (io.BytesIO(text.encode()), "answer.txt"),
                                         "keys": json.dumps([r["key_filename"]])},
               content_type="multipart/form-data").get_json()
    assert NAME in c.get(f["download_url"]).data.decode()
    for p in (r["output_filename"], f["output_filename"], "../keys/" + r["key_filename"], "%2e%2e%2fanonymizer.log"):
        assert c.get(f"/api/unanonymize/download/{p}").status_code == 404, p
        assert c.get(f"/api/anonymize/{p}/download/file").status_code in (403, 404), p


def test_sec05_parallel_downloads_are_identical():
    from concurrent.futures import ThreadPoolExecutor
    a = app_()
    c = a.test_client()
    sid, _ = finished(c)
    clients = [a.test_client() for _ in range(8)]
    with ThreadPoolExecutor(8) as ex:
        got = list(ex.map(lambda x: x.get(f"/api/anonymize/{sid}/download/file"), clients))
    assert {r.status_code for r in got} == {200} and len({r.data for r in got}) == 1


# --------------------------------------------------------------------------- SEC-06 who may call

def test_sec06_every_route_needs_the_launch_link():
    a = app_()
    c = a.raw_client()
    assert c.get("/").status_code == 401
    assert c.get("/open?t=wrong").status_code == 403 and c.get("/open").status_code == 403
    for rule in a.url_map.iter_rules():
        if rule.endpoint == "static" or rule.rule in ("/open",):
            continue
        path = rule.rule.replace("<", "").replace(">", "")
        for m in rule.methods - {"HEAD", "OPTIONS"}:
            assert c.open(path, method=m).status_code == 401, (m, path)


def test_sec06_the_link_opens_a_session_and_changes_need_the_token():
    import re
    a = app_()
    c = a.raw_client()
    r = c.get(f"/open?t={a.extensions['docanon_gate'].launch}")
    cookie = r.headers["Set-Cookie"]
    assert r.status_code == 302 and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    page = c.get("/")
    csrf = re.search(r'name="csrf" content="([^"]+)"', page.text).group(1)
    assert c.post("/api/vault/lock").status_code == 403
    assert c.post("/api/vault/lock", headers={"X-Docanon-CSRF": "x"}).status_code == 403
    assert c.post("/api/vault/lock", headers={"X-Docanon-CSRF": csrf, "Origin": "http://evil.example"}).status_code == 403
    assert c.get("/", headers={"Host": "evil.example"}).status_code == 403
    assert c.post("/api/vault/lock", headers={"X-Docanon-CSRF": csrf}).status_code == 200
    assert c.get("/").status_code == 401


def test_sec06_headers_and_idle_end(monkeypatch):
    from app import authgate
    a = app_()
    c = a.test_client()
    h = c.get("/").headers
    assert h["Cache-Control"] == "no-store" and "frame-ancestors 'none'" in h["Content-Security-Policy"]
    assert "unsafe-inline" not in h["Content-Security-Policy"].split("script-src")[1].split(";")[0]
    assert h["X-Frame-Options"] == "DENY" and h["Referrer-Policy"] == "no-referrer"
    now = time.monotonic()
    monkeypatch.setattr(authgate.time, "monotonic", lambda: now + authgate.IDLE_S + 1)
    assert c.get("/").status_code == 401


def test_sec06_restore_uses_only_the_chosen_keys():
    c = app_().test_client()
    s1, a = finished(c)
    s2, b = finished(c, data=f"Dear {NAME}".encode())
    assert len(s1) == 32 and int(s1, 16) >= 0
    t1 = c.get(f"/api/anonymize/{s1}/text").get_json()["text"]
    r = c.post("/api/unanonymize/text", json={"text": t1, "keys": [b["key_filename"]]}).get_json()
    assert NAME not in r["text"] and r["report"]["unresolved_count"] == 1
    both = {"text": t1, "keys": [a["key_filename"], b["key_filename"]]}
    r = c.post("/api/unanonymize/text", json=both)
    assert r.status_code == 400 and NAME not in r.text
    assert NAME in c.post("/api/unanonymize/text", json={**both, "approve_multiple": True}).get_json()["text"]


# --------------------------------------------------------------------------- SEC-07 logs and errors

def test_sec07_nothing_personal_in_logs_or_errors(isolated_root, server, monkeypatch):
    """Names in the file name, the content, a malformed file, a server that
    echoes the prompt, and an exception that quotes a cell."""
    url, _, reply = server
    c = app_().test_client()
    shown = []

    def grab(r):
        shown.append(r.get_data(as_text=True))
        return r
    text = f"{NAME} zelda.q@example.org card 4111111111111111"
    finished(c, data=text.encode(), name="roster-Quimby.txt")
    # malformed
    r = grab(c.post("/api/anonymize/upload", data={"file": (io.BytesIO(b"PK\x03\x04" + text.encode()), "roster-Quimby.xlsx")},
                    content_type="multipart/form-data"))
    if r.status_code == 200:
        sid = r.get_json()["session_id"]
        wait(lambda: grab(c.get(f"/api/anonymize/{sid}/status")).get_json(), "detection_complete")
        shown = [s.replace("roster-Quimby.xlsx", "") for s in shown]        # shown back to its owner only
    # an endpoint that echoes the document
    reply.update(status=500, body=json.dumps({"error": f"could not parse: {text}"}).encode())
    ep = c.post("/api/endpoints", json={"nickname": "echo", "base_url": url, "api_style": "ollama", "model": "m"}).get_json()
    c.post(f"/api/endpoints/{ep['endpoint']['id']}/select")
    r = c.post("/api/anonymize/upload", data={"file": (io.BytesIO(text.encode()), "a.txt")}, content_type="multipart/form-data")
    sid = r.get_json()["session_id"]
    assert wait(lambda: grab(c.get(f"/api/anonymize/{sid}/status")).get_json(), "detection_complete").get("error")
    # a parser exception that quotes a cell
    from app import server as srv
    monkeypatch.setattr(srv, "list_recent", lambda: (_ for _ in ()).throw(RuntimeError(text)))
    assert grab(c.get("/api/keys")).status_code == 500
    logging.getLogger("docanon").error("x")
    log = "".join(p.read_text() for p in isolated_root.glob("anonymizer.log*"))
    assert "RuntimeError" in log
    for canary in CANARIES:
        assert canary not in log, canary
        assert not any(canary in s for s in shown), canary


# --------------------------------------------------------------------------- SEC-08 Family Graph

def test_sec08_off_by_default_and_never_called(server):
    from app import familygraph
    c = app_().test_client()
    assert c.get("/api/familygraph").get_json().get("configured") in (False, None)
    with patch.object(familygraph, "_call", side_effect=AssertionError("called")):
        _, r = finished(c, data=f"Student\n{NAME}\n".encode(), name="roster.csv")
    assert r["verify_result"]["passed"]


# --------------------------------------------------------------------------- SEC-09 GitHub

def test_sec09_no_github_code_path_in_a_normal_start():
    a = app_()
    assert not [r.rule for r in a.url_map.iter_rules() if "github" in r.rule]
    assert "github" not in a.test_client().get("/").text.lower()


def test_sec09_even_the_developer_start_takes_synthetic_files_only(monkeypatch):
    monkeypatch.setenv("DOCANON_DEV_GITHUB_EXPORT", "1")
    c = app_().test_client()
    sid, _ = finished(c)
    r = c.post("/api/github/push", json={"session_id": sid, "connection_id": "x"})
    assert r.status_code in (400, 403) and "synthetic" in r.text


def test_sec09_web_edition_says_it_is_not_for_sensitive_data():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    assert "NOT APPROVED FOR SENSITIVE DATA" in (root / "web/index.html").read_text()
    assert "connect-src 'none'" in (root / "netlify.toml").read_text()
