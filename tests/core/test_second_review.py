"""One test for each finding of the second independent review (core)."""
import io
import re
import time

import pytest

from tests.core_helpers import engine, release, steady

T = re.compile(r"\[([A-Z]+)_([0-9A-F]{32})\]")


def run(data, name, items=(), **kw):
    e = engine(items)
    c = e.create_case(**kw)
    d = e.run(c, data if isinstance(data, bytes) else data.encode(), name)
    return e, c, d


def out(e, c, d, target=None):
    e.leave_unknown(c)
    r = e.build(c, d, target)
    return r, e.preview(c, d)["blocks"]


def people(e, c):
    return [len(p["mentions"]) for p in e.review(c)["people"]]


def docx_table(rows, before=()):
    from docx import Document
    w = Document()
    for x in before:
        w.add_paragraph(x)
    t = w.add_table(len(rows), len(rows[0]))
    for i, r in enumerate(rows):
        for j, v in enumerate(r):
            t.cell(i, j).text = v
    b = io.BytesIO()
    w.save(b)
    return b.getvalue()


FORM = [["Name", "Ava Lee"], ["Student ID", "48213"], ["DOB", "03/02/2014"], ["Password", "bluebird7"], ["Medication", "Keppra"]]


def test_1_titles_down_the_side():
    from openpyxl import Workbook
    wb = Workbook()
    for r in FORM:
        wb.active.append(r)
    b = io.BytesIO()
    wb.save(b)
    for data, name in ((b.getvalue(), "f.xlsx"), (docx_table(FORM), "f.docx")):
        e, c, d = run(data, name)
        r, bl = out(e, c, d)
        got = " ".join(bl.values())
        assert r["state"] == "READY FOR APPROVED AI", r["issues"]
        assert len(bl) == 5 and not re.search("Ava|48213|2014|bluebird|Keppra", steady(got))
        assert e.review(c)["people"][0]["mentions"][0]["evidence"]["id_number"] == ["48213"]


def test_1_side_titles_in_pairs_and_for_two_people():
    pairs = [["Name", "Ava Lee", "DOB", "03/02/2014"], ["Student ID", "48213", "Homeroom", "12"]]
    e, c, d = run(docx_table(pairs), "p.docx")
    assert not re.search("Ava|48213|2014", steady(" ".join(out(e, c, d)[1].values()))) and len(out(e, c, d)[1]) == 3
    two = [["Name", "Ava Lee", "Noah Kim"], ["Student ID", "48213", "48999"], ["DOB", "03/02/2014", "07/09/2014"]]
    e, c, d = run(docx_table(two), "t.docx")
    assert sorted(p["mentions"][0]["evidence"]["id_number"][0] for p in e.review(c)["people"]) == ["48213", "48999"]


def test_1_a_list_of_contacts_is_still_a_table():
    e, c, d = run("Contact,Name,Phone\nMother,Ann Lee,512-555-0101\nFather,Ben Lee,512-555-0102\n", "c.csv")
    bl = out(e, c, d)[1]
    assert T.fullmatch(bl["s1/r1/c1"]) and T.fullmatch(bl["s1/r2/c2"])


def test_1_labelled_lines():
    e, c, d = run("Parent: Zyanya Quetzalli\nMedication: Keppra\nLocal ID: 48213\n", "a.txt")
    assert not re.search("Zyanya|Quetz|Keppra|48213", steady(" ".join(out(e, c, d)[1].values()))) and len(out(e, c, d)[1]) == 3


def test_2_sorted_rows_get_their_own_values_back():
    e, c, d = run("Student,DOB,Password,Score\nAva Lee,2014-03-02,alpha77,1\nNoah Kim,2014-07-09,bravo88,2\n", "a.csv", profile="academic")
    raw = release(e, c, d)[0].decode().split("\r\n")
    assert "2014," in raw[1] and "REMOVED" in raw[1]
    swapped = "\n".join([raw[0], raw[2], raw[1]]).encode()
    got, _, rep = e.restore_file(c, swapped, "back.csv")
    assert b"Noah Kim,2014-07-09,bravo88,2" in got and b"Ava Lee,2014-03-02,alpha77,1" in got
    # The row no longer says whose it is: the short form stays, and is reported.
    names = [T.search(x).group() for x in raw[1:3]]
    crossed = "\n".join([raw[0], raw[1].replace(names[0], "someone"), raw[2]]).encode()
    got, _, rep = e.restore_file(c, crossed, "back.csv")
    assert b"alpha77" not in got and b"03-02" not in got and rep.kept_short == 2


