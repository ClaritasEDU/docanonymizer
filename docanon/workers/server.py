"""The parser container: `python -m docanon.workers.server`.

Accepts one file per request and streams progress, then the document. Holds no
key and no store. Every file is parsed in its own child process. Deploy it on
a private network that has no route out.

  DOCANON_PARSER_SECRET_FILE   shared secret, mounted read-only (required)
  DOCANON_PARSER_BIND          default 0.0.0.0:8090
  DOCANON_PARSER_JOBS          files parsed at the same time, default 2
  DOCANON_OCR_LANG             default eng
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..core.errors import DocAnonError
from ..formats.limits import SUPPORTED, Limits
from ..security.redact import safe_error
from .isolated import IsolatedReader

log = logging.getLogger("docanon.parser")


def make_server(bind: tuple[str, int], secret: str, *, jobs: int = 2, limits: Limits = Limits(), ocr_lang: str = "eng") -> ThreadingHTTPServer:
    if len(secret) < 32:
        raise ValueError("the parser secret must be at least 32 characters")
    slots = threading.BoundedSemaphore(jobs)
    reader = IsolatedReader(limits, ocr_lang)

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "docanon-parser", ""
        timeout = 120

        def log_message(self, *a):                      # the default logs the request line
            pass

        def _answer(self, code: int, body: bytes = b"") -> None:
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._answer(200 if self.path in ("/health", "/ready") else 404)

        def do_POST(self):
            sent = self.headers.get("Authorization", "")
            if not hmac.compare_digest(sent.encode(), f"Bearer {secret}".encode()):
                return self._answer(401)
            m = re.fullmatch(r"/parse/([a-z]{2,5})", self.path)
            n = self.headers.get("Content-Length", "")
            if not m or m[1] not in SUPPORTED or not n.isdigit():
                return self._answer(400)
            if int(n) > limits.max_bytes:
                return self._answer(413)
            if not slots.acquire(blocking=False):
                return self._answer(503)
            try:
                with tempfile.TemporaryDirectory(prefix="docanon-in-") as td:
                    p, left = Path(td) / f"x.{m[1]}", int(n)
                    with p.open("wb") as f:
                        while left:
                            b = self.rfile.read(min(65536, left))
                            if not b:
                                return None
                            f.write(b)
                            left -= len(b)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson")
                    self.end_headers()
                    self.close_connection = True

                    def say(o) -> None:
                        self.wfile.write(json.dumps(o, ensure_ascii=False).encode() + b"\n")
                        self.wfile.flush()                 # fails when the caller hung up: the job stops
                    try:
                        doc = reader(p, p.name, lambda *a: say({"p": list(a)}))
                        say({"doc": doc.to_dict()})
                        log.info("parsed kind=%s bytes=%s sections=%d", m[1], n, len(doc.sections))
                    except DocAnonError as exc:
                        log.info("refused kind=%s bytes=%s code=%s", m[1], n, exc.code)
                        say({"error": exc.code, "message": str(exc)})
            except OSError:
                log.info("caller hung up kind=%s", m[1])
            except Exception as exc:
                log.error("parser error: %s", safe_error(exc))
            finally:
                slots.release()

    s = ThreadingHTTPServer(bind, Handler)
    s.daemon_threads = True
    return s


def main() -> None:
    from ..logs import setup
    setup()
    secret = Path(os.environ["DOCANON_PARSER_SECRET_FILE"]).read_text().strip()
    host, _, port = os.environ.get("DOCANON_PARSER_BIND", "0.0.0.0:8090").rpartition(":")
    jobs = int(os.environ.get("DOCANON_PARSER_JOBS", "2"))
    s = make_server((host, int(port)), secret, jobs=jobs, ocr_lang=os.environ.get("DOCANON_OCR_LANG", "eng"))
    log.info("parser ready jobs=%d", jobs)
    s.serve_forever()


if __name__ == "__main__":
    main()
