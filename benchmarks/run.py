"""Measure on made-up data: `python -m benchmarks.run [--model-url URL --model NAME]`.

Without a model this measures the rules alone. The corpus is small and
synthetic, so the numbers compare versions and machines; they do not predict
how many names a real document would lose. Prints counts and times only.
"""

from __future__ import annotations

import argparse
import json
import platform
import random
import resource
import time

from docanon import Anonymizer, OllamaModel, OpenAIModel
from docanon.core import normalize as nz

from .corpus import corpus


def big_roster(rows: int) -> bytes:
    r = random.Random(7)
    first, last = ["Ava", "Noah", "Mia", "Omar", "Lucia", "Ben", "Ruth", "Ivo"], ["Lee", "Haddad", "Ortiz", "Sample", "Example", "Kim"]
    out = ["Student,Student ID,Parent,Parent Email,Score"]
    for i in range(rows):
        a, b = r.choice(first), r.choice(last)
        out.append(f"{a} {b},{10000 + i},{r.choice(first)} {b},family{i // 2}@example.com,{r.randint(50, 100)}")
    return "\n".join(out).encode()


def namesakes() -> tuple[bytes, list[str]]:
    """Same names, with the truth: which rows are one person."""
    rows = [("Ava Lee", "101", "one@example.com", "a"), ("Ava Lee", "102", "two@example.com", "b"), ("Ava Lee", "101", "one@example.com", "a"),
            ("Ava Lee", "102", "two@example.com", "b"), ("Noah Kim", "201", "three@example.com", "c"), ("Noah Kim", "201", "three@example.com", "c"),
            ("Mia Ortiz", "301", "four@example.com", "d"), ("Mia Ortiz", "302", "four@example.com", "e")]
    return "\n".join(["Student,Student ID,Email"] + [",".join(r[:3]) for r in rows]).encode(), [r[3] for r in rows]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--model-url", default="")
    p.add_argument("--model", default="")
    p.add_argument("--model-style", default="ollama", choices=("ollama", "openai"))
    p.add_argument("--rows", type=int, default=5000)
    a = p.parse_args()
    model = (OllamaModel if a.model_style == "ollama" else OpenAIModel)(a.model_url, a.model) if a.model_url else None
    e = Anonymizer(model=model, require_model=False)
    files, want_all, hit_all, keep_all, lost_all = [], 0, 0, 0, 0
    for name, data, must_mask, must_keep in corpus():
        c, t = e.create_case(), time.perf_counter()
        d = e.run(c, data, name)
        sec = time.perf_counter() - t
        rv = e.review(c)["documents"][d]
        found = " | ".join(nz.squash(f["text"]) for f in rv["findings"])
        text = " ".join(nz.squash(b["text"]) for s in rv["sections"] for b in s["blocks"])
        # Values the reader leaves out on purpose (hidden layers) cannot leak and are not counted.
        want = [v for _, v in must_mask if nz.squash(v) in text]
        hit = [v for v in want if nz.squash(v) in found]
        lost = [v for v in must_keep if nz.squash(str(v)) in found.split(" | ")]
        files.append({"file": name, "values": len(want), "found_first_pass": len(hit), "kept_values": len(must_keep), "masked_by_mistake": len(lost), "seconds": round(sec, 2)})
        want_all, hit_all, keep_all, lost_all = want_all + len(want), hit_all + len(hit), keep_all + len(must_keep), lost_all + len(lost)
    data, truth = namesakes()
    c = e.create_case()
    d = e.run(c, data, "n.csv")
    who = {m["loc"]: q["id"] for q in e.review(c)["people"] for m in q["mentions"]}
    ids = [who[f"s1/r{i + 1}/c0"] for i in range(len(truth))]
    pairs = [(i, j) for i in range(len(ids)) for j in range(i)]
    joined, same = {x for x in pairs if ids[x[0]] == ids[x[1]]}, {x for x in pairs if truth[x[0]] == truth[x[1]]}
    big, c, t = big_roster(a.rows), e.create_case(), time.perf_counter()
    d = e.run(c, big, "big.csv")
    read = time.perf_counter() - t
    e.leave_unknown(c)
    e.accept_coverage(c, d)
    t = time.perf_counter()
    r = e.build(c, d)
    print(json.dumps({
        "machine": f"{platform.system()} {platform.machine()} Python {platform.python_version()}", "model": a.model or None, "files": files,
        "first_pass_recall": round(hit_all / want_all, 3), "masked_by_mistake": f"{lost_all} of {keep_all}",
        "identity": {"pairs_joined": len(joined), "pairs_that_should_join": len(same), "wrong_joins": len(joined - same), "missed_joins": len(same - joined)},
        "large_sheet": {"rows": a.rows, "read_s": round(read, 1), "build_and_verify_s": round(time.perf_counter() - t, 1), "state": r["state"]},
        "peak_memory_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024}, indent=2))


if __name__ == "__main__":
    main()
