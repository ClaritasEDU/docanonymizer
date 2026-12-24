"""Matrix item 6: what sits behind the visible page never leaves, and the
review says it was left out. CANARY appears only in hidden places."""
import io
import re
import shutil
import subprocess
import zipfile

import pytest

from docanon.core.errors import DocAnonError
from tests.core_helpers import engine, release

CANARY = "Zyxwq"


def inside(data: bytes) -> bytes:
    if data[:2] != b"PK":
        return data
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return b"".join(n.encode() + z.read(n) for n in z.namelist())


def patch(data: bytes, change: dict, add: dict = {}) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as a, zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for n in a.namelist():
            x = a.read(n)
            for old, new in change.get(n, ()):
                assert old in x, old
                x = x.replace(old, new, 1)
            z.writestr(n, x)
        for n, x in add.items():
            z.writestr(n, x)
    return b.getvalue()


def go(data, name, target=None):
    e = engine()
    c = e.create_case()
    d = e.run(c, data, name)
    cov = {x["what"]: x["status"] for x in e.review(c)["documents"][d]["coverage"] if x["count"]}
    if any(s in ("low_confidence", "unreadable") for s in cov.values()):
        e.accept_coverage(c, d)
    return e, c, release(e, c, d, target)[0], cov


def docx() -> bytes:
    from docx import Document
    d = Document()
    d.core_properties.author = CANARY
    d.core_properties.title = CANARY
    d.add_paragraph("Ava Lee did well.")
    b = io.BytesIO()
    d.save(b)
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    extra = (f'<w:p><w:del w:id="1" w:author="{CANARY}"><w:r><w:delText>{CANARY} old</w:delText></w:r></w:del>'
             f'<w:ins w:id="2" w:author="{CANARY}"><w:r><w:t>Mia Lee new</w:t></w:r></w:ins></w:p>'
             f'<w:p><w:r><w:drawing><wp:docPr xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" id="1" name="x" descr="{CANARY}"/></w:drawing></w:r></w:p>'
             f'<w:p><w:r><w:instrText>AUTHOR {CANARY}</w:instrText></w:r></w:p>').encode()
    return patch(b.getvalue(), {"word/document.xml": [(b"<w:sectPr", extra + b"<w:sectPr")]}, {
        "word/comments.xml": f'<w:comments xmlns:w="{w}"><w:comment w:id="0" w:author="{CANARY}"><w:p><w:r><w:t>{CANARY}</w:t></w:r></w:p></w:comment></w:comments>',
        "word/embeddings/oleObject1.bin": CANARY, "docProps/custom.xml": f"<Properties>{CANARY}</Properties>",
        "word/media/image1.png": CANARY, "word/afchunk.html": CANARY})


@pytest.mark.parametrize("target", ["docx", "txt", "md", "pdf"])
def test_word_layers(target):
    if target == "pdf" and not shutil.which("soffice"):
        pytest.skip("needs LibreOffice")
    e, c, data, cov = go(docx(), "a.docx", target)
    assert CANARY.encode() not in inside(data) and b"Lee" not in inside(data)
    for what in ("tracked deletions", "comments", "embedded files", "images", "custom data parts"):
        assert cov[what] == "removed", cov
    assert cov["tracked insertions"] == "included" and cov["embedded sub-documents"] == "unreadable"


def xlsx() -> bytes:
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, Reference
    from openpyxl.comments import Comment
    from openpyxl.workbook.defined_name import DefinedName
    wb = Workbook()
    s = wb.active
    s.append(["Student", "Student ID", "Score", "Note"])
    s.append(["Ava Lee", "00123", 9, f'=IF(1,"ok","{CANARY}")'])
    s.append(["Mia Lee", "00456", 7, "'=1+1"])
    s["A2"].comment = Comment(CANARY, CANARY)
    s["A2"].hyperlink = f"https://example.org/{CANARY}"
    s["C2"].number_format = f'0" {CANARY}"'
    s.oddHeader.center.text = CANARY
    s.column_dimensions["B"].hidden = True
    ch = BarChart()
    ch.title = CANARY
    ch.add_data(Reference(s, min_col=3, min_row=1, max_row=3), titles_from_data=True)
    s.add_chart(ch, "F2")
    h = wb.create_sheet(f"{CANARY} private")
    h.sheet_state = "hidden"
    h.append(["Student", "Score"])
    h.append(["Ava Lee", 5])
    wb.defined_names["x"] = DefinedName("x", attr_text=f'"{CANARY}"')
    wb.properties.creator = CANARY
    b = io.BytesIO()
    wb.save(b)
    return patch(b.getvalue(), {}, {
        "xl/pivotCache/pivotCacheDefinition1.xml": f"<pivotCacheDefinition><s v='{CANARY}'/></pivotCacheDefinition>",
        "xl/embeddings/oleObject1.bin": CANARY})


