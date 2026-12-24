"""Check the exact bytes that would be released.

This runs after the writer, on a file re-opened from its bytes, and does not
use the replacement code: it looks for what should not be there.

  1. Container: only the parts our own writers create, no external links.
  2. Known originals: every value this case has replaced, compared with
     spacing, case, accents and punctuation ignored, in all text and in every
     internal part of the file, attributes included.
  3. Fresh detection on the re-read text.
  4. Leftovers: listed surnames or given names, and long or zero-led numbers,
     that no detector claimed.
"""

from __future__ import annotations

import hashlib
import html
import io
import re
import tempfile
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

from . import normalize as nz
from .detect import _COMMON, _METRIC, _WORDS, _names, detect, header_type, name_words, tables, unclear
from .ir import Document
from .tokens import TOKEN_RE

# A number these words introduce identifies a transaction, not a person.
_BUSINESS_NO = re.compile(r"(?i)\b(?:invoice|order|purchase order|po|quote|tracking|serial|part|model|sku|upc|isbn|version|build)"
                          r"(?:\s*(?:no\.?|num(?:ber)?|id|[#:.]))*\s*$")

_GLUED = re.compile(r"\[[A-Z]+_[0-9A-F]{32}\](?=[a-zà-ÿ])(?!s\b)|(?<=[^\W\d_])\[[A-Z]+_[0-9A-F]{32}\]")

BLOCKED, REVIEW, READY = "BLOCKED", "REVIEW REQUIRED", "READY FOR APPROVED AI"

_PARTS = {
    "xlsx": re.compile(r"\[Content_Types\]\.xml|_rels/\.rels|docProps/(app|core)\.xml|xl/(workbook|styles|sharedStrings)\.xml|"
                       r"xl/_rels/workbook\.xml\.rels|xl/theme/theme1\.xml|xl/worksheets/sheet\d+\.xml"),
    "docx": re.compile(r"\[Content_Types\]\.xml|_rels/\.rels|docProps/(app|core)\.xml|word/_rels/document\.xml\.rels|"
                       r"word/(document|styles|stylesWithEffects|settings|webSettings|fontTable|numbering|header\d+|footer\d+)\.xml|"
                       r"word/theme/theme1\.xml"),
}


@dataclass
class Issue:
    id: str
    severity: str             # "block" | "review"
    kind: str                 # residue container detected leftover coverage identity
    type: str
    loc: str
    text: str                 # the value, for the reviewer. Encrypted at rest, never logged.
    why: str

    def as_dict(self) -> dict:
        return asdict(self)


def issue(severity, kind, tag, loc, text, why) -> Issue:
    h = hashlib.sha256("|".join((kind, tag, loc, nz.squash(text))).encode()).hexdigest()[:16]
    return Issue("i" + h, severity, kind, tag, loc, text, why)


def _flat(s: str) -> str:
    return re.sub(r"[\W_]+", " ", nz.unaccent(nz.squash(s))).strip()


def _strip_tokens(s: str) -> str:
    return TOKEN_RE.sub(" \u241f ", s)


def check_container(data: bytes, target: str) -> tuple[list[Issue], str]:
    """(problems, all text inside the container)"""
    if target not in _PARTS:
        return [], ""
    out, texts = [], []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for n in z.namelist():
                if not _PARTS[target].fullmatch(n):
                    out.append(issue("block", "container", "PART", n, "", "the file has a part our writer does not create"))
                    continue
                x = z.read(n).decode("utf-8")
                if "TargetMode" in x and "External" in x:
                    out.append(issue("block", "container", "LINK", n, "", "the file links to something outside itself"))
                if target == "xlsx" and re.search(r"<f[ >]", x):
                    out.append(issue("block", "container", "FORMULA", n, "", "the file contains a formula"))
                if n.endswith(("theme1.xml", "[Content_Types].xml", "fontTable.xml")) or "tyles" in n:
                    continue                                    # fixed library text
                texts.append(html.unescape(re.sub(r"<[^>]+>", " ", x)))
                texts += [html.unescape(v) for v in re.findall(r'(?:name|title|descr|Target|val|author)="([^"]*)"', x)]
    except (zipfile.BadZipFile, UnicodeDecodeError):
        out.append(issue("block", "container", "PART", "", "", "the file could not be re-opened"))
    return out, "\n".join(texts)


def verify(data: bytes, target: str, *, originals: dict[str, str], allowed_values: set[str],
           accepted: set[tuple[str, str]], limits=None, names: Iterable[str] = ()) -> tuple[list[Issue], Document]:
    """`originals`: value -> type, everything replaced in this case.
    `allowed_values`: replacement strings that are not tokens (a birth year).
    `accepted`: (type, normal form) pairs a reviewer or the policy cleared."""
    issues, inner = check_container(data, target)
    doc = reopen(data, target, limits)
    return issues + scan(doc, inner, originals=originals, allowed_values=allowed_values, accepted=accepted, names=names), doc


def reopen(data: bytes, target: str, limits=None) -> Document:
    from ..formats.limits import Limits
    from ..formats.read import read
    with tempfile.TemporaryDirectory(prefix="docanon-verify-") as td:
        p = Path(td) / f"o.{'txt' if target == 'json' else target}"
        p.write_bytes(data)
        return read(p, limits=limits or Limits())


