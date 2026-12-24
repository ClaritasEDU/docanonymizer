"""Readers: any supported file -> canonical Document + coverage inventory.

Whatever is not turned into blocks is counted and disclosed. Content that is
present but could not be read (a scanned page with no OCR, a corrupt part) is
UNREADABLE and blocks release until a person decides.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import tempfile
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Optional

from ..core.errors import DocAnonError, LimitExceeded, UnreadableDocument
from ..core.ir import (INCLUDED, LOW_CONFIDENCE, REMOVED, UNREADABLE, Block, Document, Section)
from . import convert, ocr
from .limits import Limits, check_file, kind_of

Progress = Callable[[str, int, int], None]


def read(path: Path, *, name: str = "", limits: Limits = Limits(), workdir: Optional[Path] = None,
         ocr_lang: str = "eng", progress: Optional[Progress] = None) -> Document:
    """`name` supplies only the extension; it is not stored anywhere."""
    path = Path(path)
    kind = kind_of(name or path.name)
    check_file(path, kind, limits)
    tick = progress or (lambda what, i, n: None)
    try:
        if kind in convert.TARGET:
            with tempfile.TemporaryDirectory(prefix="docanon-read-", dir=workdir) as td:
                done, target = convert.convert(path, kind, Path(td), limits)
                check_file(done, target, limits)
                doc = _READERS[target](done, limits, ocr_lang, tick)
            doc.source_type = kind
            doc.note("format conversion", INCLUDED, detail="read through a local LibreOffice conversion")
        else:
            doc = _READERS[kind](path, limits, ocr_lang, tick)
            doc.source_type = kind
    except (DocAnonError, MemoryError):
        raise
    except Exception:
        # Parser messages can quote the document. Never pass one on.
        raise UnreadableDocument("the file is damaged or uses a structure this version cannot read") from None
    n = 0
    for b in doc.blocks():
        n += len(b.text)
        if n > limits.max_chars:
            raise LimitExceeded("the document has more text than this installation allows")
    return doc


# --------------------------------------------------------------------------- text

def _decode(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def _from_text(text: str) -> Document:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    sec = Section("s1", "body", blocks=[Block(f"s1/b{i}", t) for i, t in enumerate(text.split("\n"))])
    d = Document("txt", "text", [sec])
    d.note("lines", INCLUDED, len(sec.blocks))
    return d


def _read_text(path, lim, lang, tick) -> Document:
    return _from_text(_decode(path.read_bytes()))


class _Html(HTMLParser):
    BLOCKS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section",
              "article", "header", "footer", "ul", "ol", "blockquote", "pre", "title", "option", "dt", "dd"}
    DROP = {"script", "style", "template", "noscript", "iframe", "object", "svg", "head"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[tuple[str, int]] = []
        self.buf: list[str] = []
        self.drop = 0
        self.level = 0
        self.removed = {"scripts and styles": 0, "HTML comments": 0, "images": 0, "link addresses": 0}

    def flush(self):
        t = re.sub(r"[ \t\r\f\v\n]+", " ", "".join(self.buf)).strip()
        if t:
            self.out.append((t, self.level))
        self.buf = []

    def handle_starttag(self, tag, attrs):
        if tag in self.DROP:
            if tag != "head":
                self.removed["scripts and styles"] += 1
            self.drop += 1
        if tag in self.BLOCKS:
            self.flush()
        if re.fullmatch(r"h[1-6]", tag):
            self.level = int(tag[1])
        if tag in ("td", "th"):
            self.buf.append("\t" if self.buf else "")
        if tag == "img":
            self.removed["images"] += 1
        if tag == "a" and any(k == "href" for k, _ in attrs):
            self.removed["link addresses"] += 1

    def handle_endtag(self, tag):
        if tag in self.DROP:
            self.drop = max(0, self.drop - 1)
        if tag in self.BLOCKS:
            self.flush()
        if re.fullmatch(r"h[1-6]", tag):
            self.level = 0

    def handle_comment(self, data):
        self.removed["HTML comments"] += 1

    def handle_data(self, data):
        if not self.drop:
            self.buf.append(data)


def _read_html(path, lim, lang, tick) -> Document:
    p = _Html()
    p.feed(_decode(path.read_bytes()))
    p.close()
    p.flush()
    sec = Section("s1", "body", blocks=[
        Block(f"s1/b{i}", t, kind="heading" if lv else "para", level=lv) for i, (t, lv) in enumerate(p.out)])
    d = Document("html", "text", [sec])
    d.note("lines", INCLUDED, len(sec.blocks))
    if p.drop:
        d.note("unclosed hidden element", UNREADABLE, detail="text after it may be missing")
    for what, n in p.removed.items():
        d.note(what, REMOVED, n)
    return d


# --------------------------------------------------------------------------- tables

def _read_csv(path, lim, lang, tick) -> Document:
    text = _decode(path.read_bytes())
    first = text.split("\n", 1)[0]
    delim = max(",;\t|", key=lambda c: (first.count(c), c == ","))
    sec = Section("s1", "sheet")
    cells = 0
    old = csv.field_size_limit(lim.max_bytes)
    try:
        for r, row in enumerate(csv.reader(io.StringIO(text, newline=""), delimiter=delim)):
            if r >= lim.max_rows or len(row) > lim.max_columns:
                raise LimitExceeded("the table is larger than this installation allows")
            for c, v in enumerate(row):
                cells += 1
                sec.blocks.append(Block(f"s1/r{r}/c{c}", v, kind="cell", row=r, col=c))
            if not row:
                sec.blocks.append(Block(f"s1/r{r}/c0", "", kind="cell", row=r, col=0))
    except csv.Error:
        raise UnreadableDocument("the CSV file is damaged") from None
    finally:
        csv.field_size_limit(old)
    if cells > lim.max_cells:
        raise LimitExceeded("the table is larger than this installation allows")
    d = Document("csv", "table", [sec])
    d.note("cells", INCLUDED, cells)
    d.note("other tabs", REMOVED, 0)
    return d


# Date and number codes only. A quoted literal in a format ("Jane") is text
# the grid shows and no cell scan would see, so such formats become General.
_FMT_OK = re.compile(r"(?:\[(?:Red|Blue|Green|Black|\$[$€£¥]?-?[0-9A-Fa-f]{0,4})\]|AM/PM|[0#?.,%$€£¥()\-\s/:;@ymdhsYMDHSE+_*\\])+")


def safe_format(fmt: Optional[str]) -> str:
    return fmt if fmt and fmt != "General" and len(fmt) < 80 and _FMT_OK.fullmatch(fmt) else ""


def value_text(v) -> tuple[str, str]:
    """(text, type) for a cell value; `write.typed` is the inverse."""
    if v is None:
        return "", "s"
    if isinstance(v, bool):
        return ("TRUE" if v else "FALSE"), "b"
    if isinstance(v, int):
        return str(v), "n"
    if isinstance(v, float):
        return (str(int(v)) if v.is_integer() and abs(v) < 1e15 else repr(v)), "n"
    if isinstance(v, dt.datetime):
        return (v.date().isoformat() if v.time() == dt.time() else v.isoformat(sep=" ")), "d"
    if isinstance(v, (dt.date, dt.time)):
        return v.isoformat(), "d"
    if isinstance(v, dt.timedelta):
        return str(v), "s"
    return str(v), "s"


_XLSX_LAYERS = (("comments and notes", r"xl/(?:comments|threadedComments).*"),
                ("commenter names", r"xl/persons/.*"),
                ("macros", r"xl/vbaProject.*|xl/macrosheets/.*"),
                ("links to other workbooks", r"xl/externalLinks/[^/]+\.xml"),
                ("images", r"xl/media/.*"), ("charts", r"xl/charts/chart\d*\.xml|xl/chartsheets/[^/]+\.xml"),
                ("pivot table caches", r"xl/pivotCache/.*Definition\d*\.xml"),
                ("embedded files", r"xl/(?:embeddings|activeX|ctrlProps|model)/.*"),
                ("custom data parts", r"customXml/item\d*\.xml|docProps/custom\.xml"))


def _read_xlsx(path, lim, lang, tick) -> Document:
    from openpyxl import load_workbook
    from openpyxl.worksheet.worksheet import Worksheet

    values = load_workbook(str(path), data_only=True, keep_links=False)
    formulas = load_workbook(str(path), data_only=False, keep_links=False)
    d = Document("xlsx", "table")
    cells = n_formula = no_value = links = hidden_s = hidden_rc = objs = 0
    sheets = [ws for ws in values.worksheets if isinstance(ws, Worksheet)]
    for si, ws in enumerate(sheets, 1):
        tick("sheets", si, len(sheets))
        wf = formulas[ws.title]
        sec = Section(f"s{si}", "sheet", title=ws.title)
        if ws.max_row > lim.max_rows or ws.max_column > lim.max_columns:
            raise LimitExceeded("a sheet is larger than this installation allows")
        hidden_s += ws.sheet_state != "visible"
        for coll in (ws.row_dimensions, ws.column_dimensions):
            hidden_rc += sum(1 for x in coll.values() if x.hidden)
        for key, dim in ws.column_dimensions.items():
            if dim.width and re.fullmatch(r"[A-Z]{1,3}", key):
                sec.widths[key] = min(120.0, float(dim.width))
        sec.merges = [str(r) for r in ws.merged_cells.ranges]
        for row, frow in zip(ws.iter_rows(), wf.iter_rows()):
            for c, f in zip(row, frow):
                if f.data_type == "f" or (f.value is not None and type(f.value).__name__.endswith("Formula")):
                    n_formula += 1
                    if c.value is None:
                        no_value += 1
                links += bool(f.hyperlink)
                text, vt = value_text(c.value)
                if not text:
                    continue
                cells += 1
                if cells > lim.max_cells:
                    raise LimitExceeded("the workbook is larger than this installation allows")
                b = Block(f"s{si}/r{c.row - 1}/c{c.column - 1}", text, kind="cell",
                          row=c.row - 1, col=c.column - 1, vtype=vt, fmt=safe_format(c.number_format))
                if c.font and c.font.b:
                    b.marks.append([0, len(text), "b"])
                sec.blocks.append(b)
        objs += len(wf.data_validations.dataValidation) + len(wf.conditional_formatting)
        d.sections.append(sec)
    d.note("sheets", INCLUDED, len(sheets))
    d.note("cells", INCLUDED, cells)
    d.note("formulas", REMOVED, n_formula, detail="replaced by the value Excel last saved")
    d.note("formulas with no saved value", REMOVED, no_value, detail="left blank - open and save in Excel to fill them")
    d.note("link addresses", REMOVED, links)
    d.note("hidden sheets", INCLUDED, hidden_s, detail="made visible in the output")
    d.note("hidden rows and columns", INCLUDED, hidden_rc, detail="made visible in the output")
    d.note("validation lists and conditional formats", REMOVED, objs)
    d.note("defined names", REMOVED, len(formulas.defined_names))
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        for what, pat in _XLSX_LAYERS:
            d.note(what, REMOVED, sum(1 for n in names if re.fullmatch(pat, n)))
    values.close()
    formulas.close()
    return d


# --------------------------------------------------------------------------- docx

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"


def _xml(data: bytes):
    from lxml import etree
    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False,
                                                  huge_tree=False, remove_comments=True, remove_pis=True))


class _Docx:
    # Text of these is history or machinery, never part of the final document.
    SKIP = {_W + x for x in ("del", "moveFrom", "delText", "instrText", "delInstrText", "txbxContent",
                             "rPr", "pPr", "sdtPr", "tblPr", "tcPr", "trPr", "sectPr")} | {_MC + "Fallback"}

    def __init__(self, z: zipfile.ZipFile, d: Document):
        self.z, self.d, self.names = z, d, set(z.namelist())
        self.n = self.t = 0
        self.styles = self._styles()

    def _styles(self) -> dict[str, tuple[str, int]]:
        out = {}
        if "word/styles.xml" in self.names:
            for s in _xml(self.z.read("word/styles.xml")).iter(_W + "style"):
                nm = s.find(_W + "name")
                label = (nm.get(_W + "val") if nm is not None else "") or ""
                m = re.fullmatch(r"heading (\d)", label.lower())
                if m:
                    out[s.get(_W + "styleId")] = ("heading", int(m.group(1)))
                elif label.lower() == "title":
                    out[s.get(_W + "styleId")] = ("heading", 1)
                elif label.lower().startswith("list"):
                    out[s.get(_W + "styleId")] = ("list", 0)
        return out

    def runs(self, el, marks=frozenset()):
        """(text, marks) for the visible text under `el`."""
        for ch in el:
            tag = ch.tag
            if not isinstance(tag, str) or tag in self.SKIP:
                continue
            if tag == _W + "r":
                pr, m = ch.find(_W + "rPr"), set()
                if pr is not None:
                    for t in ("b", "i", "u"):
                        x = pr.find(_W + t)
                        if x is not None and x.get(_W + "val") not in ("0", "false", "none"):
                            m.add(t)
                yield from self.runs(ch, frozenset(m))
            elif tag == _W + "t":
                yield ch.text or "", marks
            elif tag in (_W + "tab", _W + "ptab"):
                yield "\t", marks
            elif tag in (_W + "br", _W + "cr"):
                yield "\n", marks
            elif tag == _W + "noBreakHyphen":
                yield "-", marks
            elif tag == _W + "sym":
                yield "\u25a1", marks
            elif tag == _W + "p":
                continue                                   # nested paragraphs are walked on their own
            else:
                yield from self.runs(ch, marks)

    def para(self, sec, p, kind=None, **kw):
        text, marks = "", []
        for t, m in self.runs(p):
            for x in m:
                marks.append([len(text), len(text) + len(t), x])
            text += t
        k, lv = "para", 0
        pr = p.find(_W + "pPr")
        if pr is not None:
            st = pr.find(_W + "pStyle")
            if st is not None:
                k, lv = self.styles.get(st.get(_W + "val"), (k, lv))
            if pr.find(_W + "numPr") is not None and k == "para":
                k = "list"
        if kind:
            k, lv = kind, 0
        self.n += 1
        sec.blocks.append(Block(f"{sec.id}/b{self.n}", text, kind=k, level=lv, marks=marks, **kw))
        for box in p.iter(_W + "txbxContent"):
            if any(a.tag == _MC + "Fallback" for a in box.iterancestors()):
                continue
            self.body(sec, box, kind)

    def body(self, sec, el, kind=None):
        for ch in el:
            if not isinstance(ch.tag, str) or ch.tag in self.SKIP:
                continue
            if ch.tag == _W + "p":
                self.para(sec, ch, kind)
            elif ch.tag == _W + "tbl":
                self.table(sec, ch)
            else:
                self.body(sec, ch, kind)

    def table(self, sec, tbl):
        self.t += 1
        tid, r = self.t, -1
        nested = []
        for tr in self._own(tbl, "tr"):
            r += 1
            c = -1
            for tc in self._own(tr, "tc"):
                c += 1
                parts, marks = [], []
                pos = 0
                for p in self._own(tc, "p"):
                    if parts:
                        parts.append("\n")
                        pos += 1
                    for t, m in self.runs(p):
                        marks += [[pos, pos + len(t), x] for x in m]
                        parts.append(t)
                        pos += len(t)
                    for box in p.iter(_W + "txbxContent"):
                        nested.append(("box", box))
                nested += [("tbl", x) for x in self._own(tc, "tbl")]
                sec.blocks.append(Block(f"{sec.id}/t{tid}/r{r}/c{c}", "".join(parts), kind="cell",
                                        row=r, col=c, table=tid, marks=marks))
        for k, x in nested:
            self.table(sec, x) if k == "tbl" else self.body(sec, x)

    def _own(self, el, name):
        """Direct children named `name`, looking through content controls and
        inserted / custom-xml wrappers but not into deeper tables."""
        for ch in el:
            if not isinstance(ch.tag, str) or ch.tag in self.SKIP:
                continue
            if ch.tag == _W + name:
                yield ch
            elif ch.tag in (_W + "sdt", _W + "sdtContent", _W + "ins", _W + "moveTo", _W + "customXml", _W + "smartTag"):
                yield from self._own(ch, name)


def _read_docx(path, lim, lang, tick) -> Document:
    d = Document("docx", "text")
    with zipfile.ZipFile(path) as z:
        x = _Docx(z, d)
        main = _xml(z.read("word/document.xml"))
        for i, name in enumerate(sorted(n for n in x.names if re.fullmatch(r"word/header\d*\.xml", n)), 1):
            _doc_part(d, x, name, f"h{i}", "header")
        sec = Section("s1", "body")
        x.body(sec, main)
        d.sections.append(sec)
        for name, sid, kind in (("word/footnotes.xml", "fn", "note"), ("word/endnotes.xml", "en", "note")):
            if name in x.names:
                _doc_part(d, x, name, sid, kind)
        for i, name in enumerate(sorted(n for n in x.names if re.fullmatch(r"word/footer\d*\.xml", n)), 1):
            _doc_part(d, x, name, f"f{i}", "footer")
        d.note("paragraphs and cells", INCLUDED, sum(len(s.blocks) for s in d.sections))
        d.note("tracked deletions", REMOVED, sum(1 for _ in main.iter(_W + "del")))
        d.note("tracked insertions", INCLUDED, sum(1 for _ in main.iter(_W + "ins")), detail="accepted")
        if "word/comments.xml" in x.names:
            d.note("comments", REMOVED, sum(1 for _ in _xml(z.read("word/comments.xml")).iter(_W + "comment")))
        d.note("symbols", LOW_CONFIDENCE, sum(1 for _ in main.iter(_W + "sym")), detail="shown as a box")
        d.note("link addresses", REMOVED, sum(1 for _ in main.iter(_W + "hyperlink")))
        cnt = lambda pat: sum(1 for n in x.names if re.fullmatch(pat, n))
        d.note("images", REMOVED, cnt(r"word/media/.*"), detail="text inside pictures is not carried over")
        d.note("embedded files", REMOVED, cnt(r"word/(?:embeddings|activeX)/.*"))
        d.note("charts and diagrams", REMOVED, cnt(r"word/(?:charts/chart|diagrams/data)\d*\.xml"))
        d.note("macros", REMOVED, cnt(r"word/vbaProject.*"))
        d.note("custom data parts", REMOVED, cnt(r"customXml/item\d*\.xml|docProps/custom\.xml"))
        alt = [n for n in x.names if re.fullmatch(r"word/afchunk.*|word/.*\.(?:mht|html?|rtf)", n)]
        d.note("embedded sub-documents", UNREADABLE, len(alt), detail="their text is not in the output")
    return d


def _doc_part(d, x, name, sid, kind):
    sec = Section(sid, "body")
    x.body(sec, _xml(x.z.read(name)), kind)
    sec.blocks = [b for b in sec.blocks if b.text.strip()]
    if sec.blocks:
        d.sections.append(sec)


# --------------------------------------------------------------------------- pptx

def _read_pptx(path, lim, lang, tick) -> Document:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE as T

    pres = Presentation(str(path))
    d = Document("pptx", "text")
    pics = charts = other = 0
    slides = list(pres.slides)
    for si, slide in enumerate(slides, 1):
        tick("slides", si, len(slides))
        sec = Section(f"s{si}", "slide")
        n = t = 0

        def add(text, kind="para", **kw):
            nonlocal n
            n += 1
            sec.blocks.append(Block(f"s{si}/b{n}", text, kind=kind, **kw))

        def walk(shapes):
            nonlocal t, pics, charts, other
            for sh in shapes:
                if sh.shape_type == T.GROUP:
                    walk(sh.shapes)
                elif getattr(sh, "has_table", False) and sh.has_table:
                    t += 1
                    for r, row in enumerate(sh.table.rows):
                        for c, cell in enumerate(row.cells):
                            sec.blocks.append(Block(f"s{si}/t{t}/r{r}/c{c}", cell.text, kind="cell",
                                                    row=r, col=c, table=t))
                elif getattr(sh, "has_text_frame", False) and sh.has_text_frame:
                    title = sh.is_placeholder and "TITLE" in str(sh.placeholder_format.type)
                    for p in sh.text_frame.paragraphs:
                        if p.text.strip():
                            add(p.text.replace("\v", "\n"), "heading" if title else "para", level=1 if title else 0)
                elif sh.shape_type == T.PICTURE:
                    pics += 1
                elif getattr(sh, "has_chart", False) and sh.has_chart:
                    charts += 1
                elif sh.shape_type is not None and sh.shape_type not in (T.LINE,):
                    other += 1
        walk(slide.shapes)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            for p in slide.notes_slide.notes_text_frame.paragraphs:
                if p.text.strip():
                    add(p.text, "note")
        d.sections.append(sec)
    d.note("slides", INCLUDED, len(slides))
    d.note("images", REMOVED, pics, detail="text inside pictures is not carried over")
    d.note("charts and diagrams", REMOVED, charts + other)
    with zipfile.ZipFile(path) as z:
        cnt = lambda pat: sum(1 for n in z.namelist() if re.fullmatch(pat, n))
        d.note("comments", REMOVED, cnt(r"ppt/comments/.*"))
        d.note("embedded files", REMOVED, cnt(r"ppt/embeddings/.*"))
    return d


# --------------------------------------------------------------------------- pdf and images

_WORD = re.compile(r"\w{2,}")


def join_wrapped(rows: list[tuple[str, tuple, float]], width: float) -> list[str]:
    """Visual lines -> paragraphs. A line continues on the next one when it
    ran to the right edge: the next line's first word would not have fitted.
    `rows`: (text, (left, top, right, bottom), width of the first word)."""
    out: list[str] = []
    edge = max((r[1][2] for r in rows), default=0)
    prev = None
    for text, box, first in rows:
        text = text.strip()
        if not text:
            continue
        if prev is not None:
            pbox = prev
            high = max(1, pbox[3] - pbox[1])
            if pbox[2] > 0.6 * width and pbox[2] + first > edge and -high < box[1] - pbox[3] < 1.2 * high \
                    and abs(box[0] - pbox[0]) < 0.25 * width:
                glue = "" if re.search(r"\w-$", out[-1]) else " "
                out[-1] = unwrap(out[-1] + glue + text)
                prev = box
                continue
        out.append(text)
        prev = box
    return out


_CUT_TOKEN = re.compile(r"\[[A-Z]{2,12}_[0-9A-F\s]{32,48}\]")


def unwrap(text: str) -> str:
    """Table cells and lines broken by layout, not by the author. One of our
    own tokens cut in two is put back together."""
    text = re.sub(r"(?<=\w-)\n(?=\w)", "", text)
    return _CUT_TOKEN.sub(lambda m: re.sub(r"\s", "", m.group()), text).replace("\n", " ")


def _add_ocr(d, sec, page, where, n0, seen: Optional[set] = None):
    """Append OCR lines. With `seen` (words the text layer already has), only
    lines that add something - text inside a picture on a normal page."""
    n = n0
    wide = max((ln.box[2] for ln in page.lines), default=0)
    for text in join_wrapped([(ln.text, ln.box, ln.first_width) for ln in page.lines], max(wide, page.width)):
        words = {w.lower() for w in _WORD.findall(text)}
        if seen is not None and (not words or len(words & seen) >= 0.6 * len(words)):
            continue
        n += 1
        sec.blocks.append(Block(f"{sec.id}/b{n}", text, kind="image_text"))
    return n


def _read_pdf(path, lim, lang, tick) -> Document:
    import pdfplumber
    import pypdfium2 as pdfium

    d = Document("pdf", "text")
    try:
        rend = pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError:
        raise UnreadableDocument("the PDF is damaged or password-protected") from None
    annots = forms = 0
    try:
        with pdfplumber.open(str(path)) as pdf:
            total = len(pdf.pages)
            if total > lim.max_pages:
                raise LimitExceeded("the PDF has more pages than this installation allows")
            for i, pg in enumerate(pdf.pages, 1):
                tick("pages", i, total)
                sec = Section(f"p{i}", "page")
                n = 0
                rest = pg
                tables = [t for t in pg.find_tables() if len(t.rows) > 1]
                for t in tables:
                    x0, y0, x1, y1 = t.bbox
                    rest = rest.filter(lambda o, b=(x0, y0, x1, y1): not (
                        o.get("object_type") == "char" and b[0] <= (o["x0"] + o["x1"]) / 2 <= b[2]
                        and b[1] <= (o["top"] + o["bottom"]) / 2 <= b[3]))
                rows = []
                for ln in rest.extract_text_lines(return_chars=True):
                    first = next((k for k, ch in enumerate(ln["chars"]) if k and ch["x0"] - ln["chars"][k - 1]["x1"] > 1.5
                                  or ch["text"] == " "), len(ln["chars"]))
                    rows.append((ln["text"], (ln["x0"], ln["top"], ln["x1"], ln["bottom"]),
                                 ln["chars"][max(0, first - 1)]["x1"] - ln["x0"]))
                for line in join_wrapped(rows, float(pg.width)):
                    n += 1
                    sec.blocks.append(Block(f"p{i}/b{n}", line))
                for ti, t in enumerate(tables, 1):
                    for r, row in enumerate(t.extract()):
                        for c, v in enumerate(row):
                            sec.blocks.append(Block(f"p{i}/t{ti}/r{r}/c{c}", unwrap(v or ""), kind="cell",
                                                    row=r, col=c, table=ti))
                for a in pg.annots or []:
                    data = a.get("data") or {}
                    val = data.get("V")
                    if val is not None:
                        s = _pdf_str(val)
                        if s.strip():
                            forms += 1
                            n += 1
                            sec.blocks.append(Block(f"p{i}/b{n}", s, kind="field"))
                    elif "Link" not in str(data.get("Subtype")):
                        annots += 1
                have = " ".join(b.text for b in sec.blocks)
                garbled = have.count("(cid:") + have.count("\ufffd")
                if pg.images or len(have.strip()) < 20 or garbled > 3:
                    replace = len(have.strip()) < 20 or garbled > 3
                    if replace and garbled > 3:
                        sec.blocks, n = [], 0
                    n = _ocr_page(d, rend, i, sec, n, lim, lang,
                                  None if replace else {w.lower() for w in _WORD.findall(have)}, bool(pg.images))
                elif pg.curves and len(pg.curves) > 2000:
                    d.note("drawn shapes", LOW_CONFIDENCE, where=f"page {i}", detail="may contain text drawn as shapes")
                d.sections.append(sec)
                pg.close()
            d.note("pages", INCLUDED, total)
            cat = pdf.doc.catalog
            if "Names" in cat and "EmbeddedFiles" in str(_resolve(cat["Names"])):
                d.note("attachments", REMOVED)
            d.note("form fields", INCLUDED, forms)
            d.note("annotations", REMOVED, annots)
            d.note("document properties", REMOVED, 1 if pdf.metadata else 0)
    finally:
        rend.close()
    return d


def _resolve(x):
    from pdfminer.pdftypes import resolve1
    return resolve1(x)


def _pdf_str(v) -> str:
    from pdfminer.utils import decode_text
    v = _resolve(v)
    if isinstance(v, bytes):
        return decode_text(v)
    if isinstance(v, list):
        return ", ".join(_pdf_str(x) for x in v)
    name = getattr(v, "name", None)
    return "" if name in ("Off",) else str(name if name is not None else v)


def _ocr_page(d, rend, i, sec, n, lim, lang, seen, has_images) -> int:
    where = f"page {i}"
    if not ocr.available():
        d.note("page needing text recognition", UNREADABLE, where=where, detail="Tesseract is not installed")
        return n
    page = rend[i - 1]
    w, h = page.get_size()
    scale = min(300 / 72, (lim.max_image_pixels / max(1.0, w * h)) ** 0.5)
    res = ocr.ocr(page.render(scale=scale).to_pil(), lang, lim.ocr_timeout_s)
    if seen is None:
        if not res.words:
            if has_images:
                d.note("page with no readable text", UNREADABLE, where=where)
            else:
                d.note("blank pages", INCLUDED, where=where)
            return n
        _grade(d, res, where)
        return _add_ocr(d, sec, res, where, n)
    n2 = _add_ocr(d, sec, res, where, n, seen)
    if n2 > n:
        # Picture text on a normal page: always worth a look.
        d.note("text inside pictures", LOW_CONFIDENCE if not res.reliable else INCLUDED, n2 - n, where)
    d.note("images", REMOVED, where=where, detail="the picture itself is not carried over")
    return n2


def _grade(d, res, where):
    d.note("scanned pages", INCLUDED if res.reliable else LOW_CONFIDENCE, where=where,
           detail=f"text recognition confidence {res.confidence:.0f}%, {res.weak_words} doubtful word(s)")


def _read_image(path, lim, lang, tick) -> Document:
    from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

    Image.MAX_IMAGE_PIXELS = lim.max_image_pixels
    d = Document("image", "text")
    try:
        with Image.open(path, formats=["PNG", "JPEG", "TIFF"]) as im:
            if im.width * im.height > lim.max_image_pixels:
                raise LimitExceeded("the image is larger than this installation allows")
            meta = bool(im.info.get("exif")) or bool(im.getexif())
            for i, fr in enumerate(ImageSequence.Iterator(im), 1):
                if i > lim.max_pages:
                    raise LimitExceeded("the image has more pages than this installation allows")
                tick("pages", i, getattr(im, "n_frames", 1))
                sec = Section(f"p{i}", "page")
                if not ocr.available():
                    d.note("page needing text recognition", UNREADABLE, where=f"page {i}",
                           detail="Tesseract is not installed")
                else:
                    f = ImageOps.exif_transpose(fr.convert("RGB"))
                    if f.width < 1500:
                        k = min(3, max(2, 1800 // max(1, f.width)))
                        f = f.resize((f.width * k, f.height * k), Image.LANCZOS)
                    res = ocr.ocr(f, lang, lim.ocr_timeout_s)
                    if res.words:
                        _grade(d, res, f"page {i}")
                        _add_ocr(d, sec, res, f"page {i}", 0)
                    else:
                        d.note("page with no readable text", UNREADABLE, where=f"page {i}")
                d.sections.append(sec)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise LimitExceeded("the image is larger than this installation allows") from None
    except UnidentifiedImageError:
        raise UnreadableDocument("the image is damaged") from None
    d.note("images", REMOVED, len(d.sections), detail="only the recognized text is carried over")
    d.note("camera and location data", REMOVED, int(meta))
    return d


_READERS = {"txt": _read_text, "md": _read_text, "html": _read_html, "csv": _read_csv, "xlsx": _read_xlsx,
            "docx": _read_docx, "pptx": _read_pptx, "pdf": _read_pdf,
            "png": _read_image, "jpg": _read_image, "tiff": _read_image}