@pytest.mark.parametrize("rows", [
    "Ava Lee,3\nAva Lee,7", "Juan Carlos Lopez Garcia,3\nJuan Pablo Ruiz Garcia,7", "John Smith,3\nJohn Smith Jr.,7"])
def test_3_same_name_on_two_rows_is_never_joined_silently(rows):
    e, c, d = run("Student,Grade\n" + rows + "\n", "a.csv")
    rv = e.review(c)
    assert people(e, c) == [1, 1]
    assert len(rv["questions"]) == (0 if "Juan" in rows else 1)          # different middle names: no question needed


def test_3_two_ids_in_one_paragraph():
    e, c, d = run("John Smith, student ID 00123, moved up. John Smith, student ID 00777, was held back. John Smith cried.", "a.txt")
    assert people(e, c) == [1, 1, 1] and e.review(c)["questions"]


def test_3_father_and_son_share_everything():
    e, c, d = run("Donor,Email,Phone\nJohn Smith,js@example.org,512-555-0101\nJohn Smith Jr.,js@example.org,512-555-0101\n", "a.csv")
    assert people(e, c) == [1, 1] and len(e.review(c)["questions"]) == 1


def pdf(content: str) -> bytes:
    body = content.encode()
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
            b"<</Length %d>>stream\n%s\nendstream" % (len(body), body), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    data, at = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        at.append(len(data))
        data += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    return data + b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % x for x in at) \
        + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(data)


@pytest.mark.parametrize("matrix", ["0 1 -1 0 300 200", "0 -1 1 0 300 600", "-1 0 0 -1 500 400"])
def test_5_sideways_pdf_text(matrix):
    e, c, d = run(pdf("BT /F1 12 Tf 60 700 Td (Quarterly summary of the reading program for all readers) Tj ET "
                      f"BT /F1 12 Tf {matrix} Tm (Parent: Zyanya Quetzalli, phone 512-555-0101) Tj ET"), "r.pdf")
    got = " ".join(out(e, c, d)[1].values())
    assert "[PERSON_" in got and "[PHONE_" in got and not re.search("Zyanya|illaz|555", steady(got))


def test_6_other_spellings_of_known_names():
    src = "Student,Notes\nZyanya Quetzalli,ZYANYA hit a peer and zyanya cried\nBo Li,Bo was absent\nGrace Kim,Grace cried\n"
    e, c, d = run(src, "a.csv")
    r, bl = out(e, c, d)
    assert not re.search("(?i)zyanya", bl["s1/r1/c1"]) and "Bo" not in bl["s1/r2/c1"]
    assert r["state"] == "REVIEW REQUIRED" and [i["text"] for i in r["issues"]] == ["Grace"]


def test_6_names_from_another_file():
    e, c, d = run("Student,Score\nZyanya Quetzalli,3\n", "a.csv")
    d2 = e.run(c, b"Later zyanya left early.", "b.txt")
    e.leave_unknown(c)
    assert [i["text"] for i in e.build(c, d2)["issues"]] == ["zyanya"]


def test_7_mask_covers_the_parts():
    e, c, d = run("Zyx Qar met them. That is Zyx's bag. Qar too.", "a.txt")
    assert e.mask(c, "Zyx Qar") >= 3
    assert not re.search("Zyx|Qar", out(e, c, d)[1]["s1/b0"])


def test_8_different_people_moves_nobody():
    src = "Student,Student ID,Score\nAva Lee,00123,1\nAva Lee,00123,2\nAva Lee,,3\n"
    e, c, d = run(src, "a.csv")
    for q in e.review(c)["questions"]:
        if q["kind"] == "same_person":
            e.decide(c, "different", item=q["id"], mentions=[m["id"] for m in q["mentions"]])
        else:
            e.decide(c, "unknown", item=q["id"], mentions=[m["id"] for m in q["mentions"]])
    assert sorted(people(e, c)) == [1, 2] and not e.review(c)["questions"]
    e2, c, d = run("Student,Email\nAva Lee,a@example.org\nAva Lee,a@example.org\n", "a.csv")
    q = e2.review(c)["questions"][0]
    e2.decide(c, "different", item=q["id"], mentions=[m["id"] for m in q["mentions"]])
    assert people(e2, c) == [1, 1] and not e2.review(c)["questions"]
    e2.decide(c, "undo")
    assert len(e2.review(c)["questions"]) == 1