def scan(doc: Document, inner: str = "", *, originals: dict[str, str], allowed_values: set[str] = frozenset(),
         accepted: set[tuple[str, str]] = frozenset(), accepted_types: set[str] = frozenset(),
         names: Iterable[str] = ()) -> list[Issue]:
    """Known originals, fresh detection and leftovers on re-read content.
    `accepted_types`: types the operator chose not to mask at all.
    `names`: people masked anywhere in the case, also in other files."""
    issues: list[Issue] = []
    visible = doc.text()
    ok_norm = {n for _, n in accepted}

    # 2. known originals
    hay = " " + _flat(_strip_tokens(visible + "\n" + inner)) + " "
    exact_hay = _strip_tokens(visible + "\n" + inner)
    raw_hay = nz.fold(_strip_tokens(visible + "\n" + inner))[0]
    digits = re.sub(r"(?<=\d)[ ().\-/]{1,2}(?=\d)", "", raw_hay)
    numbers = set(re.findall(r"\d+", digits))
    for value, tag in originals.items():
        if nz.normalize(tag, value) in ok_norm:
            continue
        f = _flat(value)
        d = re.sub(r"\D", "", value)
        hit = False
        if tag in ("PHONE", "ID", "FINANCIAL", "SID") and len(d) >= 7 and not re.search(r"[A-Za-z]{3}", value):
            hit = d[-10:] in numbers
        # Very short values ("5", "TX") are ordinary text; the engine checks
        # those at the exact place they were replaced.
        if not hit and len(f) >= 4 and not (f.isdigit() and len(f) < 5):
            hit = f" {f} " in hay
        if hit and not re.search(r"[A-Za-z]", f) or len(f) >= 4 and value in exact_hay and re.search(rf"(?<!\w){re.escape(value)}(?!\w)", exact_hay):
            issues.append(issue("block", "residue", tag, "", value, "a replaced value is still in the output"))
        elif hit:
            # Only in another spelling: "Grace" was masked, "the grace of" was not.
            issues.append(issue("review", "residue", tag, "", value, "a replaced value is still there in another spelling"))

    # 3. fresh detection
    seen = set()
    claimed: dict[str, list[tuple[int, int]]] = {}
    for f in detect(doc):
        claimed.setdefault(f.loc, []).append((f.start, f.end))
        if f.type in accepted_types or f.text.strip() in allowed_values or (f.type, f.norm) in accepted or f.norm in ok_norm:
            continue
        k = (f.type, f.norm)
        if k in seen:
            continue
        seen.add(k)
        issues.append(issue("review", "detected", f.type, f.loc, f.text, "looks like personal data that was not masked"))

    # 4. a token glued to letters: only part of a word was replaced
    for b in doc.blocks():
        t = nz.fold(b.text)[0]
        for m in _GLUED.finditer(t):
            s = max(0, m.start() - 20)
            issues.append(issue("block", "residue", "PERSON", b.loc, re.sub(r"\[\w+\]", "[...]", t[s:m.end() + 20])[:60], "part of a word is left beside a replaced value"))

    # 5. leftovers
    first, last = _names("first_names"), _names("surnames")
    metric = {(v.section.id, v.table, c) for v in tables(doc) for c, t in v.titles.items() if _METRIC.search(t) and not header_type(t)[0]}
    # Parts of masked names. An everyday word ("Grace") counts when capitalised.
    parts: dict[str, bool] = {}
    for full in {*names, *(v for v, tag in originals.items() if tag == "PERSON")}:
        for w in name_words(full):
            k = nz.unaccent(w).lower().removesuffix("'s")
            if not unclear(w):
                parts[k] = len(k) > 2
            elif k in _WORDS and k in first | last:
                parts.setdefault(k, False)
    for b in doc.blocks():
        text = nz.fold(b.text)[0]
        spans = claimed.get(b.loc, []) + [m.span() for m in TOKEN_RE.finditer(text)]
        free = lambda s, e: not any(a < e and s < z for a, z in spans)
        for m in re.finditer(r"(?<![\w@.])[^\W\d_]['’\w-]+(?!\w)", text):
            w = nz.unaccent(m.group()).lower().removesuffix("'s").strip("'-")
            t = m.group()
            if w in parts and free(*m.span()) and (parts[w] or t[0].isupper() and (len(w) > 2 or not t.isupper())):
                _leftover(issues, seen, accepted, ok_norm, "PERSON", b.loc, t, "part of a name that was masked elsewhere")
            elif len(w) > 2 and t[0].isupper() and w in first | last and w not in _WORDS and w not in _COMMON and free(*m.span()):
                _leftover(issues, seen, accepted, ok_norm, "PERSON", b.loc, m.group(), "a common name that nothing else flagged")
        sec = b.loc.split("/")[0]
        if b.kind == "cell" and (sec, b.table, b.col) in metric:
            continue
        for m in re.finditer(r"(?<![\w.,$€£-])(?:0\d{4,}|\d{9,})(?![\w%]|[.,]\d)", text):
            if _BUSINESS_NO.search(text[max(0, m.start() - 40):m.start()]):
                continue                                   # "Invoice 5124403981"
            if free(*m.span()) and b.vtype != "d":
                _leftover(issues, seen, accepted, ok_norm, "ID", b.loc, m.group(), "a long number that could be an identifier")
    return [i for i in issues if i.kind == "residue" or i.type not in accepted_types]


def _leftover(issues, seen, accepted, ok_norm, tag, loc, text, why):
    k = (tag, nz.normalize(tag, text))
    if k in seen or k in accepted or k[1] in ok_norm:
        return
    seen.add(k)
    issues.append(issue("review", "leftover", tag, loc, text, why))


def state_of(issues: list[Issue]) -> str:
    if any(i.severity == "block" for i in issues):
        return BLOCKED
    return REVIEW if issues else READY
