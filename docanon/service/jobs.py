"""Bounded background work. Uploads wait in memory only, so a restart loses
them and the engine marks those documents failed: nothing is half-released."""

from __future__ import annotations

import logging
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

from ..core.errors import Cancelled, DocAnonError, NotFound
from ..security.redact import safe_error, safe_traceback

log = logging.getLogger("docanon.jobs")
KEEP_S = 6 * 3600


class Busy(DocAnonError):
    """The queue is full. Try again shortly."""
    code = "busy"


class Jobs:
    def __init__(self, workers: int = 2, max_waiting: int = 20, max_bytes: int = 512 << 20):
        self._pool = ThreadPoolExecutor(workers, thread_name_prefix="docanon-job")
        self.workers, self.max_waiting, self.max_bytes = workers, max_waiting, max_bytes
        self._jobs: dict[str, dict] = {}
        self._lock = threading.Lock()
        self.done = {"done": 0, "error": 0, "cancelled": 0}

    def _trim(self) -> None:
        old = time.monotonic() - KEEP_S
        for k in [k for k, j in self._jobs.items() if j["end"] and j["end"] < old]:
            del self._jobs[k]

    def check_room(self, size: int = 0) -> None:
        with self._lock:
            live = [j for j in self._jobs.values() if not j["end"]]
            if len(live) >= self.workers + self.max_waiting or sum(j["size"] for j in live) + size > self.max_bytes:
                raise Busy()

    def add(self, kind: str, owner: str, fn: Callable, *, size: int = 0, info: Optional[dict] = None) -> str:
        """fn(progress) -> result. `progress(what, i, n)`."""
        self.check_room(size)
        jid = "j" + secrets.token_hex(16)
        j = {"id": jid, "kind": kind, "owner": owner, "status": "queued", "progress": None, "result": None, "error": None,
             "size": size, "info": info or {}, "start": time.monotonic(), "end": None, "at": time.time()}
        with self._lock:
            self._trim()
            self._jobs[jid] = j

        def run():
            if j["status"] == "cancelled":
                return
            j["status"], t0 = "running", time.monotonic()

            def progress(what, i, n):
                j["progress"] = {"what": what, "done": i, "of": n}
                if j["status"] == "cancelled":
                    raise Cancelled()
            status = "error"
            try:
                out = fn(progress)
                if j["status"] != "cancelled":
                    j["result"], status = out, "done"
            except Cancelled:
                status = "cancelled"
            except DocAnonError as exc:
                j["error"] = {"code": exc.code, "message": str(exc)}
            except Exception as exc:
                j["error"] = {"code": "internal_error", "message": safe_error(exc)}
                log.error("job=%s %s", jid[:9], safe_traceback(exc))
            with self._lock:
                j["status"], j["end"] = status if j["status"] != "cancelled" else "cancelled", time.monotonic()
                self.done[j["status"]] += 1
            log.info("job=%s kind=%s %s in %.1fs%s", jid[:9], kind, j["status"], time.monotonic() - t0,
                     f" code={j['error']['code']}" if j["error"] else "")
        self._pool.submit(run)
        return jid

    def get(self, jid: str, owner: str) -> dict:
        j = self._jobs.get(jid)
        if j is None or j["owner"] != owner:
            raise NotFound()
        return {k: j[k] for k in ("id", "kind", "status", "progress", "result", "error", "info")} | {
            "seconds": round((j["end"] or time.monotonic()) - j["start"], 1)}

    def cancel(self, jid: str, owner: str) -> None:
        with self._lock:
            j = self._jobs.get(jid)
            if j is None or j["owner"] != owner:
                raise NotFound()
            if not j["end"]:
                if j["status"] == "queued":
                    j["end"] = time.monotonic()
                    self.done["cancelled"] += 1
                j["status"] = "cancelled"

    def drop(self, case: str) -> None:
        """Results of a deleted case go with it."""
        with self._lock:
            for k in [k for k, j in self._jobs.items() if j["info"].get("case") == case]:
                j = self._jobs[k]
                if j["end"]:
                    del self._jobs[k]
                else:
                    j["status"] = "cancelled"

    def metrics(self) -> dict:
        with self._lock:
            live = [j for j in self._jobs.values() if not j["end"]]
            return {"waiting": sum(j["status"] == "queued" for j in live), "running": sum(j["status"] == "running" for j in live),
                    "workers": self.workers, "longest_wait_s": round(max((time.monotonic() - j["start"] for j in live), default=0), 1),
                    "finished": dict(self.done)}
