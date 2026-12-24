"""Log lines that are safe to share: `2026-05-01T14:32:01Z [INFO] [engine] ...`

The library only creates loggers named `docanon.*` and adds no handler: a host
application decides where they go. `setup()` is for our own programs. Counts,
types, codes and opaque ids only; tracebacks become `Type at file.py:41`.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import time
from pathlib import Path
from typing import Optional

from .security.redact import safe_traceback

FORMAT = "%(asctime)s [%(levelname)s] [%(module_label)s] %(message)s"


class SafeFormatter(logging.Formatter):
    converter = time.gmtime

    def __init__(self, fmt: str = FORMAT):
        super().__init__(fmt)

    def format(self, record):
        if not hasattr(record, "module_label"):
            record.module_label = record.name.rsplit(".", 1)[-1]
        # `logger.exception(...)` may have cached a full traceback already.
        record.exc_text = None
        return super().format(record)

    def formatTime(self, record, datefmt=None):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", self.converter(record.created))

    def formatException(self, ei):
        return safe_traceback(ei[1]) if ei and ei[1] else ""

    def formatStack(self, stack_info):
        return ""


def setup(path: Optional[Path] = None, level: str = "", stream=None) -> None:
    root = logging.getLogger("docanon")
    root.setLevel((level or os.environ.get("LOG_LEVEL", "INFO")).upper())
    root.propagate = False
    for h in list(root.handlers):
        root.removeHandler(h)
    hs: list[logging.Handler] = [logging.StreamHandler(stream or sys.stderr)]
    if path:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        hs.append(logging.handlers.RotatingFileHandler(path, encoding="utf-8", maxBytes=5_000_000, backupCount=3))
        os.chmod(path, 0o600)
    for h in hs:
        h.setFormatter(SafeFormatter())
        root.addHandler(h)


def tail(path: Path, n: int = 100) -> list[str]:
    """The last lines, for pasting into a bug report."""
    if not path or not path.exists():
        return []
    with path.open("r", encoding="utf-8", errors="replace") as f:
        return [x.rstrip("\n") for x in f.readlines()[-n:]]
