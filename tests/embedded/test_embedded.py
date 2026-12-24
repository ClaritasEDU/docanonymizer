"""Embedded mode: the package inside an unrelated host, and the isolated parser."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from benchmarks.corpus import ROSTER, corpus, letter
from docanon import Anonymizer, DocAnonError, IsolatedReader, Limits, MemoryStore, RemoteReader
from tests.core_helpers import StubModel, release, steady

ROOT = Path(__file__).resolve().parents[2]
MODEL = StubModel([("Ava Lee", "PERSON")])


def test_import_is_clean_and_needs_no_web_server(tmp_path):
    """No Flask, no app module, no file, no socket."""
    code = """
import sys, socket, pathlib
class Block:
    def find_spec(self, name, *a):
        if name.split('.')[0] in ('flask', 'werkzeug', 'dotenv', 'waitress', 'app', 'keyring'):
            raise ImportError('blocked ' + name)
sys.meta_path.insert(0, Block())
def no(*a, **k): raise SystemExit('socket used')
socket.socket.connect = no
from docanon import Anonymizer
import tests.core_helpers as h
a = Anonymizer(model=h.StubModel([("Ava Lee", "PERSON")]))
c = a.create_case(); d = a.run(c, b"Student: Ava Lee, phone 512-555-0101", "n.txt")
data, man = h.release(a, c, d)
assert b"Ava" not in data
assert a.restore_text(c, data.decode())[0] == "Student: Ava Lee, phone 512-555-0101"
print(sorted(p.name for p in pathlib.Path('.').iterdir()))
"""
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    r = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "[]"


def test_a_host_brings_its_own_storage_policy_and_model():
    from docanon import Policy

    class HostStore(MemoryStore):
        writes = 0

        def put(self, *a, **k):
            HostStore.writes += 1
            super().put(*a, **k)
    a = Anonymizer(store=HostStore(), model=MODEL, isolate=False,
                   profiles={"tickets": Policy("tickets", "Support tickets", {"ORG": "keep"}, retention_days=1)})
    c = a.create_case("tickets")
    d = a.run(c, b"Student: Ava Lee", "n.txt")
    release(a, c, d)
    assert HostStore.writes > 3
    with pytest.raises(ValueError):
        Policy("bad", "Bad", {"PERSON": "keep"})


def test_encrypted_folder_with_the_hosts_key(tmp_path):
    key = os.urandom(32)
    a = Anonymizer(data_dir=tmp_path / "d", key=key, model=MODEL)
    c = a.create_case()
    a.run(c, b"Student: Ava Lee", "n.txt")
    assert not any(b"Ava Lee" in p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    assert Anonymizer(data_dir=tmp_path / "d", key=key, model=MODEL).case(c)["id"] == c
    with pytest.raises(DocAnonError):
        Anonymizer(data_dir=tmp_path / "d", key=os.urandom(32), model=MODEL).case(c)
    for bad in (b"", b"short"):
        with pytest.raises(ValueError):
            Anonymizer(data_dir=tmp_path / "e", key=bad)


@pytest.mark.parametrize("name,data", [(n, d) for n, d, _, _ in corpus() if n in ("letter.docx", "notes.pdf", "donors.xlsx", "award.pptx")])
def test_the_isolated_reader_reads_the_same_as_the_direct_one(tmp_path, name, data):
    from docanon.formats.read import read
    p = tmp_path / name
    p.write_bytes(data)
    seen = []
    assert IsolatedReader()(p, name, lambda *a: seen.append(a)).to_dict() == read(p).to_dict()


def test_an_isolated_legacy_conversion_works_under_the_limits(tmp_path):
    from docanon.formats import convert
    if not convert.available():
        pytest.skip("LibreOffice is not installed")
    p = tmp_path / "x.rtf"
    p.write_bytes(rb"{\rtf1\ansi Dear Ava Lee,\par see you soon.}")
    assert "Ava Lee" in IsolatedReader()(p, "x.rtf").text()


def test_a_bomb_a_hang_and_a_cancel_end_the_child(tmp_path):
    import io
    import zipfile
    from docanon.core.errors import Cancelled, LimitExceeded
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/workbook.xml", b"0" * (40 << 20))
    p = tmp_path / "x.xlsx"
    p.write_bytes(b.getvalue())
    with pytest.raises(LimitExceeded):
        IsolatedReader()(p, "x.xlsx")
    t = tmp_path / "r.csv"
    t.write_bytes(ROSTER.encode() * 20000)
    t0 = time.monotonic()
    with pytest.raises(LimitExceeded):
        IsolatedReader(timeout_s=0)(t, "r.csv", lambda *a: None)

    def stop(*a):
        raise Cancelled()
    with pytest.raises(Cancelled):
        IsolatedReader()(t, "r.csv", stop)
    assert time.monotonic() - t0 < 20
    with pytest.raises(DocAnonError):                       # out of memory is an answer, not a crash of the host
        IsolatedReader(Limits(job_memory_mb=150))(t, "r.csv")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="network namespaces")
def test_the_child_has_no_network_where_the_system_allows_it():
    from docanon.formats.convert import no_network_prefix
    if not no_network_prefix():
        pytest.skip("this kernel refuses unprivileged namespaces; the deployment's network policy covers it")
    r = subprocess.run([*no_network_prefix(), sys.executable, "-c",
                        "import socket; s=socket.socket(); s.settimeout(2); s.connect(('127.0.0.1', 1))"], capture_output=True, text=True)
    assert r.returncode != 0 and "unreachable" in r.stderr


@pytest.fixture
def parser():
    from docanon.workers.server import make_server
    secret = "s" * 40
    s = make_server(("127.0.0.1", 0), secret, jobs=1)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}", secret
    s.shutdown()
    s.server_close()


def test_the_parser_container_protocol(parser, tmp_path):
    from docanon.core.errors import UnreadableDocument
    url, secret = parser
    r = RemoteReader(url, secret)
    assert r.ready()
    a = Anonymizer(model=MODEL, reader=r)
    c = a.create_case()
    d = a.run(c, letter(), "letter.docx")
    a.accept_coverage(c, d)
    data, _ = release(a, c, d)
    assert data[:2] == b"PK"
    p = tmp_path / "x.pdf"
    p.write_bytes(b"%PDF-1.4 broken")
    with pytest.raises(UnreadableDocument):
        r(p, "x.pdf")
    with pytest.raises(DocAnonError) as e:
        RemoteReader(url, "x" * 40)(p, "x.pdf")
    assert e.value.code == "parser_unavailable"


def test_the_receipt_has_no_personal_data():
    a = Anonymizer(model=MODEL, isolate=False)
    c = a.create_case()
    d = a.run(c, ROSTER.encode(), "roster-Lee.csv")
    data, man = release(a, c, d)
    text = json.dumps(a.receipt(c))
    assert man["digest"] in text and "roster-Lee" not in text
    assert not any(v in steady(text) for v in ("Ava", "Lee", "00123", "local\""))


def test_the_stable_surface_exists():
    from docanon.anonymizer import STABLE
    assert all(callable(getattr(Anonymizer, n)) for n in STABLE)
