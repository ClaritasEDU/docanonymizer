"""Post-scrub verification (PRD 5.10, policy revised per CODE_REVIEW C1).

Two scans over the output:

  1. Replacement-map scan - any original PII string still present anywhere in
     the output is a HARD FAIL. The output is not released. This scan covers
     both the format-native extraction (what a reader sees) and, for
     DOCX/XLSX, the raw XML of every part in the archive - so formula
     literals, alt text, and metadata are checked even when the extractor
     can't see them.

  2. Shape scan - generic shapes (email / phone / SSN / IP / card).
     Since 2026-12-24 (SEC-02) a hit blocks the output too. It is not a dead
     end: the operator masks the value, or keeps it with a stated reason, and
     the file is written and checked again.

  3. Findings - docanon.core.verify on the re-opened file: container parts,
     originals in another spelling, fresh detection by columns, patterns and
     name lists, and leftovers. This does not use the replacement engine.

Placeholders are excluded from the map scan. A short original ("94", "2B")
can legitimately occur inside a 12-char ID like [GRADE_3A94F2B1C0DE]; that is
not leaked PII, and counting it would dead-end clean documents.

Logs pass/fail and match types only - never matched values.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from docanon.core import verify as core
from docanon.core.normalize import squash

from .extractors import extract
from .logging_setup import get_logger
from .mapper import VALID_TAGS
from .replacer import PLACEHOLDER_RE, LiteralReplacer

log = get_logger("verify")


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _version_like(ip: str) -> bool:
    """All-single-digit octets read as version strings (1.2.3.4), not hosts."""
    return all(len(o) == 1 for o in ip.split("."))


# Residue patterns. Tightened per CODE_REVIEW C1: phone requires separators,
# IP octets are range-checked, card candidates must pass Luhn.
PATTERNS: dict[str, re.Pattern] = {
    "EMAIL":       re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}"),
    "PHONE":       re.compile(r"(?:\+?1[-. ])?\(?\d{3}\)?[-. ]\d{3}[-. ]\d{4}\b"),
    "SSN":         re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "IP":          re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}"
                              r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b"),
    "CREDIT_CARD": re.compile(r"\b(?:\d{4}[\s\-]){3}\d{4}\b|\b\d{15,16}\b"),
}

_PLACEHOLDER_RE = PLACEHOLDER_RE
# A sheet title carries its placeholder without brackets.
_BARE_TOKEN_RE = re.compile(r"(?<![0-9A-Za-z])[A-Z]{2,11}_[0-9A-F]{12}(?![0-9A-Za-z])")
# Candidate spans for the exact community tokens a roster run wrote; a span is
# stripped only if it IS one of them (membership, never shape).
_COMMUNITY_SHAPE_RE = re.compile(r"\[?[IF](?:[0-9A-F]{16}|[0-9A-F]{8})\]?")
_TAG_RE = re.compile(r"<[^>]+>")
_SHEET_PART_RE = re.compile(r"xl/worksheets/sheet\d*\.xml")
_V_RE = re.compile(r"<v>[^<]*</v>")
# A number-only text node with fewer than 7 digits is XML bookkeeping (word
# counts, offsets, indexes), not document content - real content numbers are
# covered by the format-native extraction above. Matches the scrubber's rule.
_SHORT_NUMERIC_NODE_RE = re.compile(r">([\s\d.,:+\-]+)<")


# Formula text (cells, defined names, chart refs): PII can live in "string
# literals" and in the sheet names it references ('Smith Family'!A1). Cell
# references and operators are not scanned - a PII value like "B7"
# legitimately remains there as a cell reference and must not fail the scan.
_FORMULA_EL_RE = re.compile(
    r"(<(?:\w+:)?(f|definedName)(?:\s[^>]*)?(?<!/)>)(.*?)(</(?:\w+:)?\2>)", re.DOTALL)
_STRING_LIT_RE = re.compile(r'"(?:[^"]|"")*"')
_SHEET_REF_RE = re.compile(r"'((?:[^']|'')+)'!|([^\W\d][\w.]*)!")


def _formula_literals_only(xml: str) -> str:
    def repl(m: re.Match) -> str:
        inner = m.group(3).replace("&quot;", '"').replace("&apos;", "'")
        lits = [x[1:-1].replace('""', '"') for x in _STRING_LIT_RE.findall(inner)]
        rest = _STRING_LIT_RE.sub(" ", inner)
        refs = [q.replace("''", "'") if q else u for q, u in _SHEET_REF_RE.findall(rest)]
        return m.group(1) + "\n".join(lits + refs) + m.group(4)
    return _FORMULA_EL_RE.sub(repl, xml)


def _blank_short_numbers(xml: str) -> str:
    def repl(m: re.Match) -> str:
        node = m.group(1)
        return ">" + (node if sum(c.isdigit() for c in node) >= 7 else "") + "<"
    return _SHORT_NUMERIC_NODE_RE.sub(repl, xml)
_ZIP_SUFFIXES = {".docx", ".xlsx"}
_TEXT_PART_RE = re.compile(r"\.(xml|rels|txt|vml)$", re.IGNORECASE)


@dataclass
class VerifyResult:
    passed: bool
    map_match_types: list[str] = field(default_factory=list)
    regex_match_types: list[str] = field(default_factory=list)   # shapes still in the output
    total_matches: int = 0                                       # map matches only
    # What needs a decision: {"id","type","text","why","blocking"}. Holds real
    # values for the operator's screen - never logged.
    findings: list[dict] = field(default_factory=list)

    @property
    def state(self) -> str:
        if self.passed:
            return "READY FOR APPROVED AI"
        return "BLOCKED" if self.total_matches or any(f["blocking"] for f in self.findings) else "REVIEW REQUIRED"


def _tag_of(placeholder: str) -> str:
    body = placeholder.strip("[]")
    return body.split("_", 1)[0] if "_" in body else "UNKNOWN"


_CHAR_REF_RE = re.compile(r"&#(x[0-9A-Fa-f]+|[0-9]+);")


def _char_ref(m: re.Match) -> str:
    ref = m.group(1)
    try:
        cp = int(ref[1:], 16) if ref[0] in "xX" else int(ref)
        return chr(cp)
    except (ValueError, OverflowError):
        return m.group(0)


def _xml_unescape(s: str) -> str:
    # Numeric references too: openpyxl writes "José" as "Jos&#233;".
    s = _CHAR_REF_RE.sub(_char_ref, s)
    return (s.replace("&lt;", "<").replace("&gt;", ">")
             .replace("&quot;", '"').replace("&apos;", "'").replace("&amp;", "&"))


def _deep_zip_text(path: Path) -> str:
    """Tag-stripped text of every XML part in a DOCX/XLSX archive.

    Tags are replaced with newlines so text from adjacent elements can't fuse
    into a false match. This catches PII the format-native extractor can't
    see: formula literals, alt text, metadata fields, stray parts.
    """
    chunks: list[str] = []
    try:
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if not _TEXT_PART_RE.search(name):
                    continue
                try:
                    raw = zf.read(name).decode("utf-8")
                except (UnicodeDecodeError, KeyError):
                    continue
                if _SHEET_PART_RE.fullmatch(name):
                    raw = _V_RE.sub("", raw)     # numbers + shared-string indexes
                raw = _formula_literals_only(raw)
                raw = _blank_short_numbers(raw)
                chunks.append(_xml_unescape(_TAG_RE.sub("\n", raw)))
    except (zipfile.BadZipFile, OSError) as exc:
        log.warning("deep zip scan unavailable: %s", type(exc).__name__)
    return "\n".join(chunks)


# This app's 17 types <- the core's.
TO_APP = {"URL": "USERNAME", "SECRET": "ID", "HOUSEHOLD": "PERSON", "SHEET": "ORG"}


def accepts(accepted, tag: str, text: str) -> bool:
    """Did the operator already decide this value may stay? Whole-value match,
    ignoring case and spacing; the type must fit unless it was given as ''."""
    n = squash(text)
    if any(n == squash(t) and (not g or g == tag) for g, t in accepted):
        return True
    # Keeping "John Smith" keeps "John" and "Smith" where they stand alone too.
    words = set(re.findall(r"[^\W_]+", n))
    return tag == "PERSON" and bool(words) and any(
        g == "PERSON" and words <= set(re.findall(r"[^\W_]+", squash(t))) for g, t in accepted)


def _core_findings(path: Path, replacement_map: dict[str, str], issued: frozenset, accepted, accepted_types) -> list[dict]:
    target = path.suffix.lower().lstrip(".")
    data = path.read_bytes()
    issues, inner = core.check_container(data, target)
    doc = core.reopen(data, target if target in ("xlsx", "csv", "docx") else "txt")
    neutral = lambda tag: f"[{tag if tag in VALID_TAGS else 'PERSON'}_{'A0' * 16}]"

    def strip(s: str) -> str:
        if issued:
            s = _COMMUNITY_SHAPE_RE.sub(lambda m: neutral("PERSON") if m.group(0) in issued else m.group(0), s)
        s = _PLACEHOLDER_RE.sub(lambda m: neutral(_tag_of(m.group(0))), s)
        return _BARE_TOKEN_RE.sub(" ", s)
    for b in doc.blocks():
        b.text = strip(b.text)
    for sec in doc.sections:
        sec.title = strip(sec.title)
    originals = {o: _tag_of(p) for o, p in replacement_map.items()}
    off = {t for t, a in TO_APP.items() if a in accepted_types} | set(accepted_types)
    issues += core.scan(doc, strip(inner), originals=originals, accepted_types=off)
    out, seen = [], set()
    for i in issues:
        tag = TO_APP.get(i.type, i.type)
        if i.kind != "container" and (accepts(accepted, tag, i.text) or tag in accepted_types):
            continue
        if (tag, i.text) in seen:
            continue
        seen.add((tag, i.text))
        out.append({"id": i.id, "type": tag, "text": i.text, "why": i.why, "blocking": i.severity == "block"})
    return out


def verify_output(output_path: Path, replacement_map: dict[str, str],
                  extra_protected=None, accepted=(), accepted_types=()) -> VerifyResult:
    """Run the verification pass against the exact file that would be released.

    `accepted`: (type, text) the operator decided to leave as it is.
    `accepted_types`: types the operator chose not to mask.

    `extra_protected`: community identifiers written into the file. A short
    original (a grade "94", a room "A4") can occur inside one by chance; that
    is not residue.
    """
    extracted = extract(output_path)
    texts = [extracted.text]
    if output_path.suffix.lower() in _ZIP_SUFFIXES:
        texts.append(_deep_zip_text(output_path))

    # One pass per text with the same engine the scrubber used. Placeholder
    # regions are protected, so only text outside them can count as residue.
    map_match_types: set[str] = set()
    map_total = 0
    finder = LiteralReplacer(replacement_map, protect_placeholders=True,
                             extra_protected=extra_protected)
    for text in texts:
        for _, _, placeholder in finder.find(text):
            map_match_types.add(_tag_of(placeholder))
            map_total += 1

    # Regex residue - warnings only. Strip placeholders first (replaced with a
    # newline so surrounding digits can't fuse into a false phone/card match).
    # Community ids are stripped only as the exact tokens this run wrote.
    regex_match_types: set[str] = set()
    scrubbed = "\n".join(texts)
    issued = frozenset(t for t in (extra_protected or ()) if t)
    if issued:
        scrubbed = _COMMUNITY_SHAPE_RE.sub(
            lambda m: "\n" if m.group(0) in issued else m.group(0), scrubbed)
    scrubbed = _PLACEHOLDER_RE.sub("\n", scrubbed)
    for label, pat in PATTERNS.items():
        for m in pat.finditer(scrubbed):
            v = m.group(0)
            if label == "IP" and _version_like(v):
                continue
            if label == "CREDIT_CARD" and not _luhn_ok(re.sub(r"\D", "", v)):
                continue
            tag = {"SSN": "ID", "CREDIT_CARD": "FINANCIAL"}.get(label, label)
            if tag in accepted_types or accepts(accepted, "", v) or accepts(accepted, tag, v):
                continue
            regex_match_types.add(label)
            break  # one hit flags the type

    findings = _core_findings(output_path, replacement_map, issued, list(accepted), set(accepted_types))
    if regex_match_types and not findings:
        for label in sorted(regex_match_types):
            for m in PATTERNS[label].finditer(scrubbed):
                tag = {"SSN": "ID", "CREDIT_CARD": "FINANCIAL"}.get(label, label)
                if not accepts(accepted, tag, m.group(0)):
                    findings.append({"id": f"s{len(findings)}", "type": tag, "text": m.group(0),
                                     "why": "looks like personal data that was not masked", "blocking": False})
    passed = map_total == 0 and not regex_match_types and not findings

    log.info(
        "verify result: passed=%s map_types=%s shapes=%s map_matches=%d findings=%d",
        passed,
        ",".join(sorted(map_match_types)) or "-",
        ",".join(sorted(regex_match_types)) or "-",
        map_total, len(findings),
    )

    return VerifyResult(
        passed=passed,
        map_match_types=sorted(map_match_types),
        regex_match_types=sorted(regex_match_types),
        total_matches=map_total,
        findings=findings,
    )