def test_10_column_titles():
    e, c, d = run("Student,Local ID,Paid By ID,Birth,Score\nAva Lee,48213,5125550101,03/02/2014,9\n", "a.csv")
    assert len(out(e, c, d)[1]) == 4
    q = "Timestamp,What is your child's full legal name exactly as printed on the birth certificate?,Please enter your child's date of birth using the month/day/year format\n"
    e, c, d = run(q + "1/2/2026,Zyanya Quetzalli,3/2/2014\n", "a.csv")
    assert len(out(e, c, d)[1]) == 2
    e, c, d = run("Class roster, fall\nStudent;Date of birth;Local ID\nZyanya Quetzalli;3/2/2014;48213\n", "a.csv")
    assert len(out(e, c, d)[1]) == 3


def test_12_nothing_disappears_without_a_note():
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["Item", "Score"])
    wb.active.oddHeader.center.text = "Ava Lee"
    b = io.BytesIO()
    wb.save(b)
    e, c, d = run(b.getvalue(), "h.xlsx")
    assert any(x["what"] == "page headers and footers" for x in e.review(c)["documents"][d]["coverage"])


def test_13_different_ids_and_phones_keep_their_own_value():
    src = "Student,Student ID,Phone\nAva Lee,1-23,512-555-0101 (Mia)\nNoah Kim,12-3,512-555-0101 (work)\n"
    e, c, d = run(src, "a.csv")
    assert e.restore_file(c, release(e, c, d)[0], "a.csv")[0].decode().replace("\r", "") == src


def test_14_written_with_other_separators():
    e, c, d = run("SSN: 123 - 45 - 6789\nssn 123.45.6789\ncall 512-5550101 or 512/555-0102\nstudent id - 48213\nsee facebook.com/ava.lee.2014\n"
                  "SSN last four is 4821", "a.txt")
    assert not re.search(r"\d{3}(?![0-9A-F]*\])|facebook", re.sub(T, "", " ".join(out(e, c, d)[1].values()))) and len(out(e, c, d)[1]) == 6


def test_15_and_16_large_inputs_stay_fast():
    t = time.perf_counter()
    e, c, d = run(docx_table([["Item", "Note", "A", "B", "C", "D"]] + [[f"i{i}", "ok", "1", "2", "3", "4"] for i in range(120)]), "t.docx")
    out(e, c, d)
    took = time.perf_counter() - t
    e, c, d = run("Donor,Email,Phone,Gift\n" + "".join(f"Ava Lee,ava@example.com,512-555-0101,{i}\n" for i in range(450)), "g.csv")
    assert people(e, c) == [450] and not e.review(c)["questions"]
    e, c, d = run("Donor,Gift\n" + "".join(f"Ava Lee,{i}\n" for i in range(450)), "g.csv")
    qs = e.review(c)["questions"]
    assert len(qs) == 1 and len(qs[0]["mentions"]) == 450
    e.decide(c, "same", item=qs[0]["id"], target=qs[0]["mentions"][0]["id"], mentions=[m["id"] for m in qs[0]["mentions"][1:]], whole_person=True)
    assert people(e, c) == [450]
    t = time.perf_counter()
    run("Ava-" * 5000, "x.txt")
    assert time.perf_counter() - t < 10 and took < 15


def test_17_made_up_tokens_are_reported():
    e, c, d = run("Ava Lee left.", "a.txt")
    h = T.search(release(e, c, d)[0].decode())[2]
    for bad in ("[PERSON_1]", "[PERSON]", h[:20], f"{h[:16]} {h[16:]}", "[PERSON_2] and [SECRET REMOVED]"):
        text, rep = e.restore_text(c, f"x {bad} y")
        assert rep.unresolved and text == f"x {bad} y", bad
    assert e.restore_text(c, "phone_number and [SECRET REMOVED] and invoice 5124403981")[1].unresolved == []


def test_a_model_that_never_stops_gets_less_text_at_a_time():
    from docanon.core.errors import ModelError
    from docanon.models import _room

    class Loops:
        name, seen = "loops", []

        def complete(self, prompt, schema=None):
            body = prompt.split("<<<DOCUMENT")[1]
            if body.count("Zyx") > 1:
                raise ModelError("cut", code="model_truncated")
            self.seen.append(body)
            return '[{"text": "Zyx Qar", "type": "PERSON"}]'
    e = engine(model=Loops())
    c = e.create_case()
    d = e.run(c, b"Zyx Qar one\nZyx Qar two\nZyx Qar three\n", "a.txt")
    assert len(Loops.seen) == 3 and len(out(e, c, d)[1]) == 3
    with pytest.raises(ModelError):
        e.run(c, b"Zyx Qar and Zyx Qar", "b.txt")
    assert 256 <= _room("x" * 7000, 8192, {}) <= 4096 and _room("x" * 7000, 8192, {"a": 1}) < 4000
