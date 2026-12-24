"""Writers: canonical Document + located edits -> a brand-new file.

Nothing from the source container is ever copied. Only block text, vetted
number formats, bold/italic/underline, column widths and merges are written.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Optional

from ..core.errors import UnsupportedFormat
from ..core.ir import Block, Document, Edits, Section, edited, edited_marks, rows_of

TARGETS = {"table": ("xlsx", "csv", "json"), "text": ("docx", "txt", "md", "pdf")}
MIME = {"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "csv": "text/csv",
        "json": "application/json", "txt": "text/plain", "md": "text/markdown", "pdf": "application/pdf",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
DEFAULT_TARGET = {"csv": "csv", "docx": "docx", "doc": "docx", "odt": "docx", "rtf": "docx", "md": "md", "txt": "txt",
                  "html": "txt"}
_EPOCH = dt.datetime(2000, 1, 1)
_ZIP_TIME = (2000, 1, 1, 0, 0, 0)


def default_target(doc: Document) -> str:
    return DEFAULT_TARGET.get(doc.source_type, "xlsx" if doc.family == "table" else "txt")


def write(doc: Document, target: str, edits: Optional[Edits] = None, titles: Optional[dict[str, str]] = None) -> bytes:
    """`titles` maps section id -> sheet title to use in the output."""
    if target not in TARGETS[doc.family]:
        raise UnsupportedFormat("that output format is not available for this document")
    return _WRITERS[target](doc, edits or {}, titles or {})


def _text(b: Block, edits: Edits) -> str:
    e = edits.get(b.loc)
    return edited(b.text, e) if e else b.text


_NUMBER = re.compile(r"[-+]?[$€£¥]?\(?\d[\d,]*(?:\.\d+)?%?\)?")
_XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def csv_safe(v: str) -> str:
    """A cell that a spreadsheet would run as a formula is written as text."""
    if v[:1] in ("=", "+", "-", "@", "\t", "\r") and not _NUMBER.fullmatch(v.strip()):
        return "'" + v
    return v


def typed(text: str, vtype: str):
    try:
        if vtype == "n":
            return int(text) if re.fullmatch(r"-?\d+", text) else float(text)
        if vtype == "b":
            return {"TRUE": True, "FALSE": False}[text]
        if vtype == "d":
            if re.fullmatch(r"\d{4}-\d\d-\d\d", text):
                return dt.date.fromisoformat(text)
            if re.match(r"\d{4}-", text):
                return dt.datetime.fromisoformat(text)
            return dt.time.fromisoformat(text)
    except (ValueError, KeyError):
        pass
    return text


def clean_title(t: str, used: set[str], i: int) -> str:
    t = re.sub(r"[\[\]:*?/\\\x00-\x1f]", " ", t).strip("' ")[:31] or f"Sheet {i}"
    base, n = t, 2
    while t.casefold() in used:
        t = f"{base[:26]} ({n})"
        n += 1
    used.add(t.casefold())
    return t


def _grid(sec: Section, edits: Edits) -> list[list[str]]:
    rows = rows_of(sec)
    if not rows:
        return []
    width = max(c for r in rows.values() for c in r) + 1
    out = []
    for r in range(max(rows) + 1):
        cells = rows.get(r, {})
        last = max(cells, default=-1)
        out.append([_text(cells[c], edits) if c in cells else "" for c in range(last + 1 if sec.id == "s1" else width)])
    return out


def _w_csv(doc, edits, titles) -> bytes:
    if len(doc.sections) != 1:
        raise UnsupportedFormat("a CSV file holds one sheet; this workbook has several - use XLSX")
    f = io.StringIO(newline="")
    w = csv.writer(f)
    for row in _grid(doc.sections[0], edits):
        w.writerow([csv_safe(v) for v in row])
    return f.getvalue().encode("utf-8")


def _w_json(doc, edits, titles) -> bytes:
    out = {"schema": "docanon-table/1", "sheets": []}
    for i, s in enumerate(doc.sections, 1):
        rows = []
        for r, cells in sorted(rows_of(s).items()):
            rows.append({"row": r + 1, "cells": [
                {"col": c + 1, "value": _text(b, edits) if b.loc in edits else
                 (typed(b.text, b.vtype) if b.vtype in "nb" else b.text)} for c, b in sorted(cells.items())]})
        out["sheets"].append({"name": titles.get(s.id, f"Sheet {i}"), "rows": rows})
    return json.dumps(out, ensure_ascii=False, indent=1).encode("utf-8")


def _w_xlsx(doc, edits, titles) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    wb.remove(wb.active)
    used: set[str] = set()
    bold = Font(bold=True)
    for i, s in enumerate(doc.sections, 1):
        ws = wb.create_sheet(clean_title(titles.get(s.id, s.title or f"Sheet {i}"), used, i))
        for col, w in s.widths.items():
            ws.column_dimensions[col].width = w
        for b in s.blocks:
            if b.kind != "cell" or not b.text:
                continue
            cell = ws.cell(row=b.row + 1, column=b.col + 1)
            if b.loc in edits:
                v = _text(b, edits)
            else:
                v = typed(b.text, b.vtype)
            if isinstance(v, str):
                cell.value = _XML_BAD.sub("", v)
                cell.data_type = "s"                       # "=..." is text, never a formula
                if v[:1] in "=+-@":
                    cell.style = "Normal"
                    cell.quotePrefix = True
            else:
                cell.value = v
                if b.fmt:
                    cell.number_format = b.fmt
            if any(m[2] == "b" for m in b.marks):
                cell.font = bold
        for rng in s.merges:
            if re.fullmatch(r"[A-Z]{1,3}\d+:[A-Z]{1,3}\d+", rng):
                ws.merge_cells(rng)
    if not wb.worksheets:
        wb.create_sheet("Sheet 1")
    p = wb.properties
    p.creator = p.lastModifiedBy = None
    p.created = p.modified = _EPOCH
    buf = io.BytesIO()
    wb.save(buf)
    return _normalize_zip(buf.getvalue())


def _w_docx(doc, edits, titles, fit_tokens: bool = False) -> bytes:
    """`fit_tokens`: small table text, so a token stays on one line in a PDF."""
    from docx import Document as New
    from docx.shared import Pt
    from docx.table import _Cell

    d = New()
    for rid, rel in list(d.part.package.rels.items()):
        if "thumbnail" in rel.reltype:
            del d.part.package.rels[rid]
    for rid, rel in list(d.part.rels.items()):
        if "customXml" in rel.reltype:
            del d.part.rels[rid]
    p = d.core_properties
    p.author = p.title = p.comments = p.last_modified_by = p.subject = p.keywords = p.category = ""
    p.created = p.modified = _EPOCH
    p.revision = 1

    def fill(par, b: Block, size=None) -> None:
        for text, marks in edited_marks(b, edits.get(b.loc, [])):
            r = par.add_run(_XML_BAD.sub("", text))
            r.bold, r.italic, r.underline = ("b" in marks) or None, ("i" in marks) or None, ("u" in marks) or None
            if size:
                r.font.size = Pt(size)

    for s in doc.sections:
        i = 0
        while i < len(s.blocks):
            b = s.blocks[i]
            if b.kind == "cell":
                j = i
                while j < len(s.blocks) and s.blocks[j].kind == "cell" and s.blocks[j].table == b.table:
                    j += 1
                cells = s.blocks[i:j]
                t = d.add_table(rows=max(c.row for c in cells) + 1, cols=max(c.col for c in cells) + 1)
                t.style = "Table Grid"
                size = max(4, min(9, 20 / len(t.columns))) if fit_tokens else None
                grid = [tr.tc_lst for tr in t._tbl.tr_lst]       # t.cell() rebuilds the whole grid on every call
                for c in cells:
                    fill(_Cell(grid[c.row][c.col], t).paragraphs[0], c, size)
                i = j
                continue
            if b.kind == "heading":
                par = d.add_heading(level=min(9, max(1, b.level)))
            elif b.kind == "list":
                par = d.add_paragraph(style="List Bullet")
            elif b.kind in ("header", "footer") and s.kind == "body":
                box = d.sections[0].header if b.kind == "header" else d.sections[0].footer
                par = box.add_paragraph() if box.paragraphs and box.paragraphs[0].text else box.paragraphs[0]
            else:
                par = d.add_paragraph()
            fill(par, b)
            i += 1
    buf = io.BytesIO()
    d.save(buf)
    return _normalize_zip(buf.getvalue())


def _w_txt(doc, edits, titles) -> bytes:
    from ..core.ir import lines
    parts = []
    for s in doc.sections:
        parts.append("\n".join("\t".join(_text(b, edits) for b in blocks) for blocks, _ in lines(s)))
    return "\n\n".join(parts).encode("utf-8")


def _w_md(doc, edits, titles) -> bytes:
    if doc.source_type in ("md", "txt"):
        return _w_txt(doc, edits, titles)
    out = []
    for s in doc.sections:
        prev = None
        for b in s.blocks:
            t = _text(b, edits)
            if b.kind == "cell":
                if prev is None or prev.kind != "cell" or prev.row != b.row or prev.table != b.table:
                    if prev is not None and prev.kind == "cell":
                        out.append(" |\n")
                        if prev.row == 0 and prev.table == b.table:
                            out.append("|" + " --- |" * (prev.col + 1) + "\n")
                        elif prev.table != b.table:
                            out.append("\n")
                    out.append("| ")
                else:
                    out.append(" | ")
                out.append(t.replace("|", "\\|").replace("\n", " "))
            else:
                if prev is not None and prev.kind == "cell":
                    out.append(" |\n\n")
                pre = "#" * b.level + " " if b.kind == "heading" else "- " if b.kind == "list" else ""
                out.append(f"{pre}{t}\n\n")
            prev = b
        if prev is not None and prev.kind == "cell":
            out.append(" |\n\n")
    return "".join(out).encode("utf-8")


def _w_pdf(doc, edits, titles) -> bytes:
    """A new PDF laid out from our own clean DOCX."""
    from .convert import convert
    from .limits import Limits
    with tempfile.TemporaryDirectory(prefix="docanon-pdf-") as td:
        src = Path(td) / "x.docx"
        src.write_bytes(_w_docx(doc, edits, titles, fit_tokens=True))
        out, _ = convert(src, "docx", Path(td), Limits(), target="pdf")
        return out.read_bytes()


def _normalize_zip(data: bytes) -> bytes:
    """Fixed timestamps and order, so equal content gives equal bytes."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as zi, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zo:
        for n in zi.namelist():
            body = zi.read(n)
            if n == "docProps/core.xml":
                body = re.sub(rb"(<dcterms:(created|modified)[^>]*>)[^<]*", rb"\g<1>2000-01-01T00:00:00Z", body)
            zo.writestr(zipfile.ZipInfo(n, _ZIP_TIME), body, zipfile.ZIP_DEFLATED)
    return out.getvalue()


_WRITERS = {"xlsx": _w_xlsx, "csv": _w_csv, "json": _w_json, "docx": _w_docx, "txt": _w_txt, "md": _w_md, "pdf": _w_pdf}
