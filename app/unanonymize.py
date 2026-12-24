"""Unanonymize pipeline (PRD 5.8, extended 2026-09-27 for AI round trips).

Restores a file - the anonymized file itself, or anything an AI tool gave
back after analyzing it (.txt .md .csv .xlsx .docx ...) - using one or more
key files. Identifier matching is tolerant of how AI tools mangle tokens
(see restorer.py) and uses the same format-aware writers as anonymize, so
formatting survives and identifiers split across Word runs are still found.

After writing, the output is re-extracted and scanned again. Any identifier
that the keys could resolve but that is still present is counted as
`residual` in the report, so a partial restore is never silent.

Restored files go to /restored under a random name and expire after a day. The
download is offered as `{input_name}_restored.{ext}`. The input filename is cosmetic: the exact
roster layout is chosen from the file's cells, never its name.
"""

from __future__ import annotations

import html
import re
import secrets
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Union
from urllib.parse import unquote

from docanon.security.files import write_private

from .config import RESTORED_DIR
from .extractors import extract
from .logging_setup import get_logger
from .restorer import KeyIndex, RestoreReport, TokenRestorer, build_index, new_report
from .release_build import rebuild
from .scrubber import scrub_csv, scrub_docx, scrub_text, scrub_xlsx

log = get_logger("unanon")

# Our own suffix, plus the copy suffix a browser adds to a second download
# ("x_anon_ab12cd34 (1).csv" arrives as "x_anon_ab12cd34_1.csv").
_ANON_SUFFIX_RE = re.compile(r"_anon_([0-9a-f]{32}|[0-9a-f]{8})(?:_\d+)?$")


@dataclass
class RestoreResult:
    output_path: Path
    report: RestoreReport
    download_name: str   # shown to the user; the file on disk has an opaque name
    text: str            # re-extracted text of the restored output (for the UI)


# Formulas that can send a cell somewhere, or run something.
_REACHES_OUT_RE = re.compile(
    r"WEBSERVICE|HYPERLINK|IMPORT(?:DATA|XML|HTML|RANGE|FEED)|ENCODEURL|FILTERXML|RTD\s*\(|CALL\s*\(|REGISTER|IMAGE\s*\(|"
    r"https?:|\\\\\\\\|\[\d+\]|\|.*!", re.I)


# Word fields that fetch, link or run something. A run may split the code, so
# all codes of a part are read as one string.
_FIELD_RE = re.compile(r"INCLUDEPICTURE|INCLUDETEXT|DDE|\bLINK\b|DATABASE|IMPORT|MACROBUTTON|HYPERLINK|MERGEFIELD|\bRD\b", re.I)


def _address_carries_data(source: Path, resolves) -> bool:
    """A link in the AI's file whose address holds one of our identifiers:
    after restoring, one click would send the name away. A plain mailto: is
    how an email address normally looks."""
    with zipfile.ZipFile(source) as z:
        for n in z.namelist():
            if n.endswith(".rels"):
                for t in re.findall(r'Target="([^"]*)"', z.read(n).decode("utf-8", "replace")):
                    t = unquote(html.unescape(t))
                    if resolves(t) and not (t.lower().startswith("mailto:") and "?" not in t):
                        return True
    return False


def _active_content(path: Path) -> bool:
    """Does an AI-returned file carry something that could move the restored
    names off this computer when it is opened?"""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if any(re.search(r"externalLinks/|connections\.xml|vbaProject|embeddings/|activeX|queryTable|webextension", n) for n in names):
            return True
        for n in names:
            if re.fullmatch(r"xl/worksheets/sheet\d*\.xml|xl/workbook\.xml", n):
                x = z.read(n).decode("utf-8", "replace")
                if any(_REACHES_OUT_RE.search(f) for f in re.findall(r"<(?:f|definedName)[^>]*>([^<]*)<", x)):
                    return True
            elif re.fullmatch(r"word/[^/]+\.xml", n):
                x = z.read(n).decode("utf-8", "replace")
                codes = "".join(re.findall(r"<w:(?:instrText|delInstrText)[^>]*>([^<]*)<", x)) + " ".join(re.findall(r'w:instr="([^"]*)"', x))
                if _FIELD_RE.search(html.unescape(codes)):
                    return True
            elif n.endswith(".rels"):
                x = z.read(n).decode("utf-8", "replace")
                for r in re.findall(r"<Relationship [^>]*>", x):
                    if 'TargetMode="External"' in r and "/hyperlink" not in r:
                        return True
    return False


def _csv_make_safe(path: Path) -> None:
    import csv
    import io

    from docanon.formats.write import csv_safe
    text = path.read_text(encoding="utf-8", newline="")
    rows = list(csv.reader(io.StringIO(text, newline="")))
    if any(csv_safe(c) != c for r in rows for c in r):
        buf = io.StringIO(newline="")
        csv.writer(buf).writerows([[csv_safe(c) for c in r] for r in rows])
        write_private(path, buf.getvalue().encode("utf-8"))


def _tables(extracted) -> list:
    tables = extracted.payload.get("tables")
    if tables is None and extracted.payload.get("rows") is not None:
        tables = [extracted.payload["rows"]]
    return tables or []


def _cell_text(tables: list, key: tuple) -> str:
    t, r, c = key
    if t >= len(tables) or r >= len(tables[t]) or c >= len(tables[t][r]):
        return ""
    v = tables[t][r][c]
    return "" if v is None else str(v)


