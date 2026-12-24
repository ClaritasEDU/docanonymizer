"""The case engine: one workflow for every deployment mode.

    create_case -> add_document -> process -> review / decide / dispose
                -> build (verify) -> approve -> artifact -> restore -> delete

Everything it needs is passed in. It opens no connection, reads no
environment variable, and writes only through the injected store.
"""

from __future__ import annotations

import base64
import datetime as dt
import logging
import re
import secrets
import tempfile
import threading
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import identity as idn
from . import normalize as nz
from ..security.redact import safe_traceback
from .access import LOCAL, Actor, require
from .detect import _COMMON, Finding, Model, NameModel, detect
from .errors import Cancelled, Conflict, DocAnonError, ModelError, NotAuthorized, NotFound, ReleaseBlocked
from .ir import NEEDS_DECISION, Document, edited
from .policy import KEEP, PROFILES, REMOVE, YEAR, Policy, coarsen_year
from .release import SCHEMA, Signer, digest, iso, now, parse, verify_release
from .restore import Report, restore_document, restore_text
from .tokens import TYPES, make, new_hex
from .verify import READY, issue, state_of, verify

log = logging.getLogger("docanon.engine")          # opaque ids, counts and codes only

RECORDS = ("ir", "found", "lineage", "artifact", "draft")
REASONS = {"public_information": "Already public", "not_personal": "Not personal information",
           "needed_for_analysis": "Needed for the analysis and approved", "checked_against_source": "Checked against the source"}


def _new(prefix: str) -> str:
    return prefix + secrets.token_hex(16)


