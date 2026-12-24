"""The example host, the CLI, backups and the optional directory lookup."""

import base64
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from docanon import Actor, Anonymizer, DocAnonError
from docanon import cli
from tests.core_helpers import StubModel

ROOT = Path(__file__).resolve().parents[2]


def test_the_example_host_runs_alone(tmp_path):
    r = subprocess.run([sys.executable, "-m", "examples.host_app.app"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "restored answer: Summary of Customer: Ava Example" in r.stdout and "the AI saw: Customer: [PERSON_" in r.stdout


def test_a_host_user_cannot_use_another_ones_case(tmp_path):
    from examples.host_app.app import HelpDesk
    d = HelpDesk(str(tmp_path / "h.db"), os.urandom(32), StubModel([]), lambda b: "")
    t = d.start("u1", b"Customer: Ava Example", "t.txt")
    with pytest.raises(DocAnonError) as e:
        d.anon.review(t["case"], actor=Actor("u2"))
    assert e.value.code == "not_found"
    assert b"Ava Example" not in (tmp_path / "h.db").read_bytes()


def test_cli_round_trip(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "Lee family.csv").write_text("Student,Student ID\nAva Lee,00123\nAva Lee,00456\n")
    base = ["--data", str(tmp_path / "d"), "--key-file", str(tmp_path / "k"), "--no-model"]
    run = lambda *a: (cli.main(list(a)), capsys.readouterr().out)
    assert run("new-key", "k")[0] == 0 and (tmp_path / "k").stat().st_mode & 0o77 == 0
    assert cli.main(["new-key", "k"]) == 1                                      # never over an existing key
    code, out = run("sanitize", "Lee family.csv", *base)
    assert code == 3 and "local model" in out                                   # no model: a person has to look
    cid = out.split()[1]
    code, out = run("sanitize", "Lee family.csv", *base, "--case", cid, "--leave-unknown", "--coverage-checked")
    assert code == 0 and "Ava" not in out
    did, dg = out.splitlines()[1].split()[0], out.split("digest ")[1].split()[0]
    assert cli.main(["release", cid, did, "--digest", "sha256:0", "--out", "o", *base]) == 1
    code, out = run("release", cid, did, "--digest", dg, "--out", "o", *base)
    f = Path(out.strip())
    assert code == 0 and "Ava" not in f.read_text("utf-8-sig") and "Lee" not in f.name
    assert run("restore", cid, str(f), "--out", "back.csv", *base)[0] == 0
    assert "Ava Lee,00456" in Path("back.csv").read_text("utf-8-sig")
    assert cli.main(["restore", cid, str(f), "--out", "back.csv", *base]) == 1
    key = Anonymizer(data_dir=None)                                              # another installation's key
    man = str(f) + ".manifest.json"
    assert cli.main(["verify", str(f), man, "--public-key", key.public_key()]) == 1
    assert run("delete", cid, *base)[0] == 0
    assert cli.main(["receipt", cid, *base]) == 1


def test_backup_restore_rotation_and_the_wrong_key(tmp_path):
    from docanon.security.vault import FileKey, SealedStore, Vault
    d, k = tmp_path / "data", tmp_path / "k"
    cli.main(["new-key", str(k)])
    svc = ["--service-data", str(d), "--service-key", str(k)]
    e = Anonymizer(store=SealedStore(d / "cases", Vault(FileKey(k))), model=StubModel([]), isolate=False)
    c = e.create_case()
    e.run(c, b"Student: Ava Lee", "n.txt")
    b = tmp_path / "b.tar"
    assert cli.main(["backup", str(b), *svc]) == 0
    assert b"Ava Lee" not in b.read_bytes() and k.read_bytes() not in b.read_bytes()
    assert cli.main(["restore-backup", str(b), *svc]) == 1                       # never over existing cases
    new = tmp_path / "new"
    k2 = tmp_path / "k2"
    cli.main(["new-key", str(k2)])
    assert cli.main(["restore-backup", str(b), "--service-data", str(new), "--service-key", str(k2)]) == 1
    assert not (new / "cases").exists()
    raw = bytearray(b.read_bytes())
    i = raw.find(b'"body"') if b'"body"' in raw else len(raw) // 2
    raw[i + 40] ^= 1
    (tmp_path / "bad.tar").write_bytes(raw)
    assert cli.main(["restore-backup", str(tmp_path / "bad.tar"), "--service-data", str(new), "--service-key", str(k)]) == 1
    assert cli.main(["restore-backup", str(b), "--service-data", str(new), "--service-key", str(k)]) == 0
    opened = lambda folder, key: Anonymizer(store=SealedStore(folder / "cases", Vault(FileKey(key))), model=StubModel([])).case(c)
    assert opened(new, k)["id"] == c
    assert cli.main(["rotate-key", str(k2), *svc]) == 0
    assert opened(d, k2)["id"] == c
    with pytest.raises(DocAnonError):
        opened(d, k)


def test_a_backup_cannot_write_elsewhere(tmp_path):
    import io
    import tarfile

    from docanon.backup import restore
    from docanon.security.vault import StaticKey
    for name, kind in (("../evil", tarfile.REGTYPE), ("cases/case/x.sealed", tarfile.SYMTYPE), ("/etc/x", tarfile.REGTYPE)):
        p = tmp_path / "x.tar"
        with tarfile.open(p, "w") as t:
            i = tarfile.TarInfo(name)
            i.type, i.linkname, i.size = kind, "/etc/passwd", 0 if kind == tarfile.SYMTYPE else 1
            t.addfile(i, io.BytesIO(b"x"))
        with pytest.raises(DocAnonError):
            restore(p, tmp_path / "out", StaticKey())
        assert not (tmp_path / "evil").exists() and list((tmp_path / "out").iterdir()) == []


# --------------------------------------------------------------------------- Family Graph, pretend

@pytest.fixture
def directory():
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.asked.append((self.path, body))
            rows = []
            for i, r in enumerate(body["sheets"][0]["rows"]):
                who = self.server.known.get(r[2])
                rows.append({"index": i, "persons": [{"action": "matched" if who else "new", "matched": {"community_id": who}}]})
            b = json.dumps({"sheets": [{"rows": rows}]}).encode()
            self.send_response(self.server.status)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
    s = HTTPServer(("127.0.0.1", 0), H)
    s.asked, s.known, s.status = [], {}, 200
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()


def two_files(server):
    from docanon import FamilyGraphEvidence
    e = Anonymizer(model=StubModel([("Ava Lee", "PERSON")]), isolate=False, evidence=FamilyGraphEvidence(f"http://127.0.0.1:{server.server_port}", "k"))
    c = e.create_case()
    e.run(c, b"Student,Email\nAva Lee,one@example.com\n", "a.csv")
    e.run(c, b"Student,Email\nAva Lee,two@example.com\n", "b.csv")
    return e.review(c)


def test_a_directory_match_joins_or_separates(directory):
    directory.known = {"one@example.com": "I" + "A1" * 8, "two@example.com": "I" + "A1" * 8}
    r = two_files(directory)
    assert len(r["people"]) == 1 and not r["questions"]
    assert {p for p, _ in directory.asked} == {"/api/identity/roster/plan"}       # the dry run only, never a write
    directory.known["two@example.com"] = "I" + "B2" * 8
    r = two_files(directory)
    assert len(r["people"]) == 2 and not r["questions"]


def test_without_an_answer_a_person_is_asked(directory):
    for status, known in ((200, {}), (500, {}), (200, {"one@example.com": "not-an-id"})):
        directory.status, directory.known = status, known
        r = two_files(directory)
        assert len(r["people"]) == 2 and [q["kind"] for q in r["questions"]] == ["same_person"]
