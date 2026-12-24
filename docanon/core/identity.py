"""Who is who.

A name is not an identity. Each mention of a person carries the evidence found
beside it (an issued ID, birth date, email, phone, address, household, named
relatives). Mentions are joined only when that evidence says so:

  same issued ID (same issuer)                     -> same person
  two or more independent kinds of evidence agree  -> same person
  different IDs, birth dates or name suffixes      -> never the same person
  one kind agrees                                  -> separate, and ask
  a name alone, one candidate in the same document -> that person (listed)
  a name alone on several rows of a table          -> separate, and ask
  "John Smith" and "John Smith Jr."                -> separate, and ask
  a name alone, several candidates, or a first
  name on its own                                  -> unresolved, and ask

A shared address, phone or email alone never joins two people: that is what a
family looks like. Reviewer decisions are a replayable list, so every one can
be undone, and automatic matching never overrides them.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from typing import Iterable, Optional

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
    split: bool = False                                 # its paragraph holds two people of this name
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
            in_table.update(b.loc for b in cells.values())
            if v.form:
                continue
            fs = [(c, f) for c, b in sorted(cells.items()) for f in by_loc.get(b.loc, [])]
            rec = f"{doc_id}|{v.section.id}|{v.table}|{r}"
            out += _record(doc_id, rec, fs, v.columns, v.titles)
        cards: dict[int, list] = {}
        for (r, c), (tag, role, title, card) in v.form.items():
            cards.setdefault(card, []).append(((r, c), tag, role, title))
        for card, cs in cards.items():
            out += _record(doc_id, f"{doc_id}|{v.section.id}|{v.table}|f{card}",
                           [(at, f) for at, *_ in cs for f in by_loc.get(v.rows[at[0]][at[1]].loc, [])],
                           {at: (tag, role) for at, tag, role, _ in cs}, {at: title for at, _, _, title in cs})
        if v.form:
            for r, cells in v.rows.items():
                loose = [(-1, f) for c, b in sorted(cells.items()) if (r, c) not in v.form for f in by_loc.get(b.loc, [])]
                out += _record(doc_id, f"{doc_id}|{v.section.id}|{v.table}|x{r}", loose, {}, {})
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
    if not columns and len(ms) > 1 and solo:
        _nearest(ms, fs)
        fs = [(c, f) for c, f in fs if f.type not in ("SID", "ID", "DOB")] if any(m.split for m in ms) else fs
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


def _nearest(ms: list[Mention], fs) -> None:
    """One paragraph, one name, two ID numbers: two people. Each number goes
    to the mention before it, and no mention is assumed to be either."""
    vals: dict[str, set[str]] = {}
    for _, f in fs:
        if f.type in ("SID", "ID", "DOB"):
            vals.setdefault(f.type, set()).add(f.norm)
    if not any(len(v) > 1 for v in vals.values()):
        return
    n = -1
    for _, f in fs:
        if f.type == "PERSON":
            n += 1
        elif f.type in vals:
            m = ms[max(0, n)]
            if f.type == "DOB":
                m.dob = m.dob or f.norm
            else:
                m.ids.setdefault(f.type.lower(), f.norm)
    for m in ms:
        m.split = True


def _middles_clash(a: str, b: str) -> bool:
    """"Juan Carlos Lopez Garcia" and "Juan Pablo Ruiz Garcia". A middle name
    that is missing or shortened is no contradiction."""
    x, y = sorted((a.split()[1:-1], b.split()[1:-1]), key=len)
    it = iter(y)
    return not all(any(p.startswith(q) or q.startswith(p) for q in it) for p in x)


def conflict(a: Mention, b: Mention) -> str:
    for iss, v in a.ids.items():
        if iss in b.ids and b.ids[iss] != v:
            return "different ID numbers"
    if a.dob and b.dob and a.dob != b.dob:
        return "different birth dates"
    sa, sb = nz.suffix(a.text), nz.suffix(b.text)
    if sa and sb and sa != sb:
        return "different name suffixes"
    if _middles_clash(a.name, b.name):
        return "different middle names"
    if a.record == b.record and a.role != b.role and a.role and b.role:
        return "listed in different roles on one row"
    return ""


def _has_evidence(m: Mention) -> bool:
    return bool(m.ids or m.dob or any(m.evidence.values()))


class _Clusters:
    def __init__(self, ms: list[Mention], apart: Iterable[list[list[str]]] = ()):
        self.root = {m.id: m.id for m in ms}
        self.mem = {m.id: [m] for m in ms}
        self.why: dict[str, set[str]] = {m.id: set() for m in ms}
        # What a clash can depend on, once per distinct value: a donor with
        # 5,000 gifts is compared once, not 5,000 times.
        self.sig = {m.id: {(tuple(sorted(m.ids.items())), m.dob, nz.suffix(m.text), m.name): m} for m in ms}
        self.roles = {m.id: {m.record: {m.role}} for m in ms}
        self.sides: dict[str, set[tuple[int, int]]] = {m.id: set() for m in ms}
        for n, groups in enumerate(apart):               # a reviewer said: different people
            for g, mids in enumerate(groups):
                for i in mids:
                    if i in self.sides:
                        self.sides[i].add((n, g))

    def find(self, i: str) -> str:
        while self.root[i] != i:
            i = self.root[i]
        return i

    def clash(self, a: str, b: str) -> str:
        side = dict(self.sides[a])
        if any(side.get(n, g) != g for n, g in self.sides[b]):
            return "a reviewer said these are different people"
        for x in self.sig[a].values():
            for y in self.sig[b].values():
                c = conflict(x, y)
                if c:
                    return c
        ra, rb = self.roles[a], self.roles[b]
        for rec in (ra if len(ra) < len(rb) else rb):
            if rec in ra and rec in rb and any(p and q and p != q for p in ra[rec] for q in rb[rec]):
                return "listed in different roles on one row"
        return ""

    def doubt(self, a: str, b: str) -> bool:
        """"John Smith" and "John Smith Jr.": father and son as likely as one man."""
        sa, sb = ({k[2] for k in self.sig[x]} for x in (a, b))
        return ("" in sa) != ("" in sb) and bool((sa | sb) - {""}) and not (sa & sb)

    def join(self, a: str, b: str, why: str, sure: bool = False) -> bool:
        a, b = self.find(a), self.find(b)
        if a == b:
            return True
        if self.clash(a, b) or not sure and self.doubt(a, b):
            return False
        if b < a:
            a, b = b, a
        self.root[b] = a
        self.mem[a] += self.mem.pop(b)
        self.why[a] |= self.why.pop(b) | {why}
        self.sig[a].update(self.sig.pop(b))
        self.sides[a] |= self.sides.pop(b)
        for rec, r in self.roles.pop(b).items():
            self.roles[a].setdefault(rec, set()).update(r)
        return True

    def join_any(self, seen: dict, key, m: Mention, why: str, sure: bool = False) -> None:
        """Join `m` to the first cluster under `key` it does not clash with."""
        roots = seen.setdefault(key, [])
        for i, r in enumerate(roots):
            roots[i] = self.find(r)
            if self.join(roots[i], m.id, why, sure):
                roots[i] = self.find(m.id)
                return
        if len(roots) < 40:
            roots.append(self.find(m.id))


def _in_table(m: Mention) -> bool:
    return not m.record.rsplit("|", 1)[-1].startswith("p")


def _pool(ms: list[Mention]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for m in ms:
        for k, v in m.evidence.items():
            if v:
                out.setdefault(k, set()).update(v)
    return out


def _ask_same(cl: _Clusters, roots: list[str], review: list[ReviewItem], why) -> None:
    """Questions for clusters that share a name. A few: pair by pair. Many:
    one question per set in which everyone could be the same person, then one
    for each two sets that could still touch."""
    item = lambda rs, w: review.append(ReviewItem("", "same_person", [cl.mem[r][0].id for r in rs], list(rs), w))
    maybe = lambda a, b: "" if cl.clash(a, b) else why(a, b)
    if len(roots) <= 4:
        pairs = [(a, b, w) for i, a in enumerate(roots) for b in roots[i + 1:] if (w := maybe(a, b))]
        if len(roots) > 2 and len(pairs) == len(roots) * (len(roots) - 1) // 2:
            item(roots, pairs[0][2])
        else:
            for a, b, w in pairs:
                item((a, b), w)
        return
    sets: list[tuple[list[str], str]] = []
    for r in roots:
        for n, (s, w) in enumerate(sets):
            ws = [maybe(x, r) for x in (s if len(s) <= 40 else s[:20] + s[-20:])]
            if all(ws):
                s.append(r)
                sets[n] = (s, w or ws[0])
                break
        else:
            sets.append(([r], ""))
    for s, w in sets:
        if len(s) > 1:
            item(s, w)
    for i, (s, _) in enumerate(sets):
        for t, _ in sets[i + 1:]:
            hit = next(((a, b, w) for a in s[:10] for b in t[:10] if (w := maybe(a, b))), None)
            if hit:
                item(hit[:2], hit[2])


def resolve(ms: list[Mention], decisions: Optional[list[dict]] = None) -> Resolution:
    by_id = {m.id: m for m in ms}
    cl = _Clusters(ms, [d["apart"] for d in decisions or [] if d.get("apart")])
    status: dict[str, str] = {}
    review: list[ReviewItem] = []
    groups: dict[str, list[Mention]] = {}
    for m in ms:
        if not m.partial:
            groups.setdefault(m.key, []).append(m)

    # 1. One name repeated in one record is one person (unless roles differ).
    for g in groups.values():
        seen: dict = {}
        for m in g:
            if not m.split:
                cl.join_any(seen, m.record, m, "same row or paragraph")
    # 2. Same issued ID; 3. two independent kinds of evidence. Indexed, so a
    #    20,000-row sheet does not compare every pair.
    for g in groups.values():
        seen = {}
        for m in g:
            for iss, v in m.ids.items():
                cl.join_any(seen, ("id", iss, v), m, "same ID number", True)
        for m in g:
            ev = [(k, v) for k, vs in sorted(m.evidence.items()) for v in vs[:6]] + ([("birth date", m.dob)] if m.dob else [])
            for i, x in enumerate(ev):
                for y in ev[i + 1:]:
                    if x[0] != y[0]:
                        cl.join_any(seen, (x, y), m, f"matching {x[0]} and {y[0]}")

    # 4. What is left with the same name.
    for g in groups.values():
        rich, bare = {}, {}
        for m in g:
            r = cl.find(m.id)
            (rich if any(_has_evidence(x) for x in cl.mem[r]) else bare)[r] = m
        docs = {m.doc for m in g}
        if not rich and bare:
            # A name alone, everywhere. Mentions in the text of one document:
            # one token. Two rows of a table, or two documents: ask.
            rows = {r for r in bare if any(_in_table(x) for x in cl.mem[r])}
            per: dict[str, list[str]] = {}
            for r in sorted(bare, key=lambda r: (r not in rows, r)):
                d = per.setdefault(by_id[r].doc, [])
                if r in rows or len(d) != 1 or any(x.split for x in cl.mem[r]) or not cl.join(d[0], r, "same name in the same document"):
                    # Only one plain-text mention stays open; the others join it.
                    text = next((x for x in d if cl.find(x) not in rows), None) if r not in rows else None
                    if text is None or any(x.split for x in cl.mem[cl.find(r)]) or not cl.join(text, r, "same name in the same document"):
                        d.append(r)
            left = sorted({cl.find(x) for x in bare})
            for r in left:
                status[r] = ASSUMED if len(cl.mem[r]) > 1 else AUTO
            _ask_same(cl, left, review, lambda a, b: "the same name is in several files with nothing else to compare" if len(docs) > 1
                      else "the same name is there more than once, with nothing else to compare")
            continue
        roots = sorted({cl.find(r) for r in rich})
        for r in sorted(bare):
            m = by_id[r]
            here = [x for x in roots if any(y.doc == m.doc for y in cl.mem.get(cl.find(x), []))]
            if len(roots) == 1 and here and not m.split and not any(map(_in_table, cl.mem[cl.find(r)])) and cl.join(roots[0], r, "the only person with this name in the document"):
                status.setdefault(cl.find(roots[0]), ASSUMED)
                roots = [cl.find(roots[0])]
            else:
                status[r] = UNRESOLVED
                review.append(ReviewItem("", "which_person", [x.id for x in cl.mem[cl.find(r)]], roots,
                                         "several people have this name" if len(roots) > 1
                                         else "the name matches someone in another file" if not here else "it may be someone else with this name"))
        roots = sorted({cl.find(r) for r in roots})

        def why(a, b):
            va, vb = _pool(cl.mem[a]), _pool(cl.mem[b])
            k = sorted(x for x in va if va[x] & vb.get(x, set()))
            disagree = [x for x in va if x in vb and x not in k]
            if k:
                return f"same name and same {', '.join(k)}, nothing else to confirm it"
            return "same name, not enough to tell them apart" if len(disagree) < 2 else ""
        _ask_same(cl, roots, review, why)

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
        if d.get("apart"):
            for i in (g[0] for g in d["apart"] if g and g[0] in ids):
                res.persons[res.of[i]].status = REVIEWED
            continue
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
