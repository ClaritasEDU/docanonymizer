"""Helpers for core tests. No Flask, no network, no app config."""
import json
import re


def steady(text: str) -> str:
    """Without random codes, digests and signatures, which can hold any three
    letters or digits by chance. Look for leaks in what is left."""
    return re.sub(r"[0-9A-Fa-f]{16,}|[A-Za-z0-9+/=]{40,}", "", text)


class StubModel:
    """Reports `items` that occur in the prompt; everything else is on the
    deterministic detectors."""
    name = "stub"

    def __init__(self, items=(), raw=None):
        self.items, self.raw, self.calls = list(items), raw, []

    def complete(self, prompt, schema=None):
        self.calls.append(prompt)
        if self.raw is not None:
            return self.raw
        return json.dumps([{"text": t, "type": k} for t, k in self.items if t in prompt])


def engine(items=(("Ava Lee", "PERSON"), ("Mia Lee", "PERSON")), **kw):
    from docanon.core.engine import Engine
    from docanon.security.store import MemoryStore
    kw.setdefault("model", StubModel(items))
    return Engine(kw.pop("store", None) or MemoryStore(), **kw)


def release(e, cid, did, target=None, unknown=True, **kw):
    if unknown:
        e.leave_unknown(cid, **kw)
    r = e.build(cid, did, target, **kw)
    assert r["state"] == "READY FOR APPROVED AI", r["issues"]
    e.approve(cid, did, r["digest"], **kw)
    return e.artifact(cid, did, **kw)
