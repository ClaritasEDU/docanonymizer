"""A pretend receiving application, for tests and as a pattern to copy.

It takes approved, sanitized files only. It has no way to ask for an original
or a decoder. Run it by hand only with made-up data.
"""

from __future__ import annotations

import base64
import hmac
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from docanon.connectors.receiver import Receiver
from docanon.core.errors import DocAnonError


def make_server(receiver: Receiver, secret: str, *, before_answer=lambda: None) -> ThreadingHTTPServer:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path != "/docanon/v1/artifacts" or not hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {secret}"):
                self.send_error(403)
                return
            o = json.loads(body)
            try:
                data = base64.b64decode(o["data"])
                status = receiver.check(o["envelope"], data)
                if status == "accepted":
                    self.server.files.append((o["envelope"], data))      # your import goes here
                a = {"status": status}
            except DocAnonError as exc:
                a = {"status": "rejected", "code": exc.code}
            before_answer()
            b = json.dumps(a).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    s.files = []
    s.daemon_threads = True
    return s
