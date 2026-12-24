"""Parse untrusted files outside this process.

`IsolatedReader` starts a short-lived child per file: private temp folder,
clean environment, CPU / memory / file-size limits and, where the system
allows it, no network interface. A parser that crashes, hangs or is taken over
has nothing to take: no key, no store, no other file.

`RemoteReader` sends the file to a parser container over a private network.
Both are drop-in values for `Engine(reader=...)`.
"""

from __future__ import annotations

import dataclasses
import json
import os
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from ..core import errors as E
from ..core.ir import Document
from ..formats.convert import no_network_prefix
from ..formats.limits import Limits

_ROOT = str(Path(__file__).resolve().parents[2])
_BOOT = "import sys; sys.path.insert(0, sys.argv.pop(1)); from docanon.workers.parse import main; sys.exit(main(sys.argv[1:]))"
_BY_CODE = {c.code: c for c in vars(E).values() if isinstance(c, type) and issubclass(c, E.DocAnonError)}


def raise_code(code: str, message: str):
    """The parser may have been taken over by a file. Only codes we know pass."""
    if code not in _BY_CODE and code not in ("converter_unavailable", "ocr_failed", "ocr_unavailable", "parser_unavailable"):
        raise E.UnreadableDocument()
    msg = re.sub(r"[^\w .,;:'()/%-]", " ", str(message))[:200]
    raise _BY_CODE.get(code, E.UnreadableDocument)(msg, code=code)


class IsolatedReader:
    def __init__(self, limits: Limits = Limits(), ocr_lang: str = "eng", timeout_s: int = 1800):
        self.limits, self.ocr_lang, self.timeout_s = limits, ocr_lang, timeout_s

    def __call__(self, path: Path, name: str, progress: Optional[Callable] = None) -> Document:
        from ..formats.limits import kind_of
        kind = kind_of(name)
        tick = progress or (lambda *a: None)
        with tempfile.TemporaryDirectory(prefix="docanon-iso-") as td:
            dst = Path(td) / "doc.json"
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": td, "TMPDIR": td, "LC_ALL": "C.UTF-8"}
            for k in ("TESSDATA_PREFIX", "SYSTEMROOT"):
                if os.environ.get(k):
                    env[k] = os.environ[k]
            opts = json.dumps({"limits": dataclasses.asdict(self.limits), "ocr_lang": self.ocr_lang})
            p = subprocess.Popen([*no_network_prefix(), sys.executable, "-I", "-c", _BOOT, _ROOT, str(path), str(dst), kind, opts],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=env, cwd=td,
                                 start_new_session=True, text=True)
            lines: queue.Queue = queue.Queue()

            def pump():
                for ln in p.stdout:
                    lines.put(ln)
                lines.put(None)
            threading.Thread(target=pump, daemon=True).start()
            end, last = time.monotonic() + self.timeout_s, None
            try:
                while True:
                    try:
                        ln = lines.get(timeout=0.5)
                    except queue.Empty:
                        tick("reading", 0, 0)                 # raises when the job was cancelled
                        if time.monotonic() > end:
                            raise E.LimitExceeded("reading the file took too long") from None
                        continue
                    if ln is None:
                        break
                    try:
                        last = json.loads(ln)
                    except ValueError:
                        continue
                    if "p" in last:
                        tick(*last["p"])
            finally:
                _kill(p)
            if not last or "p" in last:
                raise E.UnreadableDocument("the file could not be read: the reader stopped or ran out of resources")
            if "error" in last:
                raise_code(last["error"], last["message"])
            return Document.from_dict(json.loads(dst.read_text("utf-8")))


def _kill(p: subprocess.Popen) -> None:
    if os.name == "posix":
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    if p.poll() is None:
        p.kill()
    p.wait()


class RemoteReader:
    """Client of `docanon.workers.server`. The address comes from deployment
    configuration, never from a request."""

    def __init__(self, url: str, secret: str, *, ca_file: Optional[str] = None, trusted_internal=frozenset(), timeout_s: int = 1800):
        from ..security.netguard import LocalHTTP
        self._http = LocalHTTP(url, ca_file=ca_file, trusted_internal=frozenset(trusted_internal))
        self._secret, self._timeout = secret, timeout_s

    def ready(self) -> bool:
        import requests
        try:
            return self._http.request("GET", "/ready", timeout=5).status_code == 200
        except (E.EgressDenied, requests.RequestException):
            return False

    def __call__(self, path: Path, name: str, progress: Optional[Callable] = None) -> Document:
        import requests
        from ..formats.limits import kind_of
        tick = progress or (lambda *a: None)
        try:
            with path.open("rb") as f:
                r = self._http.request("POST", f"/parse/{kind_of(name)}", data=f, stream=True, timeout=(10, self._timeout),
                                       headers={"Authorization": f"Bearer {self._secret}"})
            with r:
                if r.status_code == 503:
                    raise E.DocAnonError("the document reader is busy - try again shortly", code="busy")
                if r.status_code != 200:
                    raise E.DocAnonError("the document reader refused the request", code="parser_unavailable")
                last = None
                for ln in r.iter_lines(chunk_size=65536):
                    if ln:
                        last = json.loads(ln)
                        if "p" in last:
                            tick(*last["p"])
        except requests.RequestException:
            raise E.DocAnonError("the document reader cannot be reached", code="parser_unavailable") from None
        except ValueError:
            raise E.UnreadableDocument("the document reader sent an unreadable answer") from None
        if not last or "p" in last:
            raise E.UnreadableDocument("the document reader stopped before it finished")
        if "error" in last:
            raise_code(last["error"], last["message"])
        return Document.from_dict(last["doc"])
