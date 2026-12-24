"""Tokens back to real values, inside one case. Nothing is guessed."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from .ir import Document, Edits
from .tokens import HEX, TYPES

_T = r"[A-Za-z][A-Za-z]{1,20}"
_TOKEN = re.compile(
    rf"\\?\[\s*(?P<bt>{_T})\s?\\?[_ -]\s?(?P<bh>[0-9A-Fa-f]{{{HEX}}})\s*\\?\]"
    rf"|(?<![0-9A-Za-z])(?P<nt>{_T})\\?_(?P<nh>[0-9A-Fa-f]{{{HEX}}})(?![0-9A-Za-z])"
    rf"|(?<![0-9A-Za-z])(?P<xh>[0-9A-Fa-f]{{{HEX}}})(?![0-9A-Za-z])")
# Something that was meant to be a token but is not one: cut short, padded,
# a changed character, a made-up number.
_NEAR = re.compile(rf"\\?\[?\b(?:{'|'.join(TYPES)})\\?_[0-9A-Za-z]{{3,64}}\b\\?\]?|(?<![0-9A-Za-z])[0-9A-F]{{24,40}}(?![0-9A-Za-z])", re.I)


@dataclass
class Report:
    restored: int = 0
    relabeled: int = 0
    exact_cells: int = 0
    unresolved: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)       # what was in the file and is not in the output

    @property
    def complete(self) -> bool:
        return not self.unresolved

    def as_dict(self) -> dict:
        return {**asdict(self), "complete": self.complete}


def spans(text: str, tokens: dict[str, dict], rep: Report) -> list[tuple[int, int, str]]:
    """`tokens`: HEX -> {"type", "display"}"""
    out, seen = [], []
    for m in _TOKEN.finditer(text):
        hx = (m["bh"] or m["nh"] or m["xh"]).upper()
        tag = (m["bt"] or m["nt"] or "").upper()
        rec = tokens.get(hx)
        if rec is None:
            if tag or hx.isupper():
                _miss(rep, m.group())
                seen.append(m.span())
            continue
        rep.restored += 1
        rep.relabeled += bool(tag != rec["type"])
        out.append((m.start(), m.end(), rec["display"]))
        seen.append(m.span())
    for m in _NEAR.finditer(text):
        if not any(a < m.end() and m.start() < b for a, b in seen):
            _miss(rep, m.group())
    return out


def _miss(rep: Report, tok: str) -> None:
    if tok not in rep.unresolved and len(rep.unresolved) < 500:
        rep.unresolved.append(tok)


def restore_text(text: str, tokens: dict[str, dict]) -> tuple[str, Report]:
    from .ir import edited
    rep = Report()
    return edited(text, spans(text, tokens, rep)), rep


def restore_document(doc: Document, tokens: dict[str, dict], lineages: list[dict]) -> tuple[Edits, dict[str, str], Report]:
    """Edits + sheet titles. A lineage is what one released file held:
    {"cells": {loc: [released, original, vtype, fmt]}, "titles": {released: original}}.
    Where a block is still exactly as released, the exact original goes back
    (spelling and number type); everywhere else tokens become display values."""
    rep = Report()
    best, score = None, 0
    tie = False
    for ln in lineages:
        n = sum(1 for loc, v in ln["cells"].items() if (b := doc.block(loc)) is not None and b.text == v[0])
        if n > score:
            best, score, tie = ln, n, False
        elif n and n == score and best is not None and ln["cells"] != best["cells"]:
            tie = True
    cells = best["cells"] if best and not tie else {}
    edits: Edits = {}
    for b in doc.blocks():
        hit = cells.get(b.loc)
        if hit and hit[0] == b.text:
            rep.exact_cells += 1
            rep.restored += 1
            edits[b.loc] = [(0, len(b.text), hit[1])]
            if hit[2] != "s":
                b.text, b.vtype, b.fmt, b.marks = hit[1], hit[2], hit[3], []
                del edits[b.loc]
            continue
        sp = spans(b.text, tokens, rep)
        if sp:
            edits[b.loc] = sp
    titles = {}
    for s in doc.sections:
        orig = next((ln["titles"][s.title] for ln in ([best] if best and not tie else lineages) if s.title in ln["titles"]), None)
        if orig and (best is not None and not tie):
            titles[s.id] = orig
        elif s.title:
            sp = spans(s.title, tokens, rep)
            from .ir import edited
            titles[s.id] = edited(s.title, sp)
    rep.removed = sorted({c.what for c in doc.coverage if c.status == "removed"})
    return edits, titles, rep