def test_excel_layers():
    e, c, data, cov = go(xlsx(), "a.xlsx")
    assert CANARY.encode() not in inside(data) and b"Lee" not in inside(data)
    for what in ("formulas", "comments and notes", "charts", "pivot table caches", "embedded files", "link addresses",
                 "defined names", "page headers and footers"):
        assert cov[what] == "removed", (what, cov)
    assert cov["hidden sheets"] == cov["hidden rows and columns"] == "included"
    from openpyxl import load_workbook
    back = load_workbook(io.BytesIO(e.restore_file(c, data, "a.xlsx")[0]))
    assert [x.value for x in back.worksheets[0]["B"]] == ["Student ID", "00123", "00456"]          # leading zeros
    assert back.worksheets[1]["A2"].value == "Ava Lee" and back.worksheets[0]["C2"].value == 9


def test_csv_cells_cannot_run():
    src = "Student,Note\nAva Lee,=HYPERLINK(\"http://x\")\nMia Lee,+1+cmd\nAva Lee,@SUM(1)\nMia Lee,-3\n"
    e, c, data, _ = go(src.replace('"', '""').replace('=HYPERLINK(""http://x"")', '"=HYPERLINK(""x"")"').encode(), "a.csv")
    import csv
    cells = [r[1] for r in csv.reader(io.StringIO(data.decode("utf-8-sig")))][1:]
    assert all(not re.match(r"[=+@]", x) for x in cells) and cells[3] == "-3"


def test_a_pdf_holds_nothing_under_its_page():
    if not shutil.which("soffice"):
        pytest.skip("needs LibreOffice")
    import pdfplumber
    e, c, data, _ = go(b"Ava Lee, phone 512-555-0101, met Mia Lee.", "a.txt", "docx")
    e, c, data, _ = go(docx(), "a.docx", "pdf")
    import zlib
    streams = b"".join(zlib.decompressobj().decompress(x) for x in re.findall(rb"stream\r?\n(.*?)endstream", data, re.S) if x[:1] == b"x")
    with pdfplumber.open(io.BytesIO(data)) as p:
        text = "".join(x.extract_text() for x in p.pages)
        assert "PERSON_" in text and not p.doc.catalog.get("Names") and all(not x.annots for x in p.pages)
    assert b"Lee" not in data + streams and CANARY.encode() not in data + streams


def bomb(**names) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", "<x/>")
        for n, x in names.items():
            z.writestr(n.replace("__", "/"), x)
    return b.getvalue()


@pytest.mark.parametrize("name, data, code", [
    ("a.docx", lambda: bomb(big=b"0" * 400_000_000), "limit_exceeded"),
    ("a.docx", lambda: bomb(**{f"n{i}": "x" for i in range(20_000)}), "limit_exceeded"),
    ("a.docx", lambda: bomb(**{"..__..__etc": "x"}), "unreadable_document"),
    ("a.docx", lambda: bomb(**{"word__a.xml": '<!DOCTYPE a [<!ENTITY b SYSTEM "file:///etc/passwd">]><a>&b;</a>'}), "unreadable_document"),
    ("a.xlsx", lambda: b"PK\x03\x04broken", "unreadable_document"), ("a.pdf", lambda: b"<html>", "unreadable_document"),
    ("a.png", lambda: b"%PDF-1.4", "unreadable_document"), ("a.txt", lambda: b"PK\x03\x04", "unreadable_document"),
    ("a.docx", lambda: b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 600, "unreadable_document"), ("a.exe", lambda: b"MZ", "unsupported_format")])
def test_hostile_files_are_refused(name, data, code):
    e = engine()
    c = e.create_case()
    with pytest.raises(DocAnonError) as x:
        e.run(c, data(), name)
    assert x.value.code == code


@pytest.mark.skipif(not shutil.which("soffice"), reason="needs LibreOffice")
@pytest.mark.parametrize("src, ext", [("docx", "doc"), ("docx", "odt"), ("docx", "rtf"), ("xlsx", "xls"), ("xlsx", "ods")])
def test_older_and_open_formats(tmp_path, src, ext):
    p = tmp_path / f"a.{src}"
    if src == "docx":
        from docx import Document
        d = Document()
        d.core_properties.author = CANARY
        d.add_paragraph("Ava Lee did well.")
        d.save(p)
    else:
        from openpyxl import Workbook
        wb = Workbook()
        wb.active.append(["Student", "Score"])
        wb.active.append(["Ava Lee", 9])
        wb.properties.creator = CANARY
        wb.save(p)
    subprocess.run(["soffice", f"-env:UserInstallation=file://{tmp_path}/lo", "--headless", "--convert-to", ext, "--outdir", str(tmp_path), str(p)],
                   check=True, capture_output=True, timeout=100)
    e, c, data, _ = go((tmp_path / f"a.{ext}").read_bytes(), f"a.{ext}")
    assert b"PERSON_" in inside(data) and b"Lee" not in inside(data) and CANARY.encode() not in inside(data)
