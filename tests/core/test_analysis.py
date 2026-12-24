import json

import pytest

from docanon.core.errors import DocAnonError, ModelError, ReleaseBlocked
from tests.core_helpers import StubModel, engine, release

A = b"Student,Student ID,Fund,Gift Amount\nAva Lee,00123,Roof,45.50\nNoah Lee,00124,Roof,$1,000.00\nAva Lee,00123,Music,20\n".replace(b"$1,000.00", b'"$1,000.00"')
B = b"Student,Student ID,Fund,Gift Amount\nAva Lee,00123,Roof,45.50\nNoah Lee,00124,Roof,900\nOmar Haddad,00130,Roof,5\n"


class Script(StubModel):
    """Plays the detector, then answers analysis prompts from a list."""
    def __init__(self, *answers):
        super().__init__([("Ava Lee", "PERSON"), ("Noah Lee", "PERSON")])
        self.answers = list(answers)

    def complete(self, prompt, schema=None):
        if "You find personal information" in prompt:
            return super().complete(prompt, schema)
        self.calls.append(prompt)
        a = self.answers.pop(0)
        return a(prompt) if callable(a) else json.dumps(a)


def case(model, *files):
    e = engine(model=model)
    cid = e.create_case()
    dids = [e.run(cid, f, f"f{i}.{'csv' if b',' in f[:20] else 'txt'}") for i, f in enumerate(files)]
    e.leave_unknown(cid)
    for d in dids:
        release(e, cid, d, "csv" if "csv" in next(x for x in e.case(cid)["documents"] if x["id"] == d)["targets"] else "txt", unknown=False)
    return e, cid


def test_arithmetic_is_done_by_code_with_places():
    e, cid = case(Script(), A)
    r = e.calculate(cid, {"op": "sum", "table": 0, "column": "Gift Amount", "group_by": "Fund"})
    assert {x["group"]: x["value"] for x in r["results"]} == {"Roof": "1045.50", "Music": "20"}
    assert r["results"][0]["cites"][0]["loc"] == "s1/r1/c3"
    assert e.calculate(cid, {"op": "distinct", "column": "Student"})["results"][0]["value"] == 2
    assert e.calculate(cid, {"op": "count", "where": [{"column": "gift amount", "test": ">", "value": "40"}]})["results"][0]["value"] == 2
    assert "Lee" not in json.dumps(e.calculate(cid, {"op": "list", "column": "Student"}))
    for bad in ({"op": "eval"}, {"op": "sum"}, {"op": "sum", "column": "Nope"}, {"op": "sum", "table": 9, "column": "x"},
                {"op": "count", "where": [{"column": "Fund", "test": "__import__"}]}, "x"):
        with pytest.raises(DocAnonError):
            e.calculate(cid, bad)


def test_two_files_are_compared_by_token():
    e, cid = case(Script(), A.replace(b"Ava Lee,00123,Music,20\n", b""), B)
    r = e.calculate(cid, {"op": "compare", "table": 0, "table2": 1, "key": "Student"})
    assert [(d["column"], d["first"], d["second"]) for d in r["different"]] == [("Gift Amount", "$1,000.00", "900")]
    assert len(r["only_in_second"]) == 1 and not r["only_in_first"]


def test_a_question_in_words_becomes_a_calculation():
    e, cid = case(Script({"kind": "calculation", "op": "average", "table": 0, "column": "Gift Amount"}), A)
    r = e.ask(cid, "What is the average gift?")
    assert r["results"][0]["value"] == "355.17" and "Lee" not in e.model.calls[-1]


def test_statements_without_a_real_source_are_marked():
    def answer(prompt):
        return json.dumps({"statements": [
            {"text": "The meeting is on May 4.", "cites": ["P1"]}, {"text": "The meeting is on May 9.", "cites": ["P1"]},
            {"text": "Everyone agreed.", "cites": ["P99"]}, {"text": "No source."}]})
    e, cid = case(Script(answer), b"The board meets on May 4 with Ava Lee.\nNoah Lee takes minutes.\n")
    r = e.ask(cid, "When is the meeting?")
    assert [s["supported"] for s in r["statements"]] == [True, False, False, False]
    assert r["statements"][0]["cites"] == [{"document": "Document 1", "loc": "s1/b0"}]


def test_only_approved_content_is_analysed():
    e = engine()
    cid = e.create_case()
    e.run(cid, A, "a.csv")
    with pytest.raises(ReleaseBlocked):
        e.ask(cid, "Who?")
    e, cid = case(Script("junk"), A)
    with pytest.raises(ModelError):
        e.ask(cid, "Who?")


def test_a_plain_table_has_a_header_too():
    e = engine()
    cid = e.create_case()
    release(e, cid, e.run(cid, b"Item,Score\nLamp,3\nTable,5\n", "n.csv"))
    assert e.calculate(cid, {"op": "sum", "column": "Score"})["results"][0]["value"] == "8"
