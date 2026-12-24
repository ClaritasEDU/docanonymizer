"""Who is who.

A name is not an identity. Each mention of a person carries the evidence found
beside it (an issued ID, birth date, email, phone, address, household, named
relatives). Mentions are joined only when that evidence says so:

  same issued ID (same issuer)                     -> same person
  two or more independent kinds of evidence agree  -> same person
  different IDs, birth dates or name suffixes      -> never the same person
  one kind agrees                                  -> separate, and ask
  a name alone, one candidate in the same document -> that person (listed)
  a name alone, several candidates, or a first
  name on its own                                  -> unresolved, and ask

A shared address, phone or email alone never joins two people: that is what a
family looks like. Reviewer decisions are a replayable list, so every one can
be undone, and automatic matching never overrides them.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from typing import Optional

from . import normalize as nz
from .detect import Finding, tables
from .ir import Document

AUTO, ASSUMED, UNRESOLVED, REVIEWED = "evidence", "assumed_same_name", "unresolved", "reviewed"
NICK = {}
for _grp in ("robert bob rob bobby", "william bill will billy liam", "elizabeth liz beth betty eliza", "katherine kate katie kathy catherine",
             "margaret maggie peggy meg", "michael mike", "james jim jimmy jamie", "john jack johnny", "richard rick dick ricky",
             "thomas tom tommy", "joseph joe joey", "daniel dan danny", "matthew matt", "christopher chris", "jennifer jen jenny",
             "patricia pat patty trish", "deborah debbie deb", "susan sue susie", "anthony tony", "alexander alex", "alexandra alex",
             "samuel sam", "samantha sam", "benjamin ben", "nicholas nick", "francisco paco", "jose pepe", "guadalupe lupe"):
    for _n in _grp.split():
        NICK.setdefault(_n, set()).update(_grp.split())


@dataclass
class Mention:
    id: str
    doc: str
    loc: str
    start: int
    end: int
    text: str
    role: str = ""
    record: str = ""                                    # row or paragraph it sits in
    ids: dict = field(default_factory=dict)             # issuer -> normalized ID
    dob: str = ""
    evidence: dict = field(default_factory=dict)        # kind -> list of normalized values
    full: str = ""                                      # row first + last name, when split over columns

    @property
    def name(self) -> str:
        return self.full or nz.name(self.text)

    @property
    def key(self) -> str:
        w = self.name.split()
        return f"{w[0]} {w[-1]}" if len(w) > 1 else (w[0] if w else "")

    @property
    def partial(self) -> bool:
        return len(self.name.split()) < 2


@dataclass
class Person:
    id: str
    mentions: list[str]
    status: str
    reasons: list[str] = field(default_factory=list)


@dataclass
class ReviewItem:
    id: str
    kind: str                          # "which_person" | "same_person"
    mentions: list[str]
    candidates: list[str]              # person ids
    why: str


@dataclass
class Resolution:
    persons: dict[str, Person]
    of: dict[str, str]                 # mention id -> person id
    review: list[ReviewItem]
    edges: list[dict]                  # relationships, with their evidence
    households: dict[str, list[str]]


def _mid(doc: str, f: Finding) -> str:
    return "m" + hashlib.sha256(f"{doc}|{f.loc}|{f.start}|{f.end}".encode()).hexdigest()[:20]


_CHILD = {"student", "child", "pupil"}
_ADULT = {"parent", "guardian", "mother", "father", "mom", "dad"}
_SPOUSE = {"spouse", "husband", "wife"}
_SELF = {"", "self", "student", "child", "pupil", "donor", "employee", "member", "patient", "teacher", "staff", "customer",
         "client", "participant", "parishioner", "registrant", "attendee", "volunteer"}


def mentions_of(doc_id: str, doc: Document, found: list[Finding]) -> list[Mention]:
    """People in one document with the evidence beside each."""
    by_loc: dict[str, list[Finding]] = {}
    for f in found:
        if f.source != "wrapped":                      # the second half of a name cut by a line break
            by_loc.setdefault(f.loc, []).append(f)
    out: list[Mention] = []
    in_table: set[str] = set()
    for v in tables(doc):
        for r, cells in sorted(v.rows.items()):
            fs = [(c, f) for c, b in sorted(cells.items()) for f in by_loc.get(b.loc, [])]
            in_table.update(b.loc for b in cells.values())
            rec = f"{doc_id}|{v.section.id}|{v.table}|{r}"
            out += _record(doc_id, rec, fs, v.columns, v.titles)
    for s in doc.sections:
        group: list[Finding] = []
        n = 0
        # A paragraph is a record; short labelled lines that follow each other
        # ("Name: ...", "Phone: ...") read as one card.
        prev_short = False
        for b in s.blocks:
            if b.loc in in_table:
                continue
            short = bool(b.text.strip()) and len(b.text) < 80 and ":" in b.text
            fs = by_loc.get(b.loc, [])
            restart = prev_short and short and any(f.type == "PERSON" for f in fs) and any(f.type == "PERSON" for f in group)
            if not (short and prev_short) or restart:
                out += _record(doc_id, f"{doc_id}|{s.id}|p{n}", [(-1, f) for f in group], {}, {})
                group, n = [], n + 1
            group += fs
            prev_short = short
        out += _record(doc_id, f"{doc_id}|{s.id}|p{n}", [(-1, f) for f in group], {}, {})
    return out


def _record(doc_id, rec, fs, columns, titles) -> list[Mention]:
    people = [(c, f) for c, f in fs if f.type == "PERSON"]
    if not people:
        return []
    ms: list[Mention] = []
    split: dict[str, dict[str, str]] = {}
    for c, f in people:
        role = columns.get(c, ("", ""))[1] if f.source == "column" or c in columns else ""
        role, _, part = (f.role or role).partition(":")
        m = Mention(_mid(doc_id, f), doc_id, f.loc, f.start, f.end, f.text, role or "", rec)
        if part in ("first", "middle", "last"):
            split.setdefault(role, {})[part] = nz.name(f.text)
        ms.append(m)
    for (c, f), m in zip(people, ms):
        part = (f.role or "").partition(":")[2]
        sp = split.get(m.role)
        if part and sp and "last" in sp and "first" in sp:
            m.full = " ".join(x for x in (sp["first"], sp.get("middle", ""), sp["last"]) if x)
    solo = len({m.name for m in ms}) == 1
    subject = [m for m in ms if m.role in _SELF] if columns else ms
    lead = subject[0].name if subject and len({m.name for m in subject}) == 1 else None
    for c, f in fs:
        if f.type == "PERSON":
            continue
        role = f.role or columns.get(c, ("", ""))[1]
        if f.type in ("SID", "ID", "DOB"):
            # An ID or birth date belongs to one person: by column role, else
            # the row's subject, else the only person in the paragraph.
            own = [m for m in ms if role and m.role == role] or (
                [m for m in ms if m.name == lead] if lead and not role or lead and role in _SELF else [])
            own = own if columns else (ms if solo else [])
            if len({m.name for m in own}) != 1:
                own = []
            for m in own:
                if f.type == "DOB":
                    m.dob = m.dob or f.norm
                else:
                    issuer = nz.squash(titles.get(c, "")) or f.type.lower()
                    m.ids.setdefault(issuer, f.norm)
        elif f.type in ("EMAIL", "PHONE", "ADDRESS", "HOUSEHOLD"):
            for m in ms:
                m.evidence.setdefault(f.type.lower(), [])
                if f.norm not in m.evidence[f.type.lower()]:
                    m.evidence[f.type.lower()].append(f.norm)
    names = sorted({m.name for m in ms if not m.partial})
    for m in ms:
        rel = [x for x in names if x != m.name]
        if rel and (columns or len(names) <= 4):
            m.evidence["relative"] = rel
    return ms


def _middle(m: Mention) -> str:
    w = m.name.split()
    return w[1] if len(w) == 3 else ""


def conflict(a: Mention, b: Mention) -> str:
    for iss, v in a.ids.items():
        if iss in b.ids and b.ids[iss] != v:
            return "different ID numbers"
    if a.dob and b.dob and a.dob != b.dob:
        return "different birth dates"
    sa, sb = nz.suffix(a.text), nz.suffix(b.text)
    if sa and sb and sa != sb:
        return "different name suffixes"
    ma, mb = _middle(a), _middle(b)
    if ma and mb and not (ma.startswith(mb) or mb.startswith(ma)):
        return "different middle names"
    if a.record == b.record and a.role != b.role and a.role and b.role:
        return "listed in different roles on one row"
    return ""


def shared(a: Mention, b: Mention) -> list[str]:
    return sorted(k for k in a.evidence if set(a.evidence[k]) & set(b.evidence.get(k, [])))


def _has_evidence(m: Mention) -> bool:
    return bool(m.ids or m.dob or any(m.evidence.values()))


class _Clusters:
    def __init__(self, ms: list[Mention]):
        self.root = {m.id: m.id for m in ms}
        self.mem = {m.id: [m] for m in ms}
        self.why: dict[str, set[str]] = {m.id: set() for m in ms}

    def find(self, i: str) -> str:
        while self.root[i] != i:
            i = self.root[i]
        return i

    def clash(self, a: str, b: str) -> str:
        for x in self.mem[a]:
            for y in self.mem[b]:
                c = conflict(x, y)
                if c:
                    return c
        return ""

    def join(self, a: str, b: str, why: str) -> bool:
        a, b = self.find(a), self.find(b)
        if a == b:
            return True
        if self.clash(a, b):
            return False
        if b < a:
            a, b = b, a
        self.root[b] = a
        self.mem[a] += self.mem.pop(b)
        self.why[a] |= self.why.pop(b) | {why}
        return True


def resolve(ms: list[Mention], decisions: Optional[list[dict]] = None) -> Resolution:
    by_id = {m.id: m for m in ms}
    cl = _Clusters(ms)
    status: dict[str, str] = {}
    review: list[ReviewItem] = []
    groups: dict[str, list[Mention]] = {}
    for m in ms:
        if not m.partial:
            groups.setdefault(m.key, []).append(m)

    # 1. One name repeated in one record is one person (unless roles differ).
    for g in groups.values():
        seen: dict[str, Mention] = {}
        for m in g:
            if m.record in seen:
                cl.join(seen[m.record].id, m.id, "same row or paragraph")
            seen.setdefault(m.record, m)
    # 2. Same issued ID; 3. two independent kinds of evidence. Evidence is
    #    indexed so a 20,000-row sheet does not compare every pair.
    for g in groups.values():
        seen_id: dict[tuple, str] = {}
        for m in g:
            for iss, v in m.ids.items():
                k = (iss, v)
                if k in seen_id:
                    cl.join(seen_id[k], m.id, "same ID number")
                seen_id.setdefault(k, m.id)
        ix: dict[tuple, list[Mention]] = {}
        for m in g:
            for k, vs in m.evidence.items():
                for v in vs:
                    ix.setdefault((k, v), []).append(m)
        near: dict[tuple[str, str], set[str]] = {}
        for (k, _), hit in ix.items():
            reps = list({cl.find(m.id): m for m in hit}.values())[:200]
            for i, a in enumerate(reps):
                for b in reps[i + 1:]:
                    near.setdefault((a.id, b.id), set()).add(k)
        dob = lambda a, b: bool(a.dob and a.dob == b.dob)
        for (a, b), kinds in sorted(near.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            n = len(kinds) + dob(by_id[a], by_id[b])
            if n >= 2:
                cl.join(a, b, "matching " + " and ".join(sorted(kinds) + (["birth date"] if dob(by_id[a], by_id[b]) else [])))

    # 4. What is left with the same name.
    for g in groups.values():
        rich, bare = {}, {}
        for m in g:
            r = cl.find(m.id)
            (rich if any(_has_evidence(x) for x in cl.mem[r]) else bare)[r] = m
        docs = {m.doc for m in g}
        if not rich and bare:
            # A name alone, everywhere. One document: one token. Several: ask.
            per: dict[str, str] = {}
            for r in sorted(bare):
                d = by_id[r].doc
                if d in per:
                    cl.join(per[d], r, "same name in the same document")
                per.setdefault(d, r)
            for r in {cl.find(x) for x in bare}:
                status[r] = ASSUMED if len(cl.mem[r]) > 1 else AUTO
            if len(docs) > 1:
                review.append(ReviewItem("", "same_person", [m.id for m in g], sorted({cl.find(x) for x in per.values()}),
                                         "the same name is in several files with nothing else to compare"))
            continue
        roots = sorted({cl.find(r) for r in rich})
        for r in sorted(bare):
            m = by_id[r]
            here = [x for x in roots if any(y.doc == m.doc for y in cl.mem.get(cl.find(x), []))]
            if len(roots) == 1 and here and not cl.clash(cl.find(roots[0]), cl.find(r)):
                cl.join(roots[0], r, "the only person with this name in the document")
                status.setdefault(cl.find(roots[0]), ASSUMED)
            else:
                status[r] = UNRESOLVED
                review.append(ReviewItem("", "which_person", [x.id for x in cl.mem[cl.find(r)]], roots,
                                         "several people have this name" if len(roots) > 1
                                         else "the name matches someone in another file"))
        roots = sorted({cl.find(r) for r in roots})
        ask = []
        for i, a in enumerate(roots[:60]):
            for b in roots[i + 1:60]:
                if cl.clash(a, b):
                    continue
                k = {x for p in cl.mem[a] for q in cl.mem[b] for x in shared(p, q)}
                disagree = [x for x in ("email", "phone", "address", "household", "relative")
                            if any(p.evidence.get(x) for p in cl.mem[a]) and any(q.evidence.get(x) for q in cl.mem[b]) and x not in k]
                if k or len(disagree) < 2:
                    ask.append((a, b, k))
        for a, b, k in ask:
            review.append(ReviewItem("", "same_person", [cl.mem[a][0].id, cl.mem[b][0].id], [a, b],
                                     f"same name and same {', '.join(sorted(k))}, nothing else to confirm it" if k
                                     else "same name, not enough to tell them apart"))

    # 5. First name or surname alone: only the full name right beside it counts.
    full_by_part: dict[str, set[str]] = {}
    for m in ms:
        if not m.partial:
            for w in m.name.split():
                full_by_part.setdefault(w, set()).add(m.id)
    pending: dict[tuple, list[str]] = {}
    for m in ms:
        if not m.partial:
            continue
        part = m.name
        cand = full_by_part.get(part, set()) | {x for n in NICK.get(part, ()) for x in full_by_part.get(n, ())}
        near_c = {cl.find(x) for x in cand if by_id[x].record == m.record and by_id[x].role in ("", m.role)}
        if len(near_c) == 1 and part in full_by_part and cl.join(next(iter(near_c)), m.id, "full name in the same paragraph"):
            continue
        status[m.id] = UNRESOLVED
        key = (m.doc, part, tuple(sorted({cl.find(x) for x in cand})))
        pending.setdefault(key, []).append(m.id)
    for (_, _, cands), mids in sorted(pending.items()):
        if not cands:
            continue                      # masked with its own neutral token; nobody to confuse it with
        review.append(ReviewItem("", "which_person", mids, list(cands),
                                 "part of a name - could be any of these"))

    res = _finish(ms, cl, status, review)
    return _apply(res, ms, decisions or [])


def _finish(ms, cl, status, review) -> Resolution:
    persons, of = {}, {}
    for r, mem in cl.mem.items():
        st = UNRESOLVED if all(status.get(m.id) == UNRESOLVED for m in mem) else status.get(r, AUTO)
        persons[r] = Person(r, sorted(m.id for m in mem), st, sorted(cl.why.get(r, ())))
        for m in mem:
            of[m.id] = r
    for it in review:
        it.candidates = sorted({of.get(c, c) for c in it.candidates})
        it.id = "q" + hashlib.sha256(("|".join([it.kind] + sorted(it.mentions))).encode()).hexdigest()[:16]
    res = Resolution(persons, of, review, [], {})
    return res


def _apply(res: Resolution, ms: list[Mention], decisions: list[dict]) -> Resolution:
    """Replay reviewer decisions in order. Mentions, not person ids, name the
    targets, so a decision keeps its meaning when matching is re-run."""
    ids = {m.id for m in ms}
    done: set[str] = set()
    distinct: list[tuple[str, str]] = []

    def move(mids, target):
        for i in mids:
            old = res.of[i]
            if old == target:
                continue
            p = res.persons[old]
            p.mentions.remove(i)
            if not p.mentions:
                del res.persons[old]
            res.of[i] = target
            res.persons[target].mentions.append(i)

    for d in decisions:
        mids = [i for i in d.get("mentions", []) if i in ids]
        if d.get("item"):
            done.add(d["item"])
        if not mids:
            continue
        act = d["action"]
        if act == "same":
            t = d.get("target")
            if t not in ids:
                continue
            tgt = res.of[t]
            whole = d.get("whole_person")
            if whole:
                mids = sorted({x for i in mids for x in res.persons[res.of[i]].mentions})
            move(mids, tgt)
            res.persons[tgt].status = REVIEWED
        elif act in ("different", "unknown"):
            groups = [[i] for i in mids] if d.get("each") else [mids]
            for g in groups:
                src = res.of[g[0]]
                if act == "different" and d.get("item") and set(res.persons[src].mentions) == set(g) or len(res.persons[src].mentions) == len(g):
                    res.persons[src].status = REVIEWED
                    continue
                new = "d" + g[0][1:]
                res.persons[new] = Person(new, [], REVIEWED, ["reviewer"])
                move(g, new)
    res.review = [it for it in res.review if it.id not in done and _still_open(it, res)]
    _relations(res, ms)
    return res


def _still_open(it: ReviewItem, res: Resolution) -> bool:
    it.candidates = sorted({c for c in it.candidates if c in res.persons})
    if it.kind == "same_person":
        return len({res.of[i] for i in it.mentions if i in res.of}) > 1
    return any(res.persons[res.of[i]].status == UNRESOLVED for i in it.mentions if i in res.of)


def _relations(res: Resolution, ms: list[Mention]) -> None:
    recs: dict[str, list[Mention]] = {}
    for m in ms:
        recs.setdefault(m.record, []).append(m)
    edges: dict[tuple, dict] = {}
    parent: dict[str, str] = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            x = parent[x]
        return x
    hh: dict[str, str] = {}
    for rec, g in recs.items():
        for h in {v for m in g for v in m.evidence.get("household", [])}:
            for m in g:
                p = res.of[m.id]
                parent[find(p)] = find(hh.setdefault(h, p))
        for a in g:
            for b in g:
                pa, pb = res.of[a.id], res.of[b.id]
                if pa == pb:
                    continue
                kind = ("parent_or_guardian" if a.role in _ADULT and b.role in _CHILD else
                        "spouse" if a.role in _SPOUSE and b.role in _SELF - _CHILD else "")
                if kind:
                    edges.setdefault((pa, kind, pb), {"from": pa, "kind": kind, "to": pb, "evidence": "column titles"})
                    parent[find(pa)] = find(pb)
    # Children of one parent are siblings.
    kids: dict[str, set[str]] = {}
    for (pa, k, pb) in list(edges):
        if k == "parent_or_guardian":
            kids.setdefault(pa, set()).add(pb)
    for pa, ks in kids.items():
        ks = sorted(ks)
        for i, a in enumerate(ks[:20]):
            for b in ks[i + 1:20]:
                edges.setdefault((a, "sibling", b), {"from": a, "kind": "sibling", "to": b, "evidence": "same parent"})
    res.edges = list(edges.values())
    groups: dict[str, list[str]] = {}
    for x in parent:
        groups.setdefault(find(x), []).append(x)
    res.households = {k: sorted(v) for k, v in groups.items() if len(v) > 1}


def dump(ms: list[Mention]) -> list[dict]:
    return [asdict(m) for m in ms]


def load(rows: list[dict]) -> list[Mention]:
    return [Mention(**r) for r in rows]
