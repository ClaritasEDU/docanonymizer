"""Rebuild an output from what a reader can see (SEC-04).

The scrubber edits a copy of the source container, which is how it keeps
formatting - and also how it could carry along a part it does not know about.
So its result is only ever a staging file. This module reads the visible
content of the staging file and writes a brand-new workbook or document from
it: cell values and text only, no formulas, links, macros, images, comments,
hidden metadata or unknown parts.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

from docanon.formats.read import read
from docanon.formats.write import csv_safe, write
from docanon.security.files import write_private

from .logging_setup import get_logger

log = get_logger("rebuild")


def rebuild(staged: Path, final: Path) -> list[dict]:
    """Write `final` from the inspected content of `staged`. Returns the
    coverage inventory: what was included, removed, or could not be read."""
    kind = staged.suffix.lower().lstrip(".")
    if kind in ("xlsx", "docx"):
        doc = read(staged)
        titles = {s.id: s.title for s in doc.sections if s.title}
        write_private(final, write(doc, kind, {}, titles))
        inv = [{"what": c.what, "status": c.status, "count": c.count, "detail": c.detail, "where": c.where} for c in doc.coverage]
        log.info("rebuilt %s from inspected content: %s", kind,
                 " ".join(f"{c['what'].replace(' ', '_')}={c['status']}:{c['count']}" for c in inv) or "-")
        return inv
    if kind == "csv":
        text = staged.read_text(encoding="utf-8", newline="")
        rows = list(csv.reader(io.StringIO(text, newline="")))
        buf = io.StringIO(newline="")
        w = csv.writer(buf)
        for r in rows:
            w.writerow([csv_safe(c) for c in r])
        write_private(final, buf.getvalue().encode("utf-8"))
        log.info("rebuilt csv: rows=%d", len(rows))
        return [{"what": "cells", "status": "included", "count": sum(len(r) for r in rows)}]
    data = staged.read_bytes()
    write_private(final, data)
    log.info("text output written: bytes=%d", len(data))
    return []
