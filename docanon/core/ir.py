"""Canonical document: what every reader produces and every writer consumes.

A `Document` is sections (sheets, pages, a body) of `Block`s. A block is one
paragraph or one cell with a stable location, so an edit is written to that
exact place and nowhere else - which is what lets two people with the same name
get different tokens. Anything a reader did not turn into a block is counted in
`coverage`, so nothing is dropped silently.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Iterator, Optional

SCHEMA = 1

# coverage status -> may the document be released without a human decision?
INCLUDED = "included"          # read, checked, and in the output
REMOVED = "removed"            # not in the output; disclosed in the manifest
UNREADABLE = "unreadable"      # content we could not read: needs a decision
LOW_CONFIDENCE = "low_confidence"   # read, but not reliably: needs a decision
NEEDS_DECISION = {UNREADABLE, LOW_CONFIDENCE}


@dataclass
class Block:
    loc: str                             # unique in the document: "s1/r4/c2", "s1/b12"
    text: str
    kind: str = "para"                   # para heading list cell header footer note image_text field
    level: int = 0                       # heading level
    row: int = -1                        # cells: 0-based
    col: int = -1
    table: int = -1                      # tables inside a page or body; -1 on a sheet
    vtype: str = "s"                     # s n d b (string number date bool)
    fmt: str = ""                        # vetted number format
    marks: list = field(default_factory=list)   # [start, end, "b"|"i"|"u"]


@dataclass
class Section:
    id: str
    kind: str                            # sheet page body slide
    title: str = ""                      # original sheet title - can be PII
    blocks: list[Block] = field(default_factory=list)
    widths: dict = field(default_factory=dict)      # sheet column widths
    merges: list = field(default_factory=list)      # "A1:B2"


@dataclass
class Coverage:
    what: str                            # "pages", "comments", "images", ...
    status: str
    count: int = 1
    where: str = ""                      # "page 3" - never a name
    detail: str = ""                     # fixed sentences only


@dataclass
class Document:
    source_type: str                     # suffix the content really is
    family: str                          # "table" or "text"
    sections: list[Section] = field(default_factory=list)
    coverage: list[Coverage] = field(default_factory=list)
    schema: int = SCHEMA

    def blocks(self) -> Iterator[Block]:
        for s in self.sections:
            yield from s.blocks

    def block(self, loc: str) -> Optional[Block]:
        return self._index().get(loc)

    def _index(self) -> dict[str, Block]:
        ix = self.__dict__.get("_ix")
        if ix is None:
            ix = self.__dict__["_ix"] = {b.loc: b for b in self.blocks()}
        return ix

    def section_of(self, loc: str) -> Optional[Section]:
        sid = loc.split("/", 1)[0]
        return next((s for s in self.sections if s.id == sid), None)

    def note(self, what: str, status: str, count: int = 1, where: str = "", detail: str = "") -> None:
        if count:
            self.coverage.append(Coverage(what, status, count, where, detail))

    def text(self) -> str:
        out: list[str] = []
        for s in self.sections:
            if s.kind == "sheet" and s.title:
                out.append(f"Sheet: {s.title}")
            for _, line in lines(s):
                out.append(line)
            out.append("")
        return "\n".join(out)

    def to_dict(self) -> dict:
        d = asdict(self)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Document":
        if d.get("schema") != SCHEMA:
            raise ValueError("unknown document schema")
        return cls(
            source_type=d["source_type"], family=d["family"], schema=SCHEMA,
            sections=[Section(id=s["id"], kind=s["kind"], title=s["title"], widths=s["widths"],
                              merges=s["merges"], blocks=[Block(**b) for b in s["blocks"]])
                      for s in d["sections"]],
            coverage=[Coverage(**c) for c in d["coverage"]])


def rows_of(section: Section, table: int = -1) -> dict[int, dict[int, Block]]:
    out: dict[int, dict[int, Block]] = {}
    for b in section.blocks:
        if b.kind == "cell" and b.table == table:
            out.setdefault(b.row, {})[b.col] = b
    return out


def lines(section: Section) -> Iterator[tuple[list[Block], str]]:
    """Reading order as text lines; one table row is one tab-separated line."""
    row: list[Block] = []
    for b in section.blocks:
        if b.kind == "cell":
            if row and (row[-1].row != b.row or row[-1].table != b.table):
                yield row, "\t".join(x.text for x in row)
                row = []
            row.append(b)
            continue
        if row:
            yield row, "\t".join(x.text for x in row)
            row = []
        yield [b], b.text
    if row:
        yield row, "\t".join(x.text for x in row)


Edit = tuple[int, int, str]              # start, end, replacement
Edits = dict[str, list[Edit]]            # block location -> edits, sorted


def edited(text: str, edits: list[Edit]) -> str:
    out, cur = [], 0
    for s, e, r in sorted(edits):
        if s < cur:
            raise ValueError("overlapping edits")
        out += [text[cur:s], r]
        cur = e
    out.append(text[cur:])
    return "".join(out)


def edited_marks(block: Block, edits: list[Edit]) -> list[tuple[str, frozenset]]:
    """(text, marks) runs after the edits; a replacement keeps the formatting
    of the character it starts on."""
    n = len(block.text)
    flags: list[frozenset] = [frozenset()] * n
    for s, e, m in block.marks:
        for i in range(max(0, s), min(n, e)):
            flags[i] = flags[i] | {m}
    pieces: list[tuple[str, frozenset]] = []

    def push(t: str, f: frozenset) -> None:
        if not t:
            return
        if pieces and pieces[-1][1] == f:
            pieces[-1] = (pieces[-1][0] + t, f)
        else:
            pieces.append((t, f))

    cur = 0
    for s, e, r in sorted(edits) + [(n, n, "")]:
        for i in range(cur, s):
            push(block.text[i], flags[i])
        push(r, flags[s] if s < n else frozenset())
        cur = e
    return pieces


def as_any(v: Any) -> str:
    return "" if v is None else str(v)
