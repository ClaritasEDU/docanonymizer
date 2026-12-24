"""Tokens back to real values, inside one case. Nothing is guessed."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from . import normalize as nz
from .ir import Document, Edits
from .tokens import HEX, TOKEN_RE, TYPES

_T = r"[A-Za-z][A-Za-z]{1,20}"
_TOKEN = re.compile(
    rf"\\?\[\s*(?P<bt>{_T})\s?\\?[_ -]\s?(?P<bh>[0-9A-Fa-f]{{{HEX}}})\s*\\?\]"
    rf"|(?<![0-9A-Za-z])(?P<nt>{_T})\\?_(?P<nh>[0-9A-Fa-f]{{{HEX}}})(?![0-9A-Za-z])"
    rf"|(?<![0-9A-Za-z])(?P<xh>[0-9A-Fa-f]{{{HEX}}})(?![0-9A-Za-z])")
# Something that was meant to be a token but is not one: cut short, padded,
# a changed character, a made-up number.
_NEAR = re.compile(rf"\\?\[?\b(?:{'|'.join(TYPES)})\\?_(?=[0-9A-Za-z]*\d)[0-9A-Za-z]{{1,64}}\b\\?\]?"
                   rf"|\[(?:{'|'.join(TYPES)})(?:[ _#-][^\[\]\n]{{0,60}}|\d{{1,40}})?\](?<! REMOVED\])"
                   rf"|(?<![0-9A-Za-z])(?=[A-F]*\d)(?=\d*[A-F])[0-9A-F]{{16,40}}(?![0-9A-Za-z])", re.I)


@dataclass
class Report:
    restored: int = 0
    relabeled: int = 0
    exact_cells: int = 0
    kept_short: int = 0                                    # a birth year or removed value that could not be matched to its person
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


def _split(loc: str) -> tuple[str, str]:
    row, _, col = loc.rpartition("/")
    return row, col


class _Lost:
    """Released values that tokens alone do not bring back."""

    def __init__(self, cells: dict[str, list], tokens: dict[str, dict]):
        self.cells, self.locs = cells, set()
        rows: dict[str, dict[str, str]] = {}
        for loc, v in cells.items():
            row, col = _split(loc)
            if TOKEN_RE.search(v[0]):
                rows.setdefault(row, {})[col] = v[0]
            back = restore_text(v[0], tokens)[0]
            # "AVA LEE" for "Ava Lee" is the same person either way. "2014" is not.
            if nz.squash(back) != nz.squash(v[1]) and re.search(r"REMOVED\]|\b\d{4}\b", TOKEN_RE.sub("", v[0])):
                self.locs.add(loc)
        self.released = {cells[x][0] for x in self.locs}
        self.text_count: dict[str, set[str]] = {}
        self.ix: dict[tuple, set[str]] = {}               # tokens of a row, with their columns -> rows
        self.shapes: set[tuple[str, ...]] = set()
        for loc in self.locs:
            row, _ = _split(loc)
            self.text_count.setdefault(cells[loc][0], set()).add(cells[loc][1])
            if rows.get(row):
                self.ix.setdefault(tuple(sorted(rows[row].items())), set()).add(row)
                self.shapes.add(tuple(sorted(rows[row])))

    def find(self, b, now: dict[str, str]):
        if b.kind != "cell":
            # Running text: the same line in the same place, and only one like it.
            hit = self.cells.get(b.loc)
            return hit if hit and hit[0] == b.text and len(self.text_count[b.text]) == 1 else None
        col = _split(b.loc)[1]
        got = []
        for sh in self.shapes:
            if all(c in now for c in sh):
                for row in self.ix.get(tuple((c, now[c]) for c in sh), ()):
                    hit = self.cells.get(f"{row}/{col}")
                    if hit and hit[0] == b.text:
                        got.append(hit)
        return got[0] if got and len({g[1] for g in got}) == 1 else None


def restore_document(doc: Document, tokens: dict[str, dict], lineages: list[dict]) -> tuple[Edits, dict[str, str], Report]:
    """Edits + sheet titles. A lineage is what one released file held:
    {"cells": {loc: [released, original, vtype, fmt]}, "titles": {released: original}}.
    Where a block is still exactly as released, the exact original goes back
    (spelling and number type); everywhere else tokens become display values.

    Some values left the building without a token: a birth year, a removed
    password. "2014" does not say whose it is, so the full value goes back
    only beside the same tokens it was released with, wherever that row is now."""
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
    lost = _Lost(cells, tokens)
    edits: Edits = {}

    def exact(b, hit) -> None:
        rep.exact_cells += 1
        rep.restored += 1
        edits[b.loc] = [(0, len(b.text), hit[1])]
        if hit[2] != "s":
            b.text, b.vtype, b.fmt, b.marks = hit[1], hit[2], hit[3], []
            del edits[b.loc]

    shown: dict[str, dict[str, str]] = {}
    for b in doc.blocks():
        if b.kind == "cell":
            shown.setdefault(_split(b.loc)[0], {})[_split(b.loc)[1]] = b.text
    for b in doc.blocks():
        hit = cells.get(b.loc)
        if hit and hit[0] == b.text and b.loc not in lost.locs:
            exact(b, hit)
            continue
        if b.text in lost.released:
            hit = lost.find(b, shown.get(_split(b.loc)[0], {}))
            if hit:
                exact(b, hit)
                continue
            rep.kept_short += 1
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
