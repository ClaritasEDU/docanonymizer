"""File extractors per PRD 5.6.

Single entry point: `extract(path: Path) -> ExtractResult`.

Handles:
  Tier 1 (format-preserving output target):  PDF, XLSX, XLS, CSV
  Tier 2 (format-preserving output target):  DOCX, DOC
  Tier 3 (text-only output):                 PPTX, PPT, ODT, ODS, ODP, TXT, MD, RTF, HTML

DOC, PPT, ODT, ODS, ODP require LibreOffice to convert into a supported
format first. If LibreOffice is missing the extractor returns an error so
the caller can surface a "format not available" message in the UI.

NEVER log document text. Only metadata: char count, page/sheet count.
"""

from __future__ import annotations

import csv
import io
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from docanon.core.errors import DocAnonError

from docanon.formats import convert, ocr
from docanon.formats.limits import Limits, check_file
from docanon.formats.read import read

from .config import MAX_UPLOAD_BYTES
from .logging_setup import get_logger

log = get_logger("extractor")


# ---------------------------------------------------------------------------
# Result types and tiers
# ---------------------------------------------------------------------------

# Map suffix (lowercase, no dot) -> output file extension and human note.
OUTPUT_NOTES: dict[str, tuple[str, str]] = {
    "pdf":  (".txt",  "text only, scanned pages read with local OCR"),
    "xlsx": (".xlsx", "values and basic formatting, rebuilt as a new file"),
    "xls":  (".xlsx", "values and basic formatting, rebuilt as a new file (converted to xlsx)"),
    "csv":  (".csv",  "format preserved"),
    "docx": (".docx", "values and basic formatting, rebuilt as a new file"),
    "doc":  (".docx", "values and basic formatting, rebuilt as a new file (converted to docx)"),
    "pptx": (".txt",  "text only"),
    "ppt":  (".txt",  "text only"),
    "odt":  (".docx", "values and basic formatting, rebuilt as a new file (converted to docx)"),
    "ods":  (".xlsx", "values and basic formatting, rebuilt as a new file (converted to xlsx)"),
    "odp":  (".txt",  "text only (converted via libreoffice)"),
    "txt":  (".txt",  "format preserved"),
    "md":   (".md",   "format preserved"),
    "rtf":  (".txt",  "text only"),
    "html": (".txt",  "text only"),
    "htm":  (".txt",  "text only"),
    "png":  (".txt",  "text only (local OCR)"),
    "jpg":  (".txt",  "text only (local OCR)"),
    "jpeg": (".txt",  "text only (local OCR)"),
    "tif":  (".txt",  "text only (local OCR)"),
    "tiff": (".txt",  "text only (local OCR)"),
}

IMAGES = ("png", "jpg", "jpeg", "tif", "tiff")
SUPPORTED = set(OUTPUT_NOTES)


@dataclass
class ExtractResult:
    text: str
    char_count: int
    page_count: int = 0
    sheet_count: int = 0
    output_ext: str = ".txt"
    output_note: str = ""
    # Path to the file that downstream writers should consume.
    # For DOC -> converted DOCX, this points at the converted file.
    working_path: Optional[Path] = None
    # Original suffix the user uploaded (for audit/log).
    original_suffix: str = ""
    # Per-format payloads. Only populated for the formats whose writers consume them.
    payload: dict = field(default_factory=dict)


