"""Anonymize pipeline orchestrator.

Wires extract -> detect -> preview -> confirm -> scrub -> verify -> output
into a session object that the Flask routes drive step-by-step. Sessions
live in memory only - this is a single-user local tool.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import community as community_mod
from . import endpoints as endpoints_mod
from docanon.core.detect import detect
from docanon.core.ir import NEEDS_DECISION
from docanon.core.errors import DocAnonError, ReleaseBlocked
from docanon.formats.read import read

from .config import OUTPUT_DIR, RESTORED_DIR, STAGING_DIR, UPLOADS_DIR
from .detector import detect_pii, is_plain_amount
from .extractors import ExtractResult, extract
from .key_files import new_session_id, save_key_file
from docanon.security.redact import safe_error
from .logging_setup import get_logger
from .backstop import column_consensus, pattern_hits
from .mapper import VALID_TAGS, EntityRegistry
from .release_build import rebuild
from .replacer import LiteralReplacer, overlap_unions
from .scrubber import scrub_csv, scrub_docx, scrub_text, scrub_xlsx
from .verifier import TO_APP, verify_output

log = get_logger("pipeline")


# Already an identifier, not a person: `I`/`F` + hex from an earlier run.
_COMMUNITY_SHAPE = re.compile(r"\[?[IF](?:[0-9A-F]{16}|[0-9A-F]{8})\]?")

_SESSIONS: dict[str, "Session"] = {}
_SESSIONS_LOCK = threading.Lock()


@dataclass
class Session:
    id: str
    upload_path: Path
    original_filename: str
    endpoint: dict
    allowed_tags: list[str] = field(default_factory=list)
    custom_terms: list[tuple[str, str]] = field(default_factory=list)  # (tag, text)
    extract: Optional[ExtractResult] = None
    registry: Optional[EntityRegistry] = None
    detection_progress: list[dict] = field(default_factory=list)
    detection_complete: bool = False
    scrub_steps: list[dict] = field(default_factory=list)
    output_path: Optional[Path] = None
    key_path: Optional[Path] = None
    verify_result: Optional[dict] = None
    formula_warnings: list[str] = field(default_factory=list)
    preview: Optional[dict] = None     # built once after detection; polled often
    # Community identifiers from Family Graph (spreadsheets only; community.py).
    community: Optional["community_mod.CommunityState"] = None
    # "plan" / "commit" while a Family Graph call is in flight (can take
    # minutes on a large roster) - the UI shows it as the active step.
    fg_busy: str = ""
    fg_rows: int = 0                   # roster rows in that call (a count only)
    # extracting -> detecting -> community -> finishing -> done (status polling)
    stage: str = ""
    # Set once, before the scrub worker starts: confirm is never run twice.
    scrub_started: bool = False
    # Held by confirm (the Family Graph commit) and community retry, so two
    # Family Graph calls for one session can never overlap.
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)
    error: Optional[str] = None
    # Findings that need a decision before anything is released (SEC-02):
    # [{"id","type","text","why","blocking"}]. Real values - cleared on finish.
    findings: list[dict] = field(default_factory=list)
    accepted: list[tuple[str, str]] = field(default_factory=list)       # (type, text) kept on purpose
    dispositions: list[dict] = field(default_factory=list)              # {"type","action","reason"} - no values
    kept_types: list[str] = field(default_factory=list)
    coverage: list[dict] = field(default_factory=list)
    digest: str = ""                   # SHA-256 of the exact verified bytes
    counts: dict[str, int] = field(default_factory=dict)
    totals: dict[str, int] = field(default_factory=dict)
    cancelled: bool = False
    created_at: float = field(default_factory=time.monotonic)
    detected_at: Optional[float] = None   # when the preview became ready
    # Last operator action on this file (a review decision, retry, skip,
    # confirm). Idle time for expiry counts from the later of the two.
    last_activity: Optional[float] = None


def new_session(upload_path: Path, original_filename: str, allowed_tags: list[str],
                endpoint: Optional[dict] = None,
                custom_terms: Optional[list[tuple[str, str]]] = None) -> Session:
    sid = new_session_id()
    ep = endpoint or endpoints_mod.get_active() or {}
    sess = Session(
        id=sid,
        upload_path=upload_path,
        original_filename=original_filename,
        endpoint=ep,
        allowed_tags=allowed_tags,
        custom_terms=custom_terms or [],
    )
    with _SESSIONS_LOCK:
        _SESSIONS[sid] = sess
    log.info("session created: id=%s type=%s", sid, upload_path.suffix)
    return sess


def get_session(sid: str) -> Optional[Session]:
    with _SESSIONS_LOCK:
        return _SESSIONS.get(sid)


# A session parked at the preview this long was abandoned (tab closed without
# the page reaching the server, browser crash). Its upload still holds the
# original document, so it is discarded.
ABANDONED_AFTER_S = 2 * 60 * 60


def touch(sess: Session) -> None:
    """The operator did something with this file - it is not abandoned."""
    sess.last_activity = time.monotonic()


def _idle(s: Session, now: float, max_idle_s: float, own_lock: bool = False) -> bool:
    # Never while a Family Graph call or a confirm holds the file: a long
    # review ends in a commit that may run for minutes, and discarding it
    # then loses the output of ids Family Graph has just written.
    if (s.lock.locked() and not own_lock) or s.fg_busy or (s.scrub_started and not s.findings):
        return False
    last = s.detected_at if s.last_activity is None else max(s.detected_at, s.last_activity)
    return now - last > max_idle_s


def expire_abandoned(max_idle_s: float = ABANDONED_AFTER_S) -> int:
    """Discard sessions left at the preview for longer than `max_idle_s`
    since detection finished or the operator last acted on them.

    Only sessions whose detection finished and that were never confirmed -
    a detection still running (slow LLM, huge file) is never touched, and
    neither is a file with a Family Graph call or confirm in flight.
    """
    def stale(s: Session, now: float, own_lock: bool = False) -> bool:
        if s.detected_at is None or not _idle(s, now, max_idle_s, own_lock):
            return False
        return bool(s.findings) or (s.verify_result is None and s.error is None and not s.scrub_steps)

    with _SESSIONS_LOCK:
        candidates = [s for s in _SESSIONS.values() if stale(s, time.monotonic())]
    discarded = 0
    for sess in candidates:
        # Take the file's own lock first, so a confirm that starts right now
        # either wins (and the file is kept) or finds the file gone.
        if not sess.lock.acquire(blocking=False):
            continue
        try:
            with _SESSIONS_LOCK:
                if _SESSIONS.get(sess.id) is not sess or not stale(sess, time.monotonic(), own_lock=True):
                    continue
                _SESSIONS.pop(sess.id)
        finally:
            sess.lock.release()
        cleanup_session_files(sess, remove_output=True)
        log.info("session discarded: id=%s", sess.id)
        discarded += 1
    if discarded:
        log.info("abandoned sessions discarded: %d", discarded)
    _expire_finished(max_idle_s)
    purge_restored(RESTORED_KEEP_S)
    return discarded


RESTORED_KEEP_S = 24 * 60 * 60


def _expire_finished(max_idle_s: float) -> None:
    """Forget finished and failed runs. Their sanitized file and encrypted key
    stay on disk; nothing else of them is needed."""
    now = time.monotonic()
    with _SESSIONS_LOCK:
        for sid, s in list(_SESSIONS.items()):
            ended = s.error is not None or (s.verify_result is not None and not s.findings)
            if ended and now - max(s.created_at, s.last_activity or 0, s.detected_at or 0) > max_idle_s:
                del _SESSIONS[sid]


def purge_restored(older_than_s: float) -> int:
    """Restored files hold real names. They are for downloading, not keeping."""
    n = 0
    for p in RESTORED_DIR.iterdir():
        try:
            if p.is_file() and time.time() - p.stat().st_mtime > older_than_s:
                p.unlink()
                n += 1
        except OSError:
            pass
    if n:
        log.info("restored files expired: %d", n)
    return n


def purge_stale_uploads() -> int:
    """Startup: anything already in /uploads belongs to a run that never
    finished (crash, restart, closed tab). It still holds original documents,
    so it is deleted - as are leftover LibreOffice conversion temp dirs."""
    import tempfile
    removed = 0
    for p in [*UPLOADS_DIR.iterdir(), *STAGING_DIR.iterdir()]:
        try:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink()
            removed += 1
        except OSError as exc:
            log.warning("stale upload not removed: %s", type(exc).__name__)
    for d in Path(tempfile.gettempdir()).glob("docanon-conv-*"):
        shutil.rmtree(d, ignore_errors=True)
        removed += 1
    purge_restored(0)
    if removed:
        log.info("startup cleanup: %d stale upload(s) / conversion dir(s) deleted", removed)
    return removed


def discard_session(sid: str) -> None:
    with _SESSIONS_LOCK:
        sess = _SESSIONS.pop(sid, None)
    if not sess:
        return
    with _PUBLISH_LOCK:
        sess.cancelled = True
        if sess.key_path is not None and not (sess.verify_result or {}).get("passed"):
            sess.key_path.unlink(missing_ok=True)
    cleanup_session_files(sess, remove_output=True)
    _purge_memory(sess)
    log.info("session discarded: id=%s", sid)


def _purge_memory(sess: Session) -> None:
    """Drop the document text and the value lists once they have served."""
    if sess.registry is not None:
        sess.counts = sess.registry.counts_per_type()
        sess.totals = {"entities": sess.registry.total_entities(), "replacements": sess.registry.total_replacements()}
    sess.extract = sess.registry = sess.preview = None
    sess.custom_terms, sess.findings, sess.accepted = [], [], []


def cleanup_session_files(sess: Session, remove_output: bool = False) -> None:
    """Delete every temp file a session created (CLAUDE.md temp hygiene, H1).

    Runs on every terminal state - success, failure, cancel. Removes the
    upload, any LibreOffice conversion directory, staged scrub files, and
    (when `remove_output` is set, i.e. failure/cancel) the output file too.
    The key file and a verified output are the only artifacts that survive.
    """
    try:
        if sess.upload_path.exists() and UPLOADS_DIR in sess.upload_path.parents:
            sess.upload_path.unlink()
            log.info("upload deleted: session=%s", sess.id)
    except OSError as exc:
        log.warning("upload cleanup failed: %s", safe_error(exc))

    # LibreOffice conversion dir (working_path lives in a docanon-conv-* tempdir).
    if sess.extract and sess.extract.working_path:
        wp = Path(sess.extract.working_path)
        if wp != sess.upload_path and wp.parent.name.startswith("docanon-conv-"):
            shutil.rmtree(wp.parent, ignore_errors=True)
            log.info("conversion tempdir removed: session=%s", sess.id)

    for p in STAGING_DIR.glob(f"*{sess.id}*"):
        try:
            p.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("staging cleanup failed: %s", type(exc).__name__)

    if sess.output_path:
        # Staged intermediates from the scrubber, if a crash left them behind.
        for staged in (sess.output_path.with_suffix(".staged.docx"),
                       sess.output_path.with_suffix(".staged.xlsx")):
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                pass
        if remove_output:
            try:
                if sess.output_path.exists():
                    sess.output_path.unlink()
                    log.info("output removed: session=%s", sess.id)
            except OSError as exc:
                log.warning("output cleanup failed: %s", safe_error(exc))


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------

def run_extract_and_detect(sess: Session) -> Session:
    """Extract text from the upload, then run LLM detection across chunks.

    Any failure is terminal: the temp upload (and any conversion dir) is
    deleted immediately - PII must not linger on disk after a failed run.
    """
    sess.stage = "extracting"
    try:
        sess.extract = extract(sess.upload_path)
    except Exception as exc:  # bubble up clean error to UI
        log.error("session %s extract failed: %s", sess.id, safe_error(exc))
        cleanup_session_files(sess)
        # Set the error last - it is the completion signal the UI polls, and
        # cleanup must already be done when it appears.
        sess.error = f"extraction failed: {safe_error(exc)}"
        return sess

    def on_chunk(info: dict) -> None:
        sess.detection_progress.append(info)

    sess.stage = "detecting"
    try:
        sess.registry = detect_pii(
            sess.extract.text,
            allowed_tags=sess.allowed_tags or None,
            on_chunk=on_chunk,
            endpoint=sess.endpoint,
        )
    except Exception as exc:
        log.error("session %s detect failed: %s", sess.id, safe_error(exc))
        cleanup_session_files(sess)
        sess.error = f"detection failed: {safe_error(exc)}"
        return sess

    # Operator-supplied custom terms are guaranteed catches - registered after
    # detection so an LLM tag on the same text wins (first tag is stable).
    for tag, term in sess.custom_terms:
        if term and term in sess.extract.text:
            try:
                sess.registry.add(term, tag)
            except (ValueError, RuntimeError) as exc:
                log.warning("custom term skipped: tag=%s reason=%s", tag, safe_error(exc))

    _backstop(sess)

    # Community identifiers: ask Family Graph who these people are. Never
    # fails the run - a problem shows in the preview with a retry, and
    # confirm stays blocked until the operator retries or opts out.
    sess.stage = "community"
    try:
        community_mod.plan_for_session(sess)
    except Exception as exc:  # defensive: the layer is optional, detection is not
        log.exception("session %s community plan crashed: %s", sess.id, type(exc).__name__)
        sess.community = community_mod.CommunityState(status="error", error="community ids unavailable")
    finally:
        sess.fg_busy = ""
    sess.stage = "finishing"

    # Overlapping detections ("Patient Jane" + "Jane Smith") would leave a
    # fragment ("Smith") behind whichever wins. Register the overlapping
    # stretch as one value so it is replaced whole.
    unions = overlap_unions(sess.extract.text, list(sess.registry.replacements))
    for union, members in unions:
        longest = max(members, key=len)
        tag = sess.registry.replacements[longest].strip("[]").split("_", 1)[0]
        try:
            sess.registry.add(union, tag)
        except (ValueError, RuntimeError) as exc:
            log.warning("overlap union skipped: tag=%s reason=%s", tag, safe_error(exc))
    if unions:
        log.info("session %s overlapping detections merged: %d", sess.id, len(unions))

    sess.detected_at = time.monotonic()
    sess.stage = "done"
    sess.detection_complete = True
    counts = sess.registry.counts_per_type()
    log.info(
        "session %s detect complete: entities=%d replacements=%d %s",
        sess.id,
        sess.registry.total_entities(),
        sess.registry.total_replacements(),
        " ".join(f"{k}={v}" for k, v in sorted(counts.items())),
    )
    return sess


def _backstop(sess: Session) -> None:
    """Deterministic recall on top of the LLM (see backstop.py)."""
    reg = sess.registry
    allowed = set(sess.allowed_tags or [])
    tables = sess.extract.payload.get("tables")
    if tables is None and sess.extract.payload.get("rows") is not None:
        tables = [sess.extract.payload["rows"]]            # CSV
    added: dict[str, int] = {}

    def add(value: str, tag: str, source: str) -> None:
        if value in reg.replacements or (allowed and tag not in allowed):
            return
        try:
            reg.add(value, tag)
            added[source] = added.get(source, 0) + 1
        except (ValueError, RuntimeError) as exc:
            log.warning("backstop value skipped: tag=%s reason=%s", tag, safe_error(exc))

    if tables:
        detected = {o: ph.strip("[]").split("_", 1)[0] for o, ph in reg.replacements.items()}
        for v, tag in column_consensus(tables, detected, is_plain_amount):
            add(v, tag, "column")
    for v, tag in pattern_hits(sess.extract.text, allowed or VALID_TAGS):
        add(v, tag, "pattern")
    # The core's structural checks (column headers, name lists, labels). What
    # they find shows in the preview now instead of blocking the output later.
    try:
        found = detect(read(sess.extract.working_path or sess.upload_path))
    except DocAnonError as exc:
        log.warning("session %s structural checks unavailable: %s", sess.id, exc.code)
        found = []
    in_text = sess.extract.text
    for f in found:
        v, tag = f.text.strip(), TO_APP.get(f.type, f.type)
        if f.source == "wrap":                         # cut by a line break: take it as it stands in the text
            m = re.search(r"\s*".join(map(re.escape, re.sub(r"\s", "", v))), in_text)
            v = m.group() if m else v
        if f.source != "wrapped" and v and v in in_text and not _COMMUNITY_SHAPE.fullmatch(v) and not is_plain_amount(v) and tag in VALID_TAGS:
            add(v, tag, "structure")
    if added:
        log.info("session %s backstop added: column_consensus=%d patterns=%d structure=%d",
                 sess.id, added.get("column", 0), added.get("pattern", 0), added.get("structure", 0))


def confirm_and_scrub(sess: Session, deselected: Optional[list[str]] = None,
                      deselected_types: Optional[list[str]] = None) -> Session:
    """Apply replacements + deep scrub + verification.

    `deselected` is a list of original PII strings the operator removed in
    the preview panel; `deselected_types` removes every value of those types
    (whole document, not just the part the preview showed).
    """
    if sess.registry is None or sess.extract is None:
        sess.error = "session not detected yet"
        return sess
    if sess.verify_result is not None:
        # Already scrubbed - source temp files are gone, nothing to redo.
        log.warning("session %s confirm ignored: already scrubbed", sess.id)
        return sess
    sess.scrub_started = True

    # Unticking a value in the preview is a decision to leave it, so the final
    # check does not ask about it again.
    for original in deselected or []:
        ph = sess.registry.replacements.get(original)
        if ph:
            sess.accepted.append((ph.strip("[]").split("_", 1)[0], original))
        sess.registry.drop(original)
    # Amounts the model was not allowed to mask are not accepted here: "48213"
    # under "Student ID" looks like one too, and the final check must see it.
    off = set(deselected_types or [])
    if sess.allowed_tags:
        off |= VALID_TAGS - set(sess.allowed_tags)
    sess.kept_types = sorted(off)
    if deselected_types:
        n = sess.registry.drop_types(deselected_types)
        log.info("session %s types kept as original text: %s (%d values)",
                 sess.id, ",".join(sorted(deselected_types)), n)

    return _scrub(sess)


REASONS = ("public_information", "not_personal", "needed_for_analysis", "checked_against_source")


def resolve_findings(sess: Session, items: list[dict]) -> int:
    """Record the operator's answers. Returns how many findings they covered.
    `mask` hides the value everywhere; `allow` keeps it, with a reason."""
    by_id = {f["id"]: f for f in sess.findings}
    n = 0
    for it in items:
        f = by_id.get(it.get("id")) if isinstance(it, dict) else None
        if f is None:
            raise ValueError("unknown finding")
        if it.get("action") == "mask":
            if not f["text"].strip():
                raise ValueError("this finding has no value to mask")
            if f["type"] == "COVERAGE":
                raise ValueError("an unreadable part cannot be masked - compare it with the source")
            tag = f["type"] if f["type"] in VALID_TAGS else "PERSON"
            sess.registry.add(f["text"], tag)
            sess.dispositions.append({"type": tag, "action": "mask", "reason": ""})
        elif it.get("action") == "allow":
            if f["blocking"] or it.get("reason") not in REASONS:
                raise ValueError("choose a reason for leaving this value as it is")
            sess.accepted.append((f["type"], f["text"]))
            sess.dispositions.append({"type": f["type"], "action": "allow", "reason": it["reason"]})
        else:
            raise ValueError("action must be mask or allow")
        n += 1
    log.info("session %s findings answered: %d of %d", sess.id, n, len(by_id))
    return n


def rescrub(sess: Session) -> Session:
    return _scrub(sess)


def _scrub(sess: Session) -> Session:
    """Write to staging, rebuild from inspected content, verify those exact
    bytes, and only then publish them. Runs again after findings are answered."""
    if sess.registry is None or sess.extract is None:
        sess.error = "this file is no longer available"
        return sess
    sess.findings = []
    rmap = sess.registry.as_replacement_map()
    # Community identifiers committed to Family Graph by the confirm route.
    ov = community_mod.overrides_for(sess)
    if not rmap and not ov.cells and not sess.accepted:
        sess.error = "no replacements to apply (registry empty)"
        return sess

    suffix = sess.extract.original_suffix
    out_ext = sess.extract.output_ext
    # Opaque: this name travels to the AI tool with the file.
    out_name = f"doc_anon_{sess.id}{out_ext}"
    out_path = STAGING_DIR / f"scrub_{sess.id}{out_ext}"
    ready_path = STAGING_DIR / f"ready_{sess.id}{out_ext}"

    sess.scrub_steps.append({"step": "applying replacements", "status": "active"})
    if ov.cells:
        sess.scrub_steps.append({"step": f"community ids: {len(ov.registry)} people and households",
                                 "status": "done"})
    log.info("session %s scrub start: out=%s community_cells=%d", sess.id, out_name, len(ov.cells))
    # One engine for the whole scrub, with the community tokens protected so
    # no short value (a grade, a room number) can be written inside one.
    replacer = LiteralReplacer(rmap, extra_protected=ov.tokens)

    try:
        # First to plain values, while the results Excel saved for its formulas
        # are still there; the scrub would lose them. This pass also yields the
        # inventory of what the source held.
        source = sess.extract.working_path
        if suffix in ("xlsx", "xls", "ods", "docx", "doc", "odt"):
            source = STAGING_DIR / f"source_{sess.id}{out_ext}"
            sess.coverage = rebuild(sess.extract.working_path, source)
        elif sess.extract.payload.get("coverage"):
            sess.coverage = sess.extract.payload["coverage"]
        if suffix in ("xlsx", "xls", "ods"):
            result = scrub_xlsx(source, replacer, out_path,
                                cell_overrides=ov.cells, append_columns=ov.append_columns)
        elif suffix in ("docx", "doc", "odt"):
            result = scrub_docx(source, replacer, out_path)
        elif suffix == "csv":
            result = scrub_csv(sess.extract, replacer, out_path,
                               cell_overrides=ov.cells, append_columns=ov.append_columns)
        else:
            result = scrub_text(sess.extract, replacer, out_path)
        rebuild(out_path, ready_path)
        out_path.unlink(missing_ok=True)
        result.output_path = ready_path
    except Exception as exc:
        log.exception("session %s scrub failed: %s", sess.id, safe_error(exc))
        cleanup_session_files(sess, remove_output=True)
        sess.error = f"scrub failed: {safe_error(exc)}" + community_mod.after_commit_note(sess)
        if sess.cancelled:                      # its files vanished because the operator cancelled
            sess.error = "this file was cancelled"
        return sess

    sess.scrub_steps[-1]["status"] = "done"
    for layer in result.layers_cleaned:
        sess.scrub_steps.append({"step": f"deep scrub: {layer}", "status": "done"})
    sess.formula_warnings = result.formula_warnings
    community_mod.note_scrub(sess, ov, result.overrides_skipped)

    sess.scrub_steps.append({"step": "verification scan running", "status": "active"})
    try:
        verify = verify_output(ready_path, rmap, extra_protected=ov.tokens,
                               accepted=sess.accepted, accepted_types=sess.kept_types)
        digest = _digest(ready_path)
        # Every original a community token replaced must be gone too - a name
        # cell the model never flagged is covered only by the identity layer.
        if not verify.total_matches and ov.identity_cells:
            residue = _community_residue(result.output_path, ov)
            if residue:
                log.error("session %s verify: %d community cell original(s) survived", sess.id, residue)
                verify.passed = False
                verify.map_match_types = sorted(set(verify.map_match_types) | {"PERSON"})
                verify.total_matches += residue
        # Parts nobody could read are not "clean". The operator compares them
        # with the source, or does not release the file.
        for c in sess.coverage:
            if c["status"] in NEEDS_DECISION and ("COVERAGE", c["what"]) not in sess.accepted:
                verify.passed = False
                verify.findings.append({"id": f"c{len(verify.findings)}", "type": "COVERAGE", "text": c["what"],
                                        "why": c.get("detail") or "could not be read reliably", "blocking": False})
        sess.scrub_steps[-1]["status"] = "done" if verify.passed else "err"
        if verify.passed and not sess.cancelled:
            sess.key_path = save_key_file(
                session_id=sess.id,
                original_filename=sess.original_filename,
                endpoint=sess.endpoint,
                pii_types_scrubbed=sorted(sess.registry.counts_per_type().keys()),
                registry=sess.registry,
                sheet_titles=result.sheet_titles,
                extra=community_mod.key_fields(sess, ov),
            )
    except Exception as exc:
        # An output that can't be verified is never released. Without this,
        # an exception here killed the worker thread silently and the UI sat
        # on "verification scan running" forever.
        log.exception("session %s verify failed: %s", sess.id, type(exc).__name__)
        sess.scrub_steps[-1]["status"] = "err"
        cleanup_session_files(sess, remove_output=True)
        sess.error = f"verification could not run ({type(exc).__name__}). Nothing was released."
        if sess.cancelled:                      # its files vanished because the operator cancelled
            sess.error = "this file was cancelled"
        return sess

    if verify.passed:
        if not _publish(sess, ready_path, OUTPUT_DIR / out_name, digest):
            return sess
        sess.scrub_steps.append({"step": "output ready", "status": "done"})
        # Success: the upload (and any conversion dir) has served its purpose.
        cleanup_session_files(sess)
        _purge_memory(sess)
    elif verify.state == "REVIEW REQUIRED":
        # Nothing is released, and the upload stays until the operator has
        # answered every finding (or cancels, or walks away: expire_abandoned).
        ready_path.unlink(missing_ok=True)
        sess.findings = verify.findings
        sess.detected_at = time.monotonic()
        sess.scrub_steps.append({"step": f"review needed: {len(verify.findings)} possible value(s) left", "status": "err"})
    else:
        sess.scrub_steps.append({"step": "output blocked - verification failed", "status": "err"})
        # The failed output still contains PII by definition - quarantine it.
        cleanup_session_files(sess, remove_output=True)

    # Set last - verify_result is the completion signal the UI polls, and all
    # cleanup must already be done when it appears.
    sess.verify_result = {
        "passed": verify.passed,
        "state": verify.state,
        "map_match_types": verify.map_match_types,
        "warnings": verify.regex_match_types,
        "total_matches": verify.total_matches,
    }

    log.info(
        "session %s scrub complete: verified=%s out=%s",
        sess.id, verify.passed, out_name,
    )
    return sess


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


_PUBLISH_LOCK = threading.Lock()


def _publish(sess: Session, ready: Path, dest: Path, digest: str) -> bool:
    """Move exactly the verified bytes into the approved folder, in one step.
    A cancel that got in first wins: then nothing is published."""
    with _PUBLISH_LOCK:
        if sess.cancelled or _digest(ready) != digest:
            for p in (ready, sess.key_path):
                if p is not None:
                    p.unlink(missing_ok=True)
            sess.key_path = None
            sess.error = "this file was cancelled" if sess.cancelled else "the file changed after it was checked"
            log.warning("session %s not published: %s", sess.id, "cancelled" if sess.cancelled else "digest mismatch")
            cleanup_session_files(sess, remove_output=True)
            return False
        os.replace(ready, dest)
        sess.output_path, sess.digest = dest, digest
    log.info("session %s published: %s bytes=%d", sess.id, dest.name, dest.stat().st_size)
    return True


def released_bytes(sess: Optional[Session]) -> bytes:
    """The one gate every export goes through: approved folder, verified, and
    still the same bytes. Raises ReleaseBlocked otherwise."""
    if sess is None or sess.cancelled or not sess.verify_result or not sess.verify_result.get("passed") \
            or sess.output_path is None or sess.output_path.parent != OUTPUT_DIR:
        raise ReleaseBlocked("verification has not passed - nothing to release", code="not_approved")
    if not sess.output_path.is_file():
        raise ReleaseBlocked("the output file is gone", code="missing")
    data = sess.output_path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sess.digest:
        log.error("session %s release refused: file changed after verification", sess.id)
        raise ReleaseBlocked("the file changed after it was checked", code="digest_mismatch")
    return data


def _community_residue(output_path: Path, ov) -> int:
    """How many rewritten roster cells' original names still appear, as a
    whole word, anywhere in the output. A name cell is covered by its
    community token even when the model never flagged the name, so the
    normal map scan can't see this leak: "Ann" left in a notes column.
    Whole words only - "Ann" inside "Annual" is not the name."""
    import re as _re
    originals = sorted({c["original"].strip() for c in ov.identity_cells
                        if c.get("original") and any(ch.isalpha() for ch in c["original"])},
                       key=len, reverse=True)
    if not originals:
        return 0
    pat = _re.compile(r"(?<!\w)(?:" + "|".join(_re.escape(o) for o in originals) + r")(?!\w)")
    text = extract(output_path).text
    for tok in ov.tokens:
        text = text.replace(tok, " ")
    return len(pat.findall(text))


def anonymized_text(sess: Session) -> str:
    """Return the anonymized text from the session output, for on-screen copy/paste.

    For text outputs (.txt / .csv / .html) we read the file directly. For
    DOCX / XLSX / PDF / PPTX we re-run the extractor against the scrubbed
    output so the user gets readable text without having to open the file
    in another app. The file itself is still the authoritative deliverable
    that downstream tools should consume.
    """
    data = released_bytes(sess)

    suffix = sess.output_path.suffix.lower().lstrip(".")
    if suffix in ("txt", "md", "csv", "html", "htm", "rtf"):
        return data.decode("utf-8", errors="replace")
    # Binary formats - re-extract.
    return extract(sess.output_path).text
