"""Release gate 1 and 6: nothing in the labelled corpus gets out, in any
output format, and the facts the analysis needs stay in."""

import io
import zipfile

import pytest

from benchmarks.corpus import corpus
from docanon.core import normalize as nz
from tests.core_helpers import engine, release

CORPUS = {n: (n, d, m, k) for n, d, m, k in corpus()}


def everything(data: bytes) -> str:
    """All text in the file, including every part of an archive."""
    if data[:2] == b"PK":
        import re
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            parts = [z.read(n).decode("utf-8", "replace") for n in z.namelist()]
        return "\n".join(p + "\n" + re.sub(r"<[^>]+>", "", p) for p in parts)
    if data[:4] == b"%PDF":
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as p:
            return "\n".join(x.extract_text() or "" for x in p.pages) + str(p.metadata)
    return data.decode("utf-8")


def leaked(text: str, mask, keep) -> list[str]:
    """Whole values, and every word of a name: "[PERSON_...] Brandt" is a leak."""
    allowed = " ".join(nz.squash(v) for v in keep)
    bad = [v for _, v in mask if nz.squash(v) in text]
    for t, v in mask:
        if t == "PERSON":
            for w in nz.name_parts(v):
                for i in range(max(1, len(w) - 4)):             # also most of a word: "hitfield"
                    if len(w[i:]) >= 4 and w not in allowed and w[i:] in text:
                        bad.append(w[i:])
    return bad


@pytest.mark.parametrize("name", CORPUS)
def test_no_labelled_value_is_released(name):
    _, data, mask, keep = CORPUS[name]
    e = engine()                    # the deterministic detectors alone; the stub model reports nothing
    cid = e.create_case()
    did = e.run(cid, data, name)
    targets = e.case(cid)["documents"][0]["targets"]
    assert targets
    e.leave_unknown(cid)
    e.accept_coverage(cid, did)
    for t in targets:
        b = e.build(cid, did, t)
        assert b["state"] == "READY FOR APPROVED AI", (t, b["issues"])
        e.approve(cid, did, b["digest"])
        out, man = e.artifact(cid, did)
        text = nz.squash(everything(out))
        assert not leaked(text, mask, keep), t
        for v in keep:
            assert nz.squash(v) in text, (t, v)
        assert "Olive" not in str(man) and name not in str(man)


@pytest.mark.parametrize("name", CORPUS)
def test_the_first_check_never_says_ready_over_a_leak(name):
    """Without any reviewer action the state is honest: ready only if clean."""
    _, data, mask, keep = CORPUS[name]
    e = engine()
    cid = e.create_case()
    did = e.run(cid, data, name)
    b = e.build(cid, did)
    if b["state"] == "READY FOR APPROVED AI":
        e.approve(cid, did, b["digest"])
        text = nz.squash(everything(e.artifact(cid, did)[0]))
        assert not leaked(text, mask, keep)


@pytest.mark.parametrize("line,left", [
    ("Teacher: Grace Whitfield called", "Teacher: [] called"),
    ("Contact: Zöe  Br\u200bandt, now", "Contact: [], now"),
    ("Dear Mr. Ivo Q. Zandstra,", "Dear Mr. [],"),
    ("Student Ava W Kowalczykowna left", "Student [] left"),
    ("We met Ava Quillfeather today", "We met [] today"),
])
def test_a_name_goes_whole(line, left):
    import re
    e = engine(items=())
    cid = e.create_case()
    did = e.run(cid, line.encode(), "n.txt")
    out = e.preview(cid, did)["blocks"].get("s1/b0", line)
    assert re.sub(r"\[PERSON_\w+\]", "[]", out) == left


def test_a_model_that_reports_half_a_word_cannot_leave_the_other_half():
    e = engine(items=(("Quillf", "PERSON"),))
    cid = e.create_case()
    did = e.run(cid, b"We met with Ava Quillfeather.", "n.txt")
    assert "eather" not in str(e.preview(cid, did)["blocks"])


def test_the_final_check_blocks_a_half_replaced_word():
    from docanon.core.verify import verify
    for text in ("Teacher: [PERSON_" + "A1" * 16 + "]hitfield", "Mrs. Whit[PERSON_" + "A1" * 16 + "]"):
        issues, _ = verify(text.encode(), "txt", originals={}, allowed_values=set(), accepted=set())
        assert any(i.severity == "block" for i in issues)