class ExtractError(DocAnonError, RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Public dispatcher
# ---------------------------------------------------------------------------

def extract(path: Path) -> ExtractResult:
    suffix = path.suffix.lower().lstrip(".")
    if suffix not in SUPPORTED:
        raise ExtractError(f"unsupported file type: .{suffix}")
    out_ext, note = OUTPUT_NOTES[suffix]

    # What the file really is, before any parser sees it: type, size, archive
    # limits, encryption, document type declarations.
    limits = Limits(max_bytes=MAX_UPLOAD_BYTES)
    check_file(path, suffix, limits)

    # Convert legacy / OpenDocument formats to a primary format first.
    work = path
    if suffix in ("doc", "odt"):
        work = _libreoffice_convert(path, "docx")
        result = _extract_docx(work)
    elif suffix == "ods":
        work = _libreoffice_convert(path, "xlsx")
        result = _extract_xlsx(work)
    elif suffix == "ppt":
        work = _libreoffice_convert(path, "pptx")
        result = _extract_pages(work)
    elif suffix == "odp":
        work = _libreoffice_convert(path, "pptx")
        result = _extract_pages(work)
    elif suffix == "pdf":
        result = _extract_pages(path)
    elif suffix == "xlsx":
        result = _extract_xlsx(path)
    elif suffix == "xls":
        work = _libreoffice_convert(path, "xlsx")
        result = _extract_xlsx(work)
    elif suffix == "csv":
        result = _extract_csv(path)
    elif suffix == "docx":
        result = _extract_docx(path)
    elif suffix == "pptx" or suffix in IMAGES:
        result = _extract_pages(path)
    elif suffix in ("txt", "md", "rtf", "html", "htm"):
        result = _extract_text(path)
        if suffix == "rtf":
            result.text = _strip_rtf(result.text)
            result.char_count = len(result.text)
        elif suffix in ("html", "htm"):
            result.text = _strip_html(result.text)
            result.char_count = len(result.text)
    else:
        raise ExtractError(f"unhandled suffix: .{suffix}")

    result.output_ext = out_ext
    result.output_note = note
    result.working_path = work
    result.original_suffix = suffix
    log.info(
        "extract complete: suffix=%s chars=%d pages=%d sheets=%d",
        suffix, result.char_count, result.page_count, result.sheet_count,
    )
    return result


# ---------------------------------------------------------------------------
# Per-format extractors
# ---------------------------------------------------------------------------

def _extract_text(path: Path) -> ExtractResult:
    raw = path.read_bytes()
    # Heuristic decode: try utf-8, fall back to latin-1.
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1", errors="replace")
    return ExtractResult(text=text, char_count=len(text))


def _strip_html(text: str) -> str:
    # Rough HTML to text. PRD calls HTML "text only", so we don't need fidelity.
    text = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", text)
    text = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", text)
    text = re.sub(r"(?is)<br\s*/?>", "\n", text)
    text = re.sub(r"(?is)</p>", "\n\n", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    # Collapse extreme whitespace runs but keep newlines.
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


_RTF_CTRL = re.compile(r"\\[a-zA-Z]+-?\d* ?|\\['][0-9a-fA-F]{2}|[{}]")


def _strip_rtf(text: str) -> str:
    return _RTF_CTRL.sub("", text)


def _extract_csv(path: Path) -> ExtractResult:
    raw = path.read_bytes()
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        decoded = raw.decode("latin-1", errors="replace")
    rows: list[list[str]] = []
    text_parts: list[str] = []
    reader = csv.reader(io.StringIO(decoded))
    for row in reader:
        rows.append(row)
        text_parts.append(",".join(row))
    text = "\n".join(text_parts)
    return ExtractResult(
        text=text,
        char_count=len(text),
        sheet_count=1,
        payload={"rows": rows},
    )


_DEFAULT_SHEET_RE = re.compile(r"Sheet\d*")


def _extract_xlsx(path: Path) -> ExtractResult:
    from openpyxl import load_workbook  # local import keeps cold-start fast

    wb = load_workbook(filename=str(path), data_only=True)
    text_parts: list[str] = []
    # Sheet titles can carry PII ("Smith Family"), so they go to detection
    # and verification. A lone default-named sheet adds no header line.
    show_titles = len(wb.worksheets) > 1 or not _DEFAULT_SHEET_RE.fullmatch(wb.worksheets[0].title)
    tables: list[list[list[str]]] = []
    for ws in wb.worksheets:
        if show_titles:
            text_parts.append(f"Sheet: {ws.title}")
        rows: list[list[str]] = []
        for row in ws.iter_rows(values_only=True):
            cells = [str(c) if c is not None else "" for c in row]
            rows.append(cells)
            text_parts.append("\t".join(cells))
        tables.append(rows)
        text_parts.append("")  # blank line between sheets
    text_parts += _formula_literals(path)
    text = "\n".join(text_parts)
    return ExtractResult(
        text=text,
        char_count=len(text),
        sheet_count=len(wb.worksheets),
        payload={"tables": tables},
    )


_FORMULA_LITERAL_RE = re.compile(r'"((?:[^"]|"")*)"')


def _formula_literals(path: Path) -> list[str]:
    """Text typed inside formulas. Released files hold values only, but the
    model should still see a name that lives in one: the same person may be
    written elsewhere in a way only context makes clear."""
    from openpyxl import load_workbook
    seen: dict[str, None] = {}
    wb = load_workbook(filename=str(path), read_only=True, data_only=False)
    try:
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                for v in row:
                    if isinstance(v, str) and v.startswith("="):
                        for lit in _FORMULA_LITERAL_RE.findall(v):
                            lit = lit.replace('""', '"').strip()
                            if any(ch.isalpha() for ch in lit) and len(lit) > 1:
                                seen[lit] = None
    finally:
        wb.close()
    return list(seen)


_TXBX_RE = re.compile(r"<w:txbxContent>.*?</w:txbxContent>", re.DOTALL)
_WT_TEXT_RE = re.compile(r"<w:t(?:\s[^>]*)?>(.*?)</w:t>", re.DOTALL)
_DOCX_HDRFTR_RE = re.compile(r"word/(?:header|footer)\d*\.xml")


def _xml_unescape_min(s: str) -> str:
    return (s.replace("&lt;", "<").replace("&gt;", ">")
             .replace("&quot;", '"').replace("&apos;", "'").replace("&amp;", "&"))


def _wt_paragraph_texts(xml: str) -> list[str]:
    out = []
    for para in xml.split("</w:p>"):
        runs = _WT_TEXT_RE.findall(para)
        if runs:
            out.append(_xml_unescape_min("".join(runs)))
    return out


def _docx_hidden_layer_text(path: Path) -> str:
    """Text python-docx cannot see: footnotes, endnotes, text boxes.

    Without this, PII living only in those layers never reaches detection,
    so it is never mapped, scrubbed, or verified (CODE_REVIEW M5).
    """
    import zipfile
    chunks: list[str] = []
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            for part in ("word/footnotes.xml", "word/endnotes.xml"):
                if part in names:
                    xml = zf.read(part).decode("utf-8", errors="ignore")
                    chunks.extend(_wt_paragraph_texts(xml))
            for part in names:
                if part == "word/document.xml" or _DOCX_HDRFTR_RE.fullmatch(part):
                    xml = zf.read(part).decode("utf-8", errors="ignore")
                    for box in _TXBX_RE.findall(xml):
                        chunks.extend(_wt_paragraph_texts(box))
    except Exception as exc:  # hidden layers are additive - never fail extraction
        log.warning("hidden-layer scan skipped: %s", type(exc).__name__)
        return ""
    return "\n".join(c for c in chunks if c.strip())


def _extract_docx(path: Path) -> ExtractResult:
    from docx import Document  # python-docx

    doc = Document(str(path))
    text_parts: list[str] = []

    # Header / footer text (each section's headers/footers).
    for section in doc.sections:
        for hdr in (section.header, section.footer):
            for p in hdr.paragraphs:
                if p.text:
                    text_parts.append(p.text)

    for p in doc.paragraphs:
        if p.text:
            text_parts.append(p.text)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    if p.text:
                        text_parts.append(p.text)

    hidden = _docx_hidden_layer_text(path)
    if hidden:
        text_parts.append(hidden)

    text = "\n".join(text_parts)
    return ExtractResult(
        text=text,
        char_count=len(text),
        page_count=max(1, sum(1 for p in doc.paragraphs if p.text) // 25 or 1),
    )


def _extract_pages(path: Path) -> ExtractResult:
    """PDF, slides and images: text layer, tables, form fields, notes, and
    local OCR for scanned pages. `coverage` says what could not be read."""
    doc = read(path)
    text = doc.text()
    if not text.strip():
        raise ExtractError("no readable text was found in this file"
                           + ("" if ocr.available() else " - it looks scanned, and Tesseract (local OCR) is not installed"))
    return ExtractResult(text=text, char_count=len(text), page_count=len(doc.sections),
                         payload={"coverage": [c.__dict__ for c in doc.coverage]})


# ---------------------------------------------------------------------------
# LibreOffice conversion (system dependency, optional)
# ---------------------------------------------------------------------------

def libreoffice_available() -> bool:
    return convert.available()


def _libreoffice_convert(src: Path, target_ext: str) -> Path:
    """Convert in a throw-away profile with macros, links and network off
    (docanon.formats.convert). The caller owns the returned file's folder."""
    out_dir = Path(tempfile.mkdtemp(prefix="docanon-conv-"))
    log.info("libreoffice convert: %s -> %s", src.suffix, target_ext)
    try:
        done, _ = convert.convert(src, src.suffix.lower().lstrip("."), out_dir, Limits())
        check_file(done, target_ext, Limits())
    except BaseException:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise
    return done