class Engine:
    def __init__(self, store, *, model: Optional[Model] = None, ner: Optional[NameModel] = None,
                 reader: Optional[Callable] = None, limits=None, require_model: bool = True,
                 profiles: Optional[dict[str, Policy]] = None, ocr_lang: str = "eng", release_days: int = 7,
                 evidence: Optional[Callable[[list[dict]], dict[str, str]]] = None):
        from ..formats.limits import Limits
        self.store, self.model, self.ner = store, model, ner
        self.limits = limits or Limits()
        self.require_model = require_model
        self.profiles = {**PROFILES, **(profiles or {})}
        self.ocr_lang, self.release_days = ocr_lang, release_days
        self._reader = reader or self._read_here
        self._evidence = evidence                            # optional directory lookup; adds evidence, never decides alone
        self._locks: dict[str, threading.RLock] = {}
        self._guard = threading.Lock()
        self._cancel: set[tuple[str, str]] = set()

    # ------------------------------------------------------------------ helpers

    def _read_here(self, path: Path, name: str, progress=None) -> Document:
        from ..formats.read import read
        return read(path, name=name, limits=self.limits, ocr_lang=self.ocr_lang, progress=progress)

    def _lock(self, cid: str) -> threading.RLock:
        with self._guard:
            return self._locks.setdefault(cid, threading.RLock())

    def _case(self, cid: str, actor: Actor, action: str) -> dict:
        case = self.store.get("case", cid) if isinstance(cid, str) and cid.startswith("c") and cid[1:].isalnum() else None
        if case is None:
            raise NotFound()
        require(actor, action, case)
        if parse(case["expires_at"]) <= now():
            self._purge(case)
            raise NotFound("this case has expired and was deleted", code="expired")
        return case

    def _save(self, case: dict, actor: Actor, event: str = "", **info) -> None:
        if event:
            case["audit"].append({"at": iso(now()), "by": actor.id, "event": event, **info})
            log.info("case=%s %s%s", case["id"][:9], event, "".join(f" {k}={v}" for k, v in info.items() if k != "previous"))
        self.store.put("case", case["id"], case, case["owner"])

    def _put(self, kind: str, case: dict, rid: str, payload) -> None:
        self.store.put(kind, rid, payload, case["owner"])

    def _signer(self) -> Signer:
        with self._guard:
            k = self.store.get("system", "signing")
            if k is None:
                s = Signer()
                self.store.put("system", "signing", {"private": s.private_b64()})
                return s
        return Signer(k["private"])

    def public_key(self) -> str:
        return self._signer().public_b64()

    @staticmethod
    def _doc(case: dict, did: str) -> dict:
        d = case["docs"].get(did)
        if d is None:
            raise NotFound()
        return d

    # ------------------------------------------------------------------ cases

    def create_case(self, profile: str = "general", *, actor: Actor = LOCAL, label: str = "",
                    retention_days: Optional[int] = None) -> str:
        require(actor, "create")
        if profile not in self.profiles:
            raise DocAnonError("unknown profile", code="invalid_request")
        pol = self.profiles[profile]
        days = min(retention_days or pol.retention_days, 365)
        cid = _new("c")
        case = {"id": cid, "owner": actor.id, "profile": profile, "label": label[:80], "created_at": iso(now()),
                "expires_at": iso(now() + dt.timedelta(days=max(1, days))), "grants": {}, "docs": {}, "values": {},
                "people": {}, "tokens": {}, "terms": [], "dispositions": [], "decisions": [], "audit": [], "rev": 0}
        self._save(case, actor, "case_created")
        return cid

    def list_cases(self, *, actor: Actor = LOCAL) -> list[dict]:
        out = []
        for cid in self.store.ids("case"):
            try:
                c = self.store.get("case", cid)
                require(actor, "read", c)
            except DocAnonError:
                continue
            out.append(self._summary(c))
        return sorted(out, key=lambda c: c["created_at"], reverse=True)

    def _summary(self, c: dict) -> dict:
        return {"id": c["id"], "label": c["label"], "profile": c["profile"], "created_at": c["created_at"],
                "expires_at": c["expires_at"], "local_only": self.profiles[c["profile"]].local_only,
                "documents": [{"id": k, **{x: d.get(x) for x in ("label", "status", "error", "state", "progress", "release", "target", "targets",
                                                                 "source_type")}} for k, d in c["docs"].items()]}

    def case(self, cid: str, *, actor: Actor = LOCAL) -> dict:
        return self._summary(self._case(cid, actor, "read"))

    def grant(self, cid: str, user: str, actions: Iterable[str], *, actor: Actor = LOCAL) -> None:
        with self._lock(cid):
            c = self._case(cid, actor, "delete")
            if c["owner"] != actor.id:
                raise NotAuthorized()
            acts = sorted(set(actions))
            if not set(acts) <= {"read", "review", "approve", "release", "restore"}:
                raise DocAnonError("unknown permission", code="invalid_request")
            if acts:
                c["grants"][user] = acts
            else:
                c["grants"].pop(user, None)
            self._save(c, actor, "grant_changed", actions=acts)

    def delete_case(self, cid: str, *, actor: Actor = LOCAL) -> None:
        with self._lock(cid):
            c = self.store.get("case", cid) if cid.startswith("c") else None
            if c is None:
                raise NotFound()
            if not (actor.may("purge") and "administrator" in actor.roles):
                require(actor, "delete", c)
            for did in c["docs"]:
                self._cancel.add((cid, did))
            self._purge(c)

    def _purge(self, c: dict) -> None:
        for did, d in c["docs"].items():
            for k in RECORDS:
                self.store.delete(k, did)
        self.store.delete("case", c["id"])

    def expire(self) -> int:
        """Delete every case past its date. Run at start and on a timer."""
        n = 0
        for cid, c in self._all_cases():
            try:
                if parse(c["expires_at"]) <= now():
                    with self._lock(cid):
                        self._purge(c)
                    n += 1
            except Exception as exc:
                log.error("case=%s could not be expired: %s", cid[:9], type(exc).__name__)
        return n

    def _all_cases(self):
        """Every readable case. One damaged record never stops the others."""
        for cid in self.store.ids("case"):
            try:
                c = self.store.get("case", cid)
                if c and isinstance(c["docs"], dict) and all(isinstance(d, dict) for d in c["docs"].values()):
                    yield cid, c
                elif c:
                    log.error("case=%s is damaged and was skipped", cid[:9])
            except (DocAnonError, KeyError, TypeError, AttributeError) as exc:
                log.error("case=%s cannot be opened and was skipped: %s", cid[:9], type(exc).__name__)

    def recover(self) -> int:
        """At start: a job that was running when the process died is failed, not
        left half-done. The upload is gone, so the file has to be added again."""
        n = 0
        for cid, _ in self._all_cases():
            with self._lock(cid):
                c = self.store.get("case", cid)
                stuck = [d for d in c["docs"].values() if d["status"] in ("queued", "processing")]
                for d in stuck:
                    d.update(status="error", error="interrupted", state=None, progress=None)
                if stuck:
                    self._save(c, Actor("system"), "recovered", count=len(stuck))
                    n += len(stuck)
        return n

    # ------------------------------------------------------------------ documents

    def add_document(self, cid: str, data: bytes, name: str, *, actor: Actor = LOCAL, terms: Iterable[tuple[str, str]] = ()) -> str:
        """Register a file. `process` must follow; the bytes are not kept."""
        from ..formats.limits import kind_of
        kind = kind_of(name)
        if len(data) > self.limits.max_bytes:
            from .errors import LimitExceeded
            raise LimitExceeded("the file is over the size limit")
        with self._lock(cid):
            c = self._case(cid, actor, "review")
            did = _new("d")
            c["docs"][did] = {"label": f"Document {len(c['docs']) + 1}", "original_name": name[:200], "source_type": kind,
                              "source_digest": digest(data), "status": "queued", "state": None, "error": None, "progress": None}
            for tag, t in terms:
                if tag in TYPES and t.strip():
                    c["terms"].append([tag, t.strip()])
            self._save(c, actor, "document_added", document=did)
        return did

    def cancel(self, cid: str, did: str, *, actor: Actor = LOCAL) -> None:
        with self._lock(cid):
            c = self._case(cid, actor, "review")
            self._doc(c, did)
            self._cancel.add((cid, did))
            self._drop_doc(c, did, actor)

    def _drop_doc(self, c, did, actor) -> None:
        for k in RECORDS:
            self.store.delete(k, did)
        c["docs"].pop(did, None)
        c["rev"] += 1
        self._save(c, actor, "document_removed", document=did)

    def process(self, cid: str, did: str, data: bytes, *, actor: Actor = LOCAL,
                progress: Optional[Callable[[str, int, int], None]] = None) -> str:
        """Read and detect. Slow; run it on a worker thread. Returns the status."""
        with self._lock(cid):
            c = self._case(cid, actor, "review")
            d = self._doc(c, did)
            if d["status"] != "queued":
                raise Conflict("this document was already processed")
            if d["source_digest"] != digest(data):
                raise Conflict("these are not the bytes that were added")
            d["status"] = "processing"
            self._save(c, actor)
            name, terms = f"x.{d['source_type']}", [tuple(t) for t in c["terms"]]

        def tick(what: str, i: int, n: int) -> None:
            if (cid, did) in self._cancel:
                raise Cancelled()
            if progress:
                progress(what, i, n)

        try:
            with tempfile.TemporaryDirectory(prefix="docanon-job-") as td:
                p = Path(td) / name
                p.write_bytes(data)
                ir = self._reader(p, name, tick)
            tick("detecting", 0, 1)
            if self.model is None and self.require_model:
                raise ModelError("no local model is configured", code="model_required")
            found = detect(ir, model=self.model, terms=terms, ner=self.ner, progress=lambda i, n: tick("model", i, n))
            if self.model is None:
                from .ir import LOW_CONFIDENCE
                ir.note("local model", LOW_CONFIDENCE, detail="not used - names written unusually may have been missed")
            known = self._look_up(cid, did, ir, found) if self._evidence else {}
            tick("saving", 1, 1)
        except BaseException as exc:
            with self._lock(cid):
                self._cancel.discard((cid, did))
                if not isinstance(exc, Cancelled):
                    log.warning("case=%s document=%s failed: %s", cid[:9], did[:9],
                                exc.code if isinstance(exc, DocAnonError) else safe_traceback(exc))
                c = self.store.get("case", cid)
                if c and did in c["docs"]:
                    if isinstance(exc, Cancelled):
                        self._drop_doc(c, did, actor)
                    else:
                        c["docs"][did].update(status="error", error=exc.code if isinstance(exc, DocAnonError) else "internal_error")
                        self._save(c, actor, "document_failed", document=did)
            raise
        with self._lock(cid):
            c = self.store.get("case", cid)
            if c is None or did not in c["docs"] or (cid, did) in self._cancel:
                self._cancel.discard((cid, did))
                raise Cancelled()
            from ..formats.write import TARGETS, default_target
            late = [tuple(t) for t in c["terms"] if tuple(t) not in terms]       # masked while this file was being read
            if late:
                from .detect import merge, term_findings
                found = merge(ir, found + term_findings(ir, late))
            self._put("ir", c, did, ir.to_dict())
            self._put("found", c, did, [f.__dict__ for f in found])
            tg = default_target(ir)
            opts = [t for t in TARGETS[ir.family] if not (t == "csv" and len(ir.sections) > 1)]
            c["docs"][did].update(status="review", state=None, target=tg, targets=opts, progress=None)
            c.setdefault("registry", {}).update(known)
            c["rev"] += 1
            self._save(c, actor, "document_processed", document=did, findings=len(found))
        return "review"

    def _look_up(self, cid: str, did: str, ir: Document, found: list[Finding]) -> dict[str, str]:
        """Ask the optional directory. Any failure means "nothing known"."""
        ms = idn.mentions_of(did, ir, found)
        try:
            got = self._evidence([{"id": m.id, "record": m.record, "name": m.full or m.text, "role": m.role, "birth_date": m.dob,
                                   "email": m.evidence.get("email", []), "phone": m.evidence.get("phone", [])} for m in ms if not m.partial])
            ids = {m.id for m in ms}
            return {k: str(v)[:64] for k, v in got.items() if k in ids and v}
        except Exception as exc:
            log.warning("case=%s directory lookup failed, matching without it: %s", cid[:9], type(exc).__name__)
            return {}

    def run(self, cid: str, data: bytes, name: str, *, actor: Actor = LOCAL, terms=()) -> str:
        """add_document + process, for callers that can wait."""
        did = self.add_document(cid, data, name, actor=actor, terms=terms)
        self.process(cid, did, data, actor=actor)
        return did

    def _ir(self, did: str) -> Document:
        d = self.store.get("ir", did)
        if d is None:
            raise Conflict("this document has not been processed", code="not_processed")
        return Document.from_dict(d)

    def _found(self, did: str) -> list[Finding]:
        return [Finding(**f) for f in self.store.get("found", did) or []]

    def _ready_docs(self, c: dict) -> list[str]:
        return [k for k, d in c["docs"].items() if d["status"] in ("review", "approved")]

    # ------------------------------------------------------------------ identity

    def _resolve(self, c: dict) -> tuple[list[idn.Mention], idn.Resolution]:
        ms: list[idn.Mention] = []
        for did in self._ready_docs(c):
            ms += idn.mentions_of(did, self._ir(did), self._found(did))
        for m in ms:
            if m.id in c.get("registry", {}):
                m.ids["directory"] = c["registry"][m.id]
        return ms, idn.resolve(ms, c["decisions"])

    def _assign(self, c: dict, ms: list[idn.Mention], res: idn.Resolution) -> dict[str, str]:
        """mention id -> token hex. A person keeps the token already given to
        most of their mentions, so released files stay joined to new ones."""
        by = {m.id: m for m in ms}
        votes = []
        for pid, p in res.persons.items():
            n: dict[str, int] = {}
            for i in p.mentions:
                h = c["people"].get(i)
                if h:
                    n[h] = n.get(h, 0) + 1
            votes += [(-k, h, pid) for h, k in n.items()]
        got: dict[str, str] = {}
        used: set[str] = set()
        for _, h, pid in sorted(votes):
            if pid not in got and h not in used:
                got[pid] = h
                used.add(h)
        out = {}
        for pid, p in res.persons.items():
            h = got.get(pid) or new_hex(c["tokens"])
            c["tokens"][h] = {"type": "PERSON", "display": _display([by[i].text for i in p.mentions])}
            for i in p.mentions:
                out[i] = c["people"][i] = h
        return out

    def _value_token(self, c: dict, tag: str, text: str) -> str:
        k = f"{tag}|{nz.normalize(tag, text)}"
        if tag == "PHONE":                             # "555-0101 (Mia)" and "555-0101 (work)" restore differently
            k += "|" + " ".join(w for w in re.findall(r"[^\W\d_]{2,}", nz.squash(text)) if w not in ("ext", "extension"))
        v = c["values"].get(k)
        if v is None:
            h = new_hex(c["tokens"])
            v = c["values"][k] = {"hex": h, "variants": {}}
        v["variants"][text] = v["variants"].get(text, 0) + 1
        c["tokens"][v["hex"]] = {"type": tag, "display": max(v["variants"], key=lambda t: (v["variants"][t], -len(t), t))}
        return v["hex"]

    # ------------------------------------------------------------------ review

    def _accepted(self, c: dict, did: str = "") -> set[tuple[str, str]]:
        return {(x["type"], x["norm"]) for x in c["dispositions"] if x["type"] and x.get("doc") in (None, did)}

    def review(self, cid: str, *, actor: Actor = LOCAL) -> dict:
        """Everything a reviewer needs, for all documents of the case."""
        with self._lock(cid):
            c = self._case(cid, actor, "review")
            ms, res = self._resolve(c)
            by = {m.id: m for m in ms}

            def men(i):
                m = by[i]
                ev = {k: v for k, v in m.evidence.items()}
                return {"id": i, "document": m.doc, "loc": m.loc, "start": m.start, "end": m.end, "text": m.text, "role": m.role,
                        "evidence": {**ev, **({"id_number": list(m.ids.values())} if m.ids else {}), **({"birth_date": [m.dob]} if m.dob else {})}}
            docs = {}
            for did in self._ready_docs(c):
                ir = self._ir(did)
                acc = self._accepted(c, did)
                docs[did] = {
                    "label": c["docs"][did]["label"], "name": c["docs"][did]["original_name"],
                    "coverage": [x.__dict__ for x in ir.coverage],
                    "sections": [{"id": s.id, "kind": s.kind, "title": s.title, "blocks": [
                        {"loc": b.loc, "text": b.text, "kind": b.kind, "row": b.row, "col": b.col, "table": b.table} for b in s.blocks]}
                        for s in ir.sections],
                    "findings": [{"loc": f.loc, "start": f.start, "end": f.end, "text": f.text, "type": f.type, "source": f.source,
                                  "accepted": (f.type, f.norm) in acc} for f in self._found(did)]}
            return {"documents": docs,
                    "people": [{"id": p.id, "status": p.status, "reasons": p.reasons, "display": _display([by[i].text for i in p.mentions]),
                                "mentions": [men(i) for i in p.mentions]} for p in res.persons.values()],
                    "questions": [{**q.__dict__, "mentions": [men(i) for i in q.mentions]} for q in res.review],
                    "relationships": res.edges, "households": list(res.households.values()),
                    "decisions": len(c["decisions"]), "reasons": REASONS}

    def decide(self, cid: str, action: str, *, mentions: Iterable[str] = (), target: Optional[str] = None,
               item: Optional[str] = None, whole_person: bool = False, each: bool = False, actor: Actor = LOCAL) -> int:
        """same (as `target`, a mention id) | different | unknown | undo.
        Returns how many identity questions are still open."""
        with self._lock(cid):
            c = self._case(cid, actor, "review")
            if action == "undo":
                if not c["decisions"]:
                    raise Conflict("there is nothing to undo")
                c["decisions"].pop()
            elif action in ("same", "different", "unknown"):
                ms, res = self._resolve(c)
                ids = {m.id for m in ms}
                mids = sorted(set(mentions))
                if not mids or not set(mids) <= ids or (action == "same" and target not in ids) \
                        or (item is not None and item not in {q.id for q in res.review}):
                    raise DocAnonError("unknown mention or question", code="invalid_request")
                apart = []
                q = next((q for q in res.review if q.id == item), None)
                if action == "different" and q is not None and q.kind == "same_person":
                    # Nobody moves: these stay the separate people they are,
                    # whatever later files say.
                    apart = [sorted(res.persons[p].mentions) for p in q.candidates]
                c["decisions"].append({"action": action, "mentions": mids, "target": target, "item": item, "apart": apart,
                                       "whole_person": bool(whole_person), "each": bool(each), "by": actor.id, "at": iso(now())})
            else:
                raise DocAnonError("unknown decision", code="invalid_request")
            self._touched(c)
            self._save(c, actor, "identity_" + action)
            return len(self._resolve(c)[1].review)

    def leave_unknown(self, cid: str, *, actor: Actor = LOCAL) -> int:
        """Bulk answer: every open "which person" stays unidentified, with its
        own neutral token; every "same person?" stays two people."""
        with self._lock(cid):
            c = self._case(cid, actor, "review")
            open_items = self._resolve(c)[1].review
            if not open_items:
                return 0                                    # nothing changed: approvals stay valid
            for q in open_items:
                c["decisions"].append({"action": "unknown", "mentions": q.mentions if q.kind == "which_person" else [],
                                       "item": q.id, "target": None, "each": False, "by": actor.id, "at": iso(now())})
            self._touched(c)
            self._save(c, actor, "identity_left_unknown")
            return len(self._resolve(c)[1].review)

    def mask(self, cid: str, text: str, tag: str = "PERSON", *, actor: Actor = LOCAL) -> int:
        """Mask this text everywhere in the case (something was missed)."""
        from .detect import merge, term_findings
        if tag not in TYPES or not text.strip():
            raise DocAnonError("give the text and a valid type", code="invalid_request")
        with self._lock(cid):
            c = self._case(cid, actor, "review")
            c["terms"].append([tag, text.strip()])
            n = nz.normalize(tag, text)
            c["dispositions"] = [x for x in c["dispositions"] if x["norm"] != n]
            hits = 0
            for did in self._ready_docs(c):
                ir = self._ir(did)
                extra = term_findings(ir, [(tag, text)])
                hits += len(extra)
                if extra:
                    self._put("found", c, did, [f.__dict__ for f in merge(ir, self._found(did) + extra)])
            self._touched(c)
            self._save(c, actor, "term_added", type=tag, hits=hits)
            return hits

    def accept(self, cid: str, did: str, tag: str, text: str, reason: str, *, actor: Actor = LOCAL) -> None:
        """A reviewer says this value may stay as it is, in this document."""
        if reason not in REASONS:
            raise DocAnonError("choose one of the listed reasons", code="invalid_request")
        with self._lock(cid):
            c = self._case(cid, actor, "review")
            self._doc(c, did)
            c["dispositions"].append({"type": tag, "norm": nz.normalize(tag, text), "doc": did, "reason": reason,
                                      "by": actor.id, "at": iso(now())})
            self._touched(c)
            self._save(c, actor, "value_accepted", type=tag, reason=reason)

    def accept_coverage(self, cid: str, did: str, *, actor: Actor = LOCAL) -> None:
        """A reviewer has compared the unreadable or doubtful parts with the source."""
        with self._lock(cid):
            c = self._case(cid, actor, "review")
            self._doc(c, did)["coverage_checked"] = True
            self._touched(c)
            self._save(c, actor, "coverage_checked", document=did)

    @staticmethod
    def _touched(c: dict) -> None:
        """Any change after a build makes the build, and an approval, stale."""
        c["rev"] += 1
        for d in c["docs"].values():
            if d["status"] == "approved":
                d["status"] = "review"
            d["state"] = None
            d.pop("release", None)

    # ------------------------------------------------------------------ release

    def _plan(self, c: dict, did: str):
        """Located edits for one document + what the output is allowed to hold."""
        pol = self.profiles[c["profile"]]
        ms, res = self._resolve(c)
        tok = self._assign(c, ms, res)
        ir, found = self._ir(did), self._found(did)
        accepted = self._accepted(c, did)
        edits: dict[str, list] = {}
        originals: dict[str, str] = {}
        allowed: set[str] = set()
        kept = False
        for f in found:
            if (f.type, f.norm) in accepted or pol.action(f.type) == KEEP or (kept and f.source == "wrapped"):
                accepted.add((f.type, f.norm))
                kept = True
                continue
            kept = False
            if f.source == "wrapped":
                edits.setdefault(f.loc, []).append((f.start, f.end, ""))
                continue
            act = pol.action(f.type)
            if f.type == "PERSON":
                rep = make("PERSON", tok[idn._mid(did, f)])
            elif act == REMOVE:
                rep = f"[{f.type} REMOVED]"
                allowed.add(rep)
            elif act == YEAR:
                rep = coarsen_year(f.text)
                allowed.add(rep)
            else:
                rep = make(f.type, self._value_token(c, f.type, f.text))
            edits.setdefault(f.loc, []).append((f.start, f.end, rep))
            originals[f.text] = f.type
        titles = {}
        for i, s in enumerate(ir.sections, 1):
            if s.kind == "sheet":
                w = nz.squash(s.title).split()
                plain = all(x in _COMMON or x.isdigit() or x in ("sheet1", "sheet2", "sheet3", "data", "2025-2026") for x in w)
                titles[s.id] = s.title if plain and w else f"Sheet {i}"
        return ir, edits, titles, originals, allowed, accepted, res

    def build(self, cid: str, did: str, target: Optional[str] = None, *, actor: Actor = LOCAL) -> dict:
        """Write the sanitized file and verify it. Nothing is released yet."""
        from ..formats.write import write
        with self._lock(cid):
            c = self._case(cid, actor, "review")
            d = self._doc(c, did)
            if d["status"] not in ("review", "approved"):
                raise Conflict("this document has not been processed", code="not_processed")
            target = target or d["target"]
            ir, edits, titles, originals, allowed, accepted, res = self._plan(c, did)
            data = write(ir, target, edits, titles)
            names = {f.text for k in self._ready_docs(c) for f in self._found(k) if f.type == "PERSON"} if self.profiles[c["profile"]].action("PERSON") != KEEP else ()
            issues, out = verify(data, target, originals=originals, allowed_values=allowed, accepted=accepted, limits=self.limits, names=names)
            # Placement: where a value was replaced, the output holds the edit.
            for loc, ed in edits.items():
                want = edited(ir.block(loc).text, ed)
                b = out.block(loc)
                if target in ("xlsx", "csv") and (b is None or b.text.lstrip("'") != want.lstrip("'")):
                    issues.append(issue("block", "residue", "", loc, "", "a replacement is not where it should be"))
            here = {idn._mid(did, f) for f in self._found(did) if f.type == "PERSON" and f.source != "wrapped"}
            for q in res.review:
                if here & set(q.mentions):
                    issues.append(issue("review", "identity", "PERSON", q.id, "", q.why))
            if not d.get("coverage_checked"):
                for i, x in enumerate(ir.coverage):
                    if x.status in NEEDS_DECISION:
                        issues.append(issue("review", "coverage", x.what, f"{i}:{x.where}", "", x.detail or "could not be read reliably"))
            state = state_of(issues)
            lineage = {"cells": {}, "titles": {titles[s.id]: s.title for s in ir.sections if s.id in titles and titles[s.id] != s.title}}
            for loc, ed in edits.items():
                b = ir.block(loc)
                lineage["cells"][loc] = [edited(b.text, ed), b.text, b.vtype, b.fmt]
            self._put("lineage", c, did, lineage)
            self._put("draft", c, did, {"data": base64.b64encode(data).decode(), "digest": digest(data), "target": target,
                                        "rev": c["rev"], "issues": [i.as_dict() for i in issues]})
            d.update(state=state, target=target)
            self._save(c, actor, "built", document=did, state=state, issues=len(issues))
            return {"state": state, "digest": digest(data), "target": target, "issues": [i.as_dict() for i in issues],
                    "coverage": [x.__dict__ for x in ir.coverage]}

    def preview(self, cid: str, did: str, *, actor: Actor = LOCAL) -> dict:
        """The output text by location, for the side-by-side view."""
        with self._lock(cid):
            c = self._case(cid, actor, "review")
            self._doc(c, did)
            ir, edits, titles, *_ = self._plan(c, did)
            self._save(c, actor)
            return {"blocks": {loc: edited(ir.block(loc).text, e) for loc, e in edits.items()}, "titles": titles}

    def approve(self, cid: str, did: str, expected_digest: str, *, actor: Actor = LOCAL) -> dict:
        """Approve exactly these verified bytes. The one way to a release."""
        with self._lock(cid):
            c = self._case(cid, actor, "approve")
            d = self._doc(c, did)
            dr = self.store.get("draft", did)
            if dr is None or d["state"] is None or dr["rev"] != c["rev"]:
                raise ReleaseBlocked("something changed since the last check - check the document again", code="stale_build")
            data = base64.b64decode(dr["data"])
            if not (expected_digest == dr["digest"] == digest(data)):
                raise ReleaseBlocked("the file changed since it was reviewed", code="digest_mismatch")
            if d["state"] != READY or dr["issues"]:
                raise ReleaseBlocked()
            pol = self.profiles[c["profile"]]
            ir = self._ir(did)
            rid = _new("r")
            man = self._signer().sign({
                "schema": SCHEMA, "artifact_id": rid, "state": "approved", "digest": dr["digest"], "bytes": len(data),
                "target": dr["target"], "filename": f"sanitized-{rid[1:9]}.{dr['target']}", "mime": _mime(dr["target"]),
                "case_ref": "x" + secrets.token_hex(8), "policy": {"name": pol.name, "version": pol.version, "local_only": pol.local_only},
                "detectors": ["patterns", "columns", "names"] + (["ner"] if self.ner else []) + ([f"model:{self.model.name}"] if self.model else []),
                "counts": _counts(self._found(did)),
                "coverage": [{"what": x.what, "status": x.status, "count": x.count, "where": x.where} for x in ir.coverage],
                "dispositions": len([x for x in c["dispositions"] if x.get("doc") in (None, did)]),
                "reviewed": True, "created_at": iso(now()), "expires_at": iso(now() + dt.timedelta(days=self.release_days)),
                "notice": "Pseudonymized, not anonymous. Remaining facts may still identify people."})
            self._put("artifact", c, did, {"id": rid, "data": dr["data"], "manifest": man})
            self.store.delete("draft", did)
            d.update(status="approved", release=rid)
            self._save(c, actor, "approved", document=did, release=rid, digest=dr["digest"])
            return man

    def artifact(self, cid: str, did: str, *, actor: Actor = LOCAL, leaving: bool = False) -> tuple[bytes, dict]:
        """The approved bytes, re-checked against the approval on every read.
        `leaving`: the caller intends to send them outside the appliance."""
        c = self._case(cid, actor, "release")
        d = self._doc(c, did)
        art = self.store.get("artifact", did)
        if d["status"] != "approved" or art is None or art["id"] != d.get("release"):
            raise ReleaseBlocked("this document has not been approved", code="not_approved")
        data, man = base64.b64decode(art["data"]), art["manifest"]
        if digest(data) != man["digest"]:
            raise ReleaseBlocked("the stored file does not match its approval", code="digest_mismatch")
        if parse(man["expires_at"]) <= now():
            raise ReleaseBlocked("this release has expired - approve it again", code="expired")
        try:
            verify_release(man, data, self.public_key())
        except DocAnonError as exc:
            raise ReleaseBlocked("the approval on this file is not from this installation", code=exc.code) from None
        if leaving and man["policy"]["local_only"]:
            raise ReleaseBlocked("this profile keeps every file on the appliance", code="local_only")
        return data, man

    def revoke(self, cid: str, did: str, *, actor: Actor = LOCAL) -> None:
        with self._lock(cid):
            c = self._case(cid, actor, "approve")
            d = self._doc(c, did)
            self.store.delete("artifact", did)
            if d["status"] == "approved":
                d.update(status="review", state=None)
            d.pop("release", None)
            self._save(c, actor, "revoked", document=did)

    def receipt(self, cid: str, *, actor: Actor = LOCAL) -> dict:
        """What was checked, decided and approved, safe to file or share:
        no names, no values, no file names, no user names, no tokens."""
        c = self._case(cid, actor, "read")
        who: dict[str, str] = {}
        docs = []
        for did, d in c["docs"].items():
            art = self.store.get("artifact", did)
            found = self._found(did)
            ir = self.store.get("ir", did)
            docs.append({"document": d["label"], "source_type": d["source_type"], "source_digest": d["source_digest"],
                         "status": d["status"], "state": d["state"], "error": d["error"], "found_by": _by_source(found),
                         "found": _counts(found), "coverage": [{k: x[k] for k in ("what", "status", "count", "where", "detail")}
                                                               for x in (ir or {}).get("coverage", [])],
                         "release": art["manifest"] if art and d["status"] == "approved" else None})
        return {"schema": "docanon-receipt/1", "created_at": iso(now()), "profile": c["profile"],
                "policy_version": self.profiles[c["profile"]].version, "case_created_at": c["created_at"], "expires_at": c["expires_at"],
                "documents": docs, "kept_values": [{"type": x["type"], "reason": x["reason"], "at": x["at"]} for x in c["dispositions"]],
                "identity_decisions": len(c["decisions"]),
                "events": [{"at": a["at"], "event": a["event"], "by": who.setdefault(a["by"], f"user {len(who) + 1}")} for a in c["audit"]],
                "notice": "Shows what was checked. It is not a statement that the files are anonymous or meet a law."}

    def find_release(self, rid: str, *, actor: Actor = LOCAL) -> tuple[str, str]:
        for cid, c in self._all_cases():
            for did, d in c["docs"].items():
                if d.get("release") == rid:
                    require(actor, "release", c)
                    return cid, did
        raise NotFound()

    def find_document(self, did: str, *, actor: Actor = LOCAL) -> str:
        for cid, c in self._all_cases():
            if did in c["docs"]:
                require(actor, "read", c)
                return cid
        raise NotFound()

    def list_meta(self, *, actor: Actor) -> list[dict]:
        """For an administrator: what exists and when it goes, no content."""
        require(actor, "list_meta")
        cs = [c for _, c in self._all_cases()]
        return [{"id": c["id"], "profile": c["profile"], "documents": len(c["docs"]), "created_at": c["created_at"],
                 "expires_at": c["expires_at"]} for c in cs]

    def check_outgoing(self, cid: str, text: str, *, actor: Actor = LOCAL) -> list[dict]:
        """Text a person typed to go along with an approved file: does it hold
        anything personal? Checked against this case and by pattern."""
        from .ir import Block, Section
        c = self._case(cid, actor, "release")
        known = {(t["type"], t["display"]) for t in c["tokens"].values()}
        known |= {(f.type, f.text) for did in self._ready_docs(c) for f in self._found(did)}
        # One name is enough to point at a person.
        known |= {("PERSON", w) for t, x in list(known) if t == "PERSON" for w in x.split() if len(w) > 2 and nz.squash(w) not in _COMMON}
        doc = Document("txt", "text", [Section("s1", "body", blocks=[Block(f"s1/b{i}", x) for i, x in enumerate(text.splitlines())])])
        return [{"line": int(f.loc[4:]) + 1, "start": f.start, "end": f.end, "type": f.type}
                for f in detect(doc, model=None, terms=[k for k in known if len(k[1].strip()) > 1], ner=self.ner)
                if self.profiles[c["profile"]].action(f.type) != KEEP]

    def sign(self, message: dict) -> dict:
        return self._signer().sign(message)

    # ------------------------------------------------------------------ restore

    def _tokens(self, c: dict) -> dict[str, dict]:
        return c["tokens"]

    def restore_text(self, cid: str, text: str, *, actor: Actor = LOCAL) -> tuple[str, Report]:
        with self._lock(cid):
            c = self._case(cid, actor, "restore")
            out, rep = restore_text(text, self._tokens(c))
            self._save(c, actor, "restored_text", restored=rep.restored, unresolved=len(rep.unresolved))
            return out, rep

    def restore_file(self, cid: str, data: bytes, name: str, *, target: Optional[str] = None,
                     actor: Actor = LOCAL) -> tuple[bytes, str, Report]:
        """Read an AI-returned file as untrusted input, restore, write a new file."""
        from ..formats.write import TARGETS, default_target, write
        c = self._case(cid, actor, "restore")
        with tempfile.TemporaryDirectory(prefix="docanon-job-") as td:
            from ..formats.limits import kind_of
            n = f"x.{kind_of(name)}"
            p = Path(td) / n
            p.write_bytes(data)
            ir = self._reader(p, n, None)
        lin = [x for x in (self.store.get("lineage", did) for did in self._ready_docs(c)) if x]
        edits, titles, rep = restore_document(ir, self._tokens(c), lin)
        tg = target or default_target(ir)
        if tg not in TARGETS[ir.family]:
            raise DocAnonError("that output format is not available for this document", code="invalid_request")
        out = write(ir, tg, edits, titles)
        with self._lock(cid):
            c = self._case(cid, actor, "restore")
            self._save(c, actor, "restored_file", restored=rep.restored, unresolved=len(rep.unresolved))
        return out, tg, rep

    # ------------------------------------------------------------------ analysis on this machine

    def _approved_docs(self, cid: str, actor: Actor, dids: Iterable[str] = ()) -> list[tuple[str, Document]]:
        """The approved files read back: analysis sees what was released, and
        nothing of the original."""
        from .verify import reopen
        c = self._case(cid, actor, "read")
        ids = list(dids) or [k for k, d in c["docs"].items() if d["status"] == "approved"]
        if not ids:
            raise ReleaseBlocked("approve at least one document first", code="not_approved")
        out = []
        for did in ids:
            data, man = self.artifact(cid, did, actor=actor)
            out.append((self._doc(c, did)["label"], reopen(data, man["target"], self.limits)))
        return out

    def ask(self, cid: str, question: str, *, documents: Iterable[str] = (), actor: Actor = LOCAL) -> dict:
        """A question in words, answered by the local model with citations."""
        from ..analysis import ask
        return ask(question, self._approved_docs(cid, actor, documents), self.model)

    def calculate(self, cid: str, op: dict, *, documents: Iterable[str] = (), actor: Actor = LOCAL) -> dict:
        """A typed calculation. No model involved."""
        from ..analysis import calculate, catalog
        return calculate(catalog(self._approved_docs(cid, actor, documents)), op)

    def tables(self, cid: str, *, documents: Iterable[str] = (), actor: Actor = LOCAL) -> list[dict]:
        from ..analysis import catalog
        return [{k: v for k, v in t.items() if not k.startswith("_")} for t in catalog(self._approved_docs(cid, actor, documents))]

    # ------------------------------------------------------------------ portability

    def export_case(self, cid: str, passphrase: str, *, actor: Actor = LOCAL) -> bytes:
        """A sealed bundle: everything needed to restore elsewhere. Contains
        the decoder, so it is encrypted and never part of a release."""
        from ..security.vault import export_sealed
        with self._lock(cid):
            c = self._case(cid, actor, "export")
            recs = {did: {k: self.store.get(k, did) for k in ("ir", "found", "lineage")} for did in c["docs"]}
            self._save(c, actor, "exported")
        return export_sealed({"schema": 1, "case": c, "records": recs}, passphrase, "case")

    def import_case(self, raw: bytes, passphrase: str, *, actor: Actor = LOCAL) -> str:
        """Always under a new id and the importer's ownership. The passphrase
        proves who may open a bundle, not that its content is honest: approvals
        and "I checked this" marks do not travel, so every file is checked and
        approved again here before it can be released."""
        from ..security.vault import import_sealed
        require(actor, "create")
        b = import_sealed(raw, passphrase, "case")
        if not isinstance(b, dict) or b.get("schema") != 1 or not isinstance(b.get("case"), dict) or not isinstance(b.get("records"), dict):
            raise DocAnonError("this case bundle is not in a format this version accepts", code="incompatible_schema")
        cid = None
        try:
            c, recs, old = _clean_case(b, self.profiles, actor), b["records"], str(b["case"]["id"])[:40]
            remap = {d: _new("d") for d in b["case"]["docs"]}
            irs = {remap[d]: Document.from_dict(r["ir"]) for d, r in recs.items() if r.get("ir")}
            fnd = {remap[d]: [Finding(**f) for f in r["found"]] for d, r in recs.items() if r.get("ir")}
            for nd, fs in fnd.items():
                for f in fs:
                    if f.type not in TYPES or not 0 <= f.start <= f.end <= len(irs[nd].block(f.loc).text):
                        raise ValueError
            ms_old = {idn._mid(d, f): idn._mid(remap[d], f) for d in recs for f in fnd.get(remap[d], []) if f.type == "PERSON"}
            for d, e in list(c["docs"].items()):
                ready = remap[d] in irs
                e.update(status="review" if ready else "error", error=None if ready else "not_included")
            c["docs"] = {remap[k]: v for k, v in c["docs"].items()}
            c["people"] = {ms_old.get(k, k): v for k, v in c["people"].items()}
            c["registry"] = {ms_old.get(k, k): v for k, v in c["registry"].items()}
            for x in c["decisions"]:
                x["mentions"] = [ms_old.get(i, i) for i in x["mentions"]]
                x["apart"] = [[ms_old.get(i, i) for i in g] for g in x["apart"]] if x.get("apart") else []
                x["target"], x["item"] = ms_old.get(x.get("target"), x.get("target")), None
            for x in c["dispositions"]:
                x["doc"] = remap.get(x.get("doc"), x.get("doc"))
            c["id"] = cid = _new("c")
            for d, r in recs.items():
                for k in ("ir", "found", "lineage") if r.get("ir") else ():
                    if r.get(k) is not None:
                        self._put(k, c, remap[d], r[k])
            self._save(c, actor, "imported", previous=old)
            self.review(cid, actor=actor)                     # everything a person will open has to open now
            self.receipt(cid, actor=actor)
            for nd in irs:
                self._plan(self.store.get("case", cid), nd)
        except Exception as exc:
            if cid:
                self._purge({"id": cid, "docs": dict.fromkeys(c["docs"], {})})
            log.warning("case import refused: %s", type(exc).__name__)
            raise DocAnonError("this case bundle is damaged", code="incompatible_schema") from None
        return cid