def _exact_layout(index: KeyIndex, name: str, tables: list):
    """Cell overrides that put roster cells back exactly, for our own
    anonymized output. A community id restores to a person's name; the cell
    may have held "Smith, John & Mary" - this puts back exactly that. Only
    cells that still hold exactly what was written are touched; anything the
    AI or a person changed falls back to the token restore.

    The layout is picked by the file's own cells, not its name: a renamed
    download ("roster_anon_ab12cd34 (1).csv", "final.csv") restores exactly
    too. The key whose written tokens sit at the most of their recorded
    coordinates wins; the filename only breaks a tie. Two keys that fit
    equally but disagree on an original are never guessed between."""
    scored = []
    for sid, layout in index.identity_layout.items():
        overrides = {}
        for c in layout["cells"]:
            try:
                overrides[(int(c["sheet"]), int(c["row"]), int(c["col"]))] = (str(c["written"]), str(c["original"]))
            except (KeyError, TypeError, ValueError):
                continue
        hits = {k: v for k, v in overrides.items() if _cell_text(tables, k) == v[0]}
        if hits:
            scored.append((len(hits), sid, overrides, hits, list(layout["columns"])))
    if not scored:
        return None, None
    best = max(s[0] for s in scored)
    top = [s for s in scored if s[0] == best]
    m = _ANON_SUFFIX_RE.search(Path(name).stem)
    named = next((s for s in top if m and s[1] == m.group(1)), None)
    if named is None and len(top) > 1:
        first = top[0]
        if any(s[3] != first[3] or s[4] != first[4] for s in top[1:]):
            log.warning("unanonymize: %d keys fit this file's roster cells equally and disagree; "
                        "roster cells restored by name instead", len(top))
            return None, None
    pick = named or top[0]
    return pick[2], pick[4]


def restore_file(input_path: Path, index: KeyIndex, display_name: str = "") -> RestoreResult:
    """Restore `input_path` using the merged key `index`."""
    if index.size == 0:
        raise ValueError("the selected key(s) contain no identifiers")

    extracted = extract(input_path)
    suffix = extracted.original_suffix
    out_ext = extracted.output_ext

    stem = _ANON_SUFFIX_RE.sub("", Path(display_name or input_path.name).stem) or "document"
    # On disk the name says nothing; the friendly name exists only in the
    # download header.
    out_path = RESTORED_DIR / f"restored_{secrets.token_hex(16)}{out_ext}"
    overrides, columns = _exact_layout(index, display_name or input_path.name, _tables(extracted))
    if overrides:
        log.info("unanonymize: exact roster layout for %d cell(s), %d appended column(s)",
                 len(overrides), len(columns or []))

    restorer = TokenRestorer(index)
    # Tally from the text the operator actually sees, once - the writers make
    # several passes and would double count.
    report = new_report(index)
    restorer.scan(extracted.text, report)

    log.info(
        "unanonymize start: input_suffix=%s output=%s keys=%d ids=%d",
        suffix, out_path.name, len(index.key_names), index.size,
    )

    leaks = out_ext in (".xlsx", ".docx") and _address_carries_data(Path(extracted.working_path), restorer.find)
    try:
        if suffix in ("xlsx", "xls", "ods"):
            result = scrub_xlsx(extracted.working_path, restorer, out_path, deep_clean=False,
                                sheet_restore=index.sheet_titles,
                                cell_overrides=overrides, remove_columns=columns)
        elif suffix in ("docx", "doc", "odt"):
            result = scrub_docx(extracted.working_path, restorer, out_path, deep_clean=False)
        elif suffix == "csv":
            result = scrub_csv(extracted, restorer, out_path,
                               cell_overrides=overrides, remove_columns=columns)
        else:  # txt / md / rtf / html / pdf / pptx - text output
            result = scrub_text(extracted, restorer, out_path)
    finally:
        # LibreOffice conversion dirs must not outlive the run (temp hygiene).
        wp = extracted.working_path
        if wp and wp != input_path and Path(wp).parent.name.startswith("docanon-conv-"):
            shutil.rmtree(Path(wp).parent, ignore_errors=True)

    if out_ext == ".csv":
        # What an AI tool typed into a cell must not run when it is opened.
        _csv_make_safe(out_path)
    elif out_ext in (".xlsx", ".docx") and (leaks or _active_content(out_path)):
        # Values only: an AI answer must not carry a formula or link that
        # sends the restored names out when the file is opened.
        report.active_content_removed = True
        rebuild(out_path, out_path)
        log.warning("unanonymize: the returned file had active content - rebuilt with values only")
    out_path.chmod(0o600)

    # Post-restore check: nothing the keys can resolve may remain.
    restored_text = extract(out_path).text
    residual = RestoreReport()
    restorer.scan(restored_text, residual)
    report.residual = residual.restored

    log.info(
        "unanonymize complete: out=%s bytes=%d restored=%d relabeled=%d untagged=%d "
        "unresolved=%d residual=%d",
        out_path.name, result.bytes_written, report.restored, report.relabeled,
        report.untagged, report.unresolved_count, report.residual,
    )
    return RestoreResult(output_path=out_path, report=report, download_name=f"{stem}_restored{out_ext}", text=restored_text)


def unanonymize_file(input_path: Path, key: Union[dict, KeyIndex]) -> Path:
    """Restore a file with a single key payload (or a prebuilt index)."""
    index = key if isinstance(key, KeyIndex) else build_index(
        [(key.get("original_filename") or "key", key)]
    )
    return restore_file(input_path, index).output_path
