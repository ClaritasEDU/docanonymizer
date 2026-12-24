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
        for tag, v in mask:
            assert nz.squash(v) not in text, (t, tag, v)
        for v in keep:
            assert nz.squash(v) in text, (t, v)
        assert "Olive" not in str(man) and name not in str(man)


@pytest.mark.parametrize("name", CORPUS)
def test_the_first_check_never_says_ready_over_a_leak(name):
    """Without any reviewer action the state is honest: ready only if clean."""
    _, data, mask, _ = CORPUS[name]
    e = engine()
    cid = e.create_case()
    did = e.run(cid, data, name)
    b = e.build(cid, did)
    if b["state"] == "READY FOR APPROVED AI":
        e.approve(cid, did, b["digest"])
        text = nz.squash(everything(e.artifact(cid, did)[0]))
        assert not [v for _, v in mask if nz.squash(v) in text]