def _clean_case(b: dict, profiles, actor: Actor) -> dict:
    """The parts of an imported case we use, each with the type it must have."""
    c = b["case"]

    def want(ok) -> None:
        if not ok:
            raise ValueError
    want(c["profile"] in profiles and isinstance(c["docs"], dict) and set(b["records"]) == set(c["docs"]) and len(c["docs"]) <= 1000)
    for k in ("values", "people", "tokens"):
        want(isinstance(c[k], dict))
    for k in ("terms", "dispositions", "decisions", "audit"):
        want(isinstance(c[k], list))
    for h, t in c["tokens"].items():
        want(re.fullmatch(r"[0-9A-F]{32}", h) and t["type"] in TYPES and isinstance(t["display"], str))
    want(all(isinstance(v, str) for v in c["people"].values()) and isinstance(c.get("registry", {}), dict))
    want(all(isinstance(t, list) and len(t) == 2 and t[0] in TYPES and isinstance(t[1], str) for t in c["terms"]))
    want(all(isinstance(x, dict) and isinstance(x["mentions"], list) and isinstance(x.get("apart") or [], list)
             and all(isinstance(g, list) and all(isinstance(i, str) for i in g) for g in x.get("apart") or []) for x in c["decisions"]))
    want(all(isinstance(x, dict) and x["type"] in TYPES and isinstance(x["norm"], str) for x in c["dispositions"]))
    want(all(isinstance(x, dict) and isinstance(x["at"], str) and isinstance(x["by"], str) and isinstance(x["event"], str) for x in c["audit"]))
    docs = {}
    for d, x in c["docs"].items():
        want(isinstance(x, dict) and isinstance(b["records"][d], dict))
        want(all(isinstance(x[k], str) and len(x[k]) <= 300 for k in ("label", "original_name", "source_type", "source_digest")))
        want(all(isinstance(t, str) for t in [x.get("target") or "", *(x.get("targets") or [])]))
        docs[d] = {**{k: x[k] for k in ("label", "original_name", "source_type", "source_digest")}, "state": None, "progress": None,
                   "target": x.get("target"), "targets": x.get("targets") or []}
    return {"owner": actor.id, "grants": {}, "profile": c["profile"], "label": str(c["label"])[:80], "created_at": iso(parse(c["created_at"])),
            "expires_at": iso(parse(c["expires_at"])), "docs": docs, "rev": int(c["rev"]) + 1, "registry": dict(c.get("registry", {})),
            **{k: c[k] for k in ("values", "people", "tokens", "terms", "dispositions", "decisions", "audit")}}


def _display(texts: list[str]) -> str:
    """The best-attested full spelling, "First Last" before "LAST, FIRST"."""
    n: dict[str, int] = {}
    for t in texts:
        n[t] = n.get(t, 0) + 1
    return max(n, key=lambda t: (len(nz.name_parts(t)) > 1, "," not in t, not (t.isupper() or t.islower()), n[t], len(t), t))


def _counts(found: list[Finding]) -> dict[str, int]:
    out: dict[str, int] = {}
    for f in found:
        out[f.type] = out.get(f.type, 0) + 1
    return dict(sorted(out.items()))


def _by_source(found: list[Finding]) -> dict[str, int]:
    out: dict[str, int] = {}
    for f in found:
        out[f.source] = out.get(f.source, 0) + 1
    return dict(sorted(out.items()))


def _mime(t: str) -> str:
    from ..formats.write import MIME
    return MIME[t]
