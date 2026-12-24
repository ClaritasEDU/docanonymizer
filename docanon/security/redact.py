"""What may go in a log line or an error shown on screen.

Exceptions from parsers and HTTP libraries quote what they were reading: file
names, cell contents, model answers, URLs with keys in them. So the text of a
foreign exception is never used. Only our own errors (fixed sentences) pass.
"""

from __future__ import annotations

import traceback

from ..core.errors import DocAnonError


def safe_error(exc: BaseException) -> str:
    """For users and logs: our own message, or just the type of anything else."""
    if isinstance(exc, DocAnonError):
        return str(exc)
    return f"internal error ({type(exc).__name__})"


def error_code(exc: BaseException) -> str:
    return exc.code if isinstance(exc, DocAnonError) else "internal_error"


def safe_traceback(exc: BaseException) -> str:
    """Where it failed, without the message or any source line or local path:
    `ValueError at extract.py:41 < pipeline.py:200`."""
    frames = traceback.extract_tb(exc.__traceback__)
    where = " < ".join(f"{f.filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{f.lineno}"
                       for f in reversed(frames[-8:]))
    return f"{type(exc).__name__} at {where or '?'}"
