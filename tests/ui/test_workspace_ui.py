"""Drives the workspace in Chromium: two people with one name, review, check,
approve, download, analysis, restore, phone width, sign-out."""

import base64
import json
import os
import shutil
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from docanon.service import auth

NAMES = ("Ava Lee", "Noah Lee", "Omar Haddad", "Mia Lee")


def _browser() -> bool:
    return bool(shutil.which("node")) and subprocess.run(["node", "-e", "require('playwright')"], capture_output=True, cwd="/").returncode == 0


class FakeModel(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.out({"models": []})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/show":                        # "does this model run here?"
            return self.out({})
        t = body["prompt"]
        a = {"kind": "calculation", "op": "average", "table": 0, "column": "Score"} if "You choose how" in t \
            else [{"type": "PERSON", "text": n} for n in NAMES if n in t]
        self.out({"response": json.dumps(a), "done": True, "done_reason": "stop"})

    def out(self, o):
        b = json.dumps(o).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


@pytest.mark.skipif(not _browser(), reason="needs node and playwright")
def test_the_whole_workspace(tmp_path, monkeypatch):
    from waitress.server import create_server

    from docanon.service.app import Settings, create_app
    monkeypatch.setattr(auth, "_N", 2 ** 10)
    llm = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
    threading.Thread(target=llm.serve_forever, daemon=True).start()
    key = tmp_path / "k"
    key.write_text(base64.b64encode(os.urandom(32)).decode())
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = create_app(Settings(data_dir=tmp_path / "d", key_file=key, hosts=frozenset({"127.0.0.1"}), dev=True, bind=f"127.0.0.1:{port}",
                              model_url=f"http://127.0.0.1:{llm.server_port}", model_name="fake"))
    acc = app.extensions["docanon"]["accounts"]
    acc.add_user("ann", "correct horse battery", ["operator"])
    acc.add_user("root", "correct horse battery", ["administrator"])
    srv = create_server(app, host="127.0.0.1", port=port)
    threading.Thread(target=srv.run, daemon=True).start()
    try:
        r = subprocess.run(["node", str(Path(__file__).with_name("workspace.js")), str(tmp_path), f"http://127.0.0.1:{port}"], capture_output=True, text=True,
                           timeout=90)
    finally:
        srv.close()
        llm.shutdown()
        app.extensions["docanon"]["stop"].set()
    assert r.returncode == 0, r.stdout[-1500:]
    out = r.stdout
    assert "leak=false" in out and "exact=true" in out and "phone overflow 0" in out and "84.67" in out
    errs = out.split("errors", 1)[1]
    assert "DIALOG" not in errs and errs.count("Error") == 0 and errs.count("Failed to load resource") == 1, errs     # the 401 before sign-in
