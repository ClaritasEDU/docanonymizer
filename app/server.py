"""Flask server. Single-page app + JSON API.

Routes:
  GET  /                              - the single-page UI
  GET  /api/health                    - server liveness
  GET  /api/endpoints                 - list configured LLM endpoints
  POST /api/endpoints                 - add or update endpoint
  DEL  /api/endpoints/<id>            - delete endpoint
  POST /api/endpoints/<id>/select     - set as active
  POST /api/endpoints/health          - health-check all (or one)
  POST /api/endpoints/check-local     - dry-run is_local_url for an entered URL

  GET  /api/github                    - list GitHub connections (token redacted)
  POST /api/github                    - add or update connection
  DEL  /api/github/<id>               - delete connection
  POST /api/github/<id>/test          - test PAT/repo access
  POST /api/github/push               - push a session output
        (the four /api/github routes exist only with DOCANON_DEV_GITHUB_EXPORT=1)

  POST /api/anonymize/upload          - multipart upload, kicks off detection
  GET  /api/anonymize/<sid>/status    - poll detection progress + preview data
  POST /api/anonymize/<sid>/confirm   - confirm preview, run scrub + verify
  GET  /api/anonymize/<sid>/results   - get final results / verification status
  GET  /api/anonymize/<sid>/download/file  - download scrubbed file
  POST /api/anonymize/<sid>/resolve        - answer findings {items:[{id, action, reason}]}
  POST /api/anonymize/<sid>/cancel    - discard session, delete upload
  GET  /api/anonymize/<sid>/community - community-id review items (rosters)
  POST /api/anonymize/<sid>/community/decide - {key, action, target?}
  POST /api/anonymize/<sid>/community/skip   - {skip: bool} continue without ids
  POST /api/anonymize/<sid>/community/retry  - ask Family Graph again

  GET  /api/familygraph               - connection settings (key redacted)
  POST /api/familygraph               - save {base_url, api_key?, category}
  DEL  /api/familygraph               - disconnect
  POST /api/familygraph/test          - reachability + key check

  POST /api/unanonymize               - restore a file (AI output or anonymized file)
  POST /api/unanonymize/text          - restore pasted text (AI output)
  GET  /api/unanonymize/download/<id> - download restored file (by object id)

  GET  /api/keys                       - list keys for the unanonymize picker
  POST /api/keys/import                - copy an external key file into /keys
  POST /api/keys/export                - {name, passphrase} -> encrypted export
  POST /api/keys/migrate               - {consent: true} encrypt keys from older versions
  POST /api/keys/delete-plaintext      - {confirm: true} delete their originals
  GET  /api/vault                      - key source, locked?
  POST /api/vault/unlock, /api/vault/lock
  GET  /api/log/tail                   - tail the log file (last N lines)

Every route except /open (which takes the launch link) and /static needs the
session cookie; every change also needs the CSRF header. See authgate.py.
"""

from __future__ import annotations

import io
import json
import secrets
import threading
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from flask import Flask, abort, jsonify, redirect, render_template, request, send_file
from werkzeug.exceptions import HTTPException
from werkzeug.utils import secure_filename

from docanon.core.errors import DocAnonError, ReleaseBlocked, VaultError
from docanon.security.redact import safe_error

from . import community as community_mod
from . import endpoints as endpoints_mod
from . import familygraph
from . import github_mgr
from . import pipeline
from . import unanonymize as unan
from . import vaultkeeper
from . import workspace
from .authgate import COOKIE, HEADER, Gate
from .config import (
    DEV_GITHUB_EXPORT,
    LOG_FILE,
    MAX_UPLOAD_BYTES,
    PORT,
    RESTORED_DIR,
    STATIC_DIR,
    TEMPLATES_DIR,
    UPLOADS_DIR,
)
from .extractors import OUTPUT_NOTES, SUPPORTED, libreoffice_available
from .key_files import (delete_plaintext_backups, export_key_file, import_key_file, list_recent, load_key_file,
                        migrate, plaintext_backups, read_external_key, saved_key_path)
from .logging_setup import get_logger
from .mapper import TAG_ORDER, VALID_TAGS
from .replacer import LiteralReplacer
from .restorer import KeyConflictError, KeyIndex, build_index, restore_text

log = get_logger("server")


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder=str(TEMPLATES_DIR),
        static_folder=str(STATIC_DIR),
        static_url_path="/static",
    )
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES
    gate = app.extensions["docanon_gate"] = Gate()
    restored: dict[str, tuple[Path, str]] = {}      # object id -> (file, download name)

    endpoints_mod.ensure_initialized()
    pipeline.purge_stale_uploads()
    _log_startup()

    # -----------------------------------------------------------------------
    # Same-origin guard. Any web page the operator visits can send a POST to
    # 127.0.0.1 (a text/plain "simple" request needs no CORS preflight), and
    # a rebinding host name can make a page's own origin point here. So: the
    # Host must be this machine, and a state-changing request that carries
    # browser origin headers must come from this app's own page. A request
    # with none of them is not from a browser page (curl, tests).
    # -----------------------------------------------------------------------
    @app.after_request
    def private_headers(resp):
        # Nothing here belongs in a cache, a frame, or another site's hands.
        if not request.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-store"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        resp.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        return resp

    @app.errorhandler(DocAnonError)
    def known_problem(exc):
        code = {"vault_locked": 423, "not_found": 404, "not_approved": 403, "missing": 404, "digest_mismatch": 409}.get(exc.code, 400)
        log.warning("%s %s refused: %s", request.method, request.url_rule, exc.code)
        return jsonify({"error": str(exc), "code": exc.code}), code

    @app.errorhandler(Exception)
    def unexpected(exc):
        if isinstance(exc, HTTPException):
            return exc
        log.exception("%s %s failed: %s", request.method, request.url_rule, safe_error(exc))
        return jsonify({"error": safe_error(exc), "code": "internal_error"}), 500

    @app.get("/open")
    def open_link():
        """The launch link from the terminal. Sets the session cookie."""
        cookie = gate.enter(request.args.get("t", ""))
        if cookie is None:
            log.warning("launch link refused")
            return _closed_page(), 403
        resp = redirect("/")
        resp.set_cookie(COOKIE, cookie, httponly=True, samesite="Strict", path="/")
        log.info("session opened")
        return resp

    @app.before_request
    def same_origin_only():
        if _host_name(request.host) not in _LOCAL_HOSTS:
            log.warning("request refused: foreign Host header on %s %s", request.method, request.path)
            return jsonify({"error": "this app only answers on 127.0.0.1 / localhost"}), 403
        if request.path == "/open" or request.path.startswith("/static/"):
            return None
        cookie = request.cookies.get(COOKIE)
        if gate.csrf(cookie) is None:
            if request.path in ("/", "/workspace"):
                return _closed_page(), 401
            return jsonify({"error": "open the link shown in the terminal first", "code": "no_session"}), 401
        if request.path not in _BACKGROUND and not request.path.endswith("/status"):
            gate.touch(cookie)
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return None
        why = _cross_site_reason(request)
        if why:
            log.warning("request refused: cross-site %s %s (%s)", request.method, request.path, why)
            return jsonify({"error": "cross-site request refused"}), 403
        if not gate.csrf_ok(cookie, request.headers.get(HEADER)):
            log.warning("request refused: missing or wrong CSRF token on %s %s", request.method, request.path)
            return jsonify({"error": "reload the page and try again", "code": "csrf"}), 403
        return None

    # -----------------------------------------------------------------------
    # UI
    # -----------------------------------------------------------------------
    @app.get("/")
    def index():
        return render_template(
            "index.html",
            supported_extensions=sorted(SUPPORTED),
            output_notes=OUTPUT_NOTES,
            valid_tags=TAG_ORDER,
            libreoffice=libreoffice_available(),
            csrf=gate.csrf(request.cookies.get(COOKIE)),
            github=DEV_GITHUB_EXPORT,
        )

    workspace.register(app, gate)

    # -----------------------------------------------------------------------
    # Health
    # -----------------------------------------------------------------------
    @app.get("/api/health")
    def health():
        return jsonify({"status": "ok"})

    # -----------------------------------------------------------------------
    # Endpoint manager
    # -----------------------------------------------------------------------
    @app.get("/api/endpoints")
    def ep_list():
        return jsonify({
            "endpoints": endpoints_mod.list_endpoints(),
            "active": (endpoints_mod.get_active() or {}).get("id"),
        })

    @app.post("/api/endpoints")
    def ep_save():
        payload = request.get_json(force=True, silent=True) or {}
        try:
            saved = endpoints_mod.add_or_update(payload)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"endpoint": saved})

    @app.delete("/api/endpoints/<eid>")
    def ep_delete(eid: str):
        ok = endpoints_mod.delete(eid)
        return ("", 204) if ok else (jsonify({"error": "not found"}), 404)

    @app.post("/api/endpoints/<eid>/select")
    def ep_select(eid: str):
        if not endpoints_mod.set_last_used(eid):
            return jsonify({"error": "not found"}), 404
        return jsonify({"active": eid})

    @app.post("/api/endpoints/health")
    def ep_health():
        # The open page polls this every 30s - a cheap moment to discard
        # sessions abandoned at the preview.
        pipeline.expire_abandoned()
        payload = request.get_json(silent=True) or {}
        eid = payload.get("id")
        if eid:
            ep = endpoints_mod.get(eid)
            if not ep:
                return jsonify({"error": "not found"}), 404
            return jsonify({"results": [endpoints_mod.health_check(ep)]})
        return jsonify({"results": endpoints_mod.health_check_all()})

    @app.post("/api/endpoints/check-local")
    def ep_check_local():
        payload = request.get_json(force=True, silent=True) or {}
        url = payload.get("base_url", "")
        return jsonify({"local": endpoints_mod.is_local_url(url)})

    # -----------------------------------------------------------------------
    # GitHub manager - development with synthetic data only (SEC-09). In a
    # normal start these routes do not exist.
    # -----------------------------------------------------------------------
    if DEV_GITHUB_EXPORT:
        log.warning("GitHub export is ON (development). Git history is permanent - synthetic data only.")

        @app.get("/api/github")
        def gh_list():
            return jsonify({"connections": github_mgr.list_connections()})

        @app.post("/api/github")
        def gh_save():
            payload = request.get_json(force=True, silent=True) or {}
            try:
                saved = github_mgr.add_or_update(payload)
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            return jsonify({"connection": saved})

        @app.delete("/api/github/<cid>")
        def gh_delete(cid: str):
            ok = github_mgr.delete(cid)
            return ("", 204) if ok else (jsonify({"error": "not found"}), 404)

        @app.post("/api/github/<cid>/test")
        def gh_test(cid: str):
            conn = github_mgr.get(cid)
            if not conn:
                return jsonify({"error": "not found"}), 404
            return jsonify(github_mgr.test_connection(conn))

        @app.post("/api/github/push")
        def gh_push():
            payload = request.get_json(force=True, silent=True) or {}
            sid = payload.get("session_id")
            cid = payload.get("connection_id")
            sess = pipeline.get_session(sid) if sid else None
            if not sess:
                return jsonify({"error": "session not found or has no output"}), 404
            pipeline.released_bytes(sess)
            if payload.get("synthetic") is not True:
                return jsonify({"error": "confirm that this file holds synthetic data only"}), 400
            conn = github_mgr.get(cid) if cid else None
            if not conn:
                return jsonify({"error": "github connection not found"}), 404
            result = github_mgr.push_file(
                conn,
                sess.output_path,
                dest_path=payload.get("path"),
                branch=payload.get("branch"),
                commit_message=payload.get("commit_message"),
            )
            if result.get("status") != "ok":
                return jsonify(result), 502
            return jsonify(result)

    # -----------------------------------------------------------------------
    # Anonymize pipeline
    # -----------------------------------------------------------------------
    @app.post("/api/anonymize/upload")
    def anon_upload():
        pipeline.expire_abandoned()
        if "file" not in request.files:
            return jsonify({"error": "no file"}), 400
        f = request.files["file"]
        if not f.filename:
            return jsonify({"error": "empty filename"}), 400
        safe = secure_filename(f.filename)
        suffix = Path(safe).suffix.lower().lstrip(".")
        if suffix not in SUPPORTED:
            return jsonify({"error": f"unsupported file type: .{suffix}"}), 400

        # Tags selection - JSON body field is a string; falls back to "ALL".
        tags_raw = request.form.get("tags", "")
        if tags_raw and tags_raw != "ALL":
            allowed = [t.strip().upper() for t in tags_raw.split(",") if t.strip()]
            allowed = [t for t in allowed if t in VALID_TAGS]
            if not allowed:
                return jsonify({"error": "no valid tags supplied"}), 400
        else:
            allowed = sorted(VALID_TAGS)

        ep_id = request.form.get("endpoint_id")
        endpoint = endpoints_mod.get(ep_id) if ep_id else None

        # Operator-supplied custom terms: one per line, optional "TAG: " prefix
        # (default PERSON). Guaranteed catches on top of LLM detection.
        custom_terms: list[tuple[str, str]] = []
        for line in (request.form.get("custom_terms") or "").splitlines():
            s = line.strip()
            if not s:
                continue
            head, sep, rest = s.partition(":")
            if sep and head.strip().upper() in VALID_TAGS and rest.strip():
                custom_terms.append((head.strip().upper(), rest.strip()))
            else:
                custom_terms.append(("PERSON", s))

        # Random name on disk: the original can name a person or a case.
        upload_path = UPLOADS_DIR / f"{secrets.token_hex(16)}.{suffix}"
        f.save(upload_path)
        upload_path.chmod(0o600)
        # Read the size now: the worker may finish (or fail and delete the
        # upload) before this request builds its response.
        upload_size = upload_path.stat().st_size
        log.info("upload received: size=%d type=%s", upload_size, suffix)

        sess = pipeline.new_session(upload_path, safe, allowed, endpoint=endpoint,
                                    custom_terms=custom_terms)

        # Run extract + detect in a worker so the HTTP call returns immediately.
        threading.Thread(
            target=pipeline.run_extract_and_detect, args=(sess,), daemon=True,
        ).start()

        return jsonify({
            "session_id": sess.id,
            "filename": safe,
            "suffix": suffix,
            "output_ext": OUTPUT_NOTES[suffix][0],
            "output_note": OUTPUT_NOTES[suffix][1],
            "size": upload_size,
        })

    @app.get("/api/anonymize/<sid>/status")
    def anon_status(sid: str):
        sess = pipeline.get_session(sid)
        if not sess:
            return jsonify({"error": "session not found"}), 404
        body = {
            "session_id": sess.id,
            "detection_complete": sess.detection_complete,
            "progress": sess.detection_progress,
            "stage": sess.stage,
            # A Family Graph plan in flight (a large roster: a minute or two).
            "community_busy": sess.fg_busy,
            "community_rows": sess.fg_rows if sess.fg_busy else 0,
            "error": sess.error,
        }
        if sess.detection_complete and sess.registry is not None:
            body["preview"] = _preview_payload(sess)
        return jsonify(body)

    @app.post("/api/anonymize/<sid>/confirm")
    def anon_confirm(sid: str):
        sess = pipeline.get_session(sid)
        if not sess:
            return jsonify({"error": "session not found"}), 404
        if not sess.detection_complete:
            return jsonify({"error": "detection not complete"}), 409
        # One confirm at a time: the Family Graph commit can take minutes, and
        # a second click (or a browser that gave up and retried) must never
        # start a second commit or a second scrub.
        if not sess.lock.acquire(blocking=False):
            return jsonify({"error": "Family Graph is still working on this file - wait for it to finish",
                            "community": _cview(sess)}), 409
        try:
            if pipeline.get_session(sid) is not sess:
                return jsonify({"error": "this file was cancelled"}), 410
            pipeline.touch(sess)
            return _confirm_locked(sess)
        finally:
            sess.lock.release()

    def _confirm_locked(sess):
        sid = sess.id
        if sess.scrub_started or sess.scrub_steps or sess.verify_result is not None:
            return jsonify({"error": "already confirmed"}), 409
        payload = request.get_json(silent=True) or {}
        deselected = [d for d in (payload.get("deselected") or []) if isinstance(d, str)]
        types = [t for t in (payload.get("deselected_types") or [])
                 if isinstance(t, str) and t in VALID_TAGS]

        # Community identifiers: every review item decided, then Family Graph
        # writes them - BEFORE anything is scrubbed, so the file carries ids
        # that exist. Nothing degrades silently: if Family Graph is down or
        # too slow the operator must retry or choose to continue without
        # community ids, and nothing is scrubbed until one of those happens.
        state = sess.community
        if state is not None and state.status == "commit_unknown":
            # A commit may already be written. Only the same request may go
            # out again, so nothing that would change it is accepted.
            if "PERSON" in types or community_mod.kept_for(sess, state, deselected) != state.kept:
                return jsonify({"error": "A commit for this file may already be in Family Graph, so its choices "
                                         "are locked. Confirm with the same names kept as before, or cancel the file.",
                                "community": _cview(sess, own_lock=True)}), 409
        if state is not None and state.status in ("ready", "error", "commit_unknown"):
            if "PERSON" in types and state.status != "commit_unknown":
                state.status, state.reason = "skipped", "names kept as original text"
                log.info("session %s community ids skipped: PERSON kept as original", sid)
            elif state.status == "error":
                return jsonify({"error": f"Family Graph unavailable: {state.error}. Retry, or continue without community ids.",
                                "community": _cview(sess, own_lock=True)}), 409
            else:
                if state.status == "ready":
                    # Names kept as original text get no community id.
                    state.kept = community_mod.kept_for(sess, state, deselected)
                    if state.kept:
                        log.info("session %s community ids skipped for kept names: %d", sid, len(state.kept))
                open_items = community_mod.pending(state)
                if open_items:
                    return jsonify({"error": f"{len(open_items)} person/household decision(s) still needed",
                                    "community": _cview(sess, own_lock=True)}), 409
                if payload.get("approve_family_graph_write") is not True:
                    # Matching is a dry run. Writing people and households is a
                    # separate yes, on every file and on every resend (SEC-08).
                    return jsonify({"error": "This writes people and households to Family Graph. "
                                             "Approve the write, or continue without community ids.",
                                    "code": "write_approval_needed",
                                    "community": _cview(sess, own_lock=True)}), 409
                try:
                    ok = community_mod.commit_for_session(sess)
                except familygraph.FamilyGraphError as exc:
                    # commit_for_session logged it. State is "ready" after a
                    # clean refusal, "commit_unknown" when it may be written.
                    msg = state.commit_error or str(exc)
                    if not msg.startswith("Family Graph"):
                        msg = f"Family Graph: {msg}"
                    return jsonify({"error": msg,
                                    "community": _cview(sess, own_lock=True)}), (504 if exc.timed_out else 502)
                if not ok:
                    return jsonify({"error": "Family Graph found new items that need a decision",
                                    "community": _cview(sess, own_lock=True)}), 409
        if pipeline.get_session(sid) is not sess:
            # Cancelled while Family Graph was writing: its upload is gone and
            # nothing may be written for it.
            log.warning("session %s confirm dropped: cancelled during the Family Graph commit", sid)
            return jsonify({"error": "this file was cancelled"}), 410
        sess.scrub_started = True
        threading.Thread(
            target=pipeline.confirm_and_scrub, args=(sess, deselected, types), daemon=True,
        ).start()
        return jsonify({"session_id": sid, "started": True})

    @app.get("/api/anonymize/<sid>/results")
    def anon_results(sid: str):
        sess = pipeline.get_session(sid)
        if not sess:
            return jsonify({"error": "session not found"}), 404
        return jsonify({
            "session_id": sid,
            "scrub_started": sess.scrub_started,
            "community_busy": _busy(sess),
            "scrub_steps": sess.scrub_steps,
            "verify_result": sess.verify_result,
            "findings": sess.findings,
            "reasons": pipeline.REASONS,
            "dispositions": sess.dispositions,
            "coverage": sess.coverage,
            "formula_warnings": sess.formula_warnings,
            "output_filename": sess.output_path.name if sess.output_path else None,
            "key_filename": sess.key_path.name if sess.key_path else None,
            "counts": sess.registry.counts_per_type() if sess.registry else sess.counts,
            "totals": {
                "entities": sess.registry.total_entities(),
                "replacements": sess.registry.total_replacements(),
            } if sess.registry else (sess.totals or {"entities": 0, "replacements": 0}),
            "community": _community_results(sess),
            "error": sess.error,
        })

    @app.post("/api/anonymize/<sid>/resolve")
    def anon_resolve(sid: str):
        """Answer findings, then write and check the file again."""
        sess = pipeline.get_session(sid)
        if not sess:
            return jsonify({"error": "session not found"}), 404
        items = (request.get_json(silent=True) or {}).get("items")
        if not isinstance(items, list) or not items:
            return jsonify({"error": "nothing to answer"}), 400
        with sess.lock:
            if not sess.findings:
                return jsonify({"error": "there is nothing to answer for this file"}), 409
            try:
                pipeline.resolve_findings(sess, items)
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            pipeline.touch(sess)
            sess.verify_result = None
            sess.scrub_steps, sess.findings = [], []
        threading.Thread(target=pipeline.rescrub, args=(sess,), daemon=True).start()
        return jsonify({"session_id": sid, "started": True})

    # -----------------------------------------------------------------------
    # Community identifiers (Family Graph) - review items for a session
    # -----------------------------------------------------------------------
    def _community_session(sid: str):
        sess = pipeline.get_session(sid)
        if not sess:
            return None, (jsonify({"error": "session not found"}), 404)
        if not sess.detection_complete:
            return None, (jsonify({"error": "detection not complete"}), 409)
        if sess.scrub_started or sess.scrub_steps or sess.verify_result is not None:
            return None, (jsonify({"error": "already confirmed"}), 409)
        if _busy(sess):
            return None, (jsonify({"error": "Family Graph is still working on this file - wait for it to finish",
                                   "community": _cview(sess)}), 409)
        return sess, None

    @app.get("/api/anonymize/<sid>/community")
    def community_view(sid: str):
        sess = pipeline.get_session(sid)
        if not sess:
            return jsonify({"error": "session not found"}), 404
        return jsonify(_cview(sess))

    @app.post("/api/anonymize/<sid>/community/decide")
    def community_decide(sid: str):
        sess, err = _community_session(sid)
        if err:
            return err
        state = sess.community
        pipeline.touch(sess)
        if state is not None and state.status == "commit_unknown":
            return jsonify({"error": "a commit for this file may already be in Family Graph - its choices are "
                                     "locked. Confirm again or cancel the file.", "community": _cview(sess)}), 409
        if state is None or state.status != "ready":
            return jsonify({"error": "no community review for this file"}), 409
        payload = request.get_json(silent=True) or {}
        try:
            community_mod.decide(state, str(payload.get("key") or ""), str(payload.get("action") or ""),
                                 payload.get("target") if isinstance(payload.get("target"), str) else None)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        log.info("session %s community decision recorded: action=%s pending=%d",
                 sid, payload.get("action"), len(community_mod.pending(state)))
        return jsonify({"pending": len(community_mod.pending(state)), "decisions": state.decisions})

    @app.post("/api/anonymize/<sid>/community/skip")
    def community_skip(sid: str):
        sess, err = _community_session(sid)
        if err:
            return err
        state = sess.community
        pipeline.touch(sess)
        if state is not None and state.status == "commit_unknown":
            return jsonify({"error": "a commit for this file may already be in Family Graph - confirm again "
                                     "or cancel the file", "community": _cview(sess)}), 409
        if state is None or state.status not in ("ready", "error", "skipped"):
            return jsonify({"error": "no community ids for this file"}), 409
        skip = bool((request.get_json(silent=True) or {}).get("skip", True))
        if skip:
            state.status, state.reason = "skipped", "operator chose to continue without community ids"
        elif state.plan:
            state.status, state.reason = "ready", ""
        else:
            return jsonify({"error": "nothing to resume - retry instead"}), 409
        log.info("session %s community ids %s by operator", sid, "skipped" if skip else "resumed")
        return jsonify(_cview(sess))

    @app.post("/api/anonymize/<sid>/community/retry")
    def community_retry(sid: str):
        sess, err = _community_session(sid)
        if err:
            return err
        pipeline.touch(sess)
        if sess.community is not None and sess.community.status == "commit_unknown":
            return jsonify({"error": "a commit for this file may already be in Family Graph - confirm again "
                                     "or cancel the file", "community": _cview(sess)}), 409
        if not sess.lock.acquire(blocking=False):
            return jsonify({"error": "Family Graph is still working on this file - wait for it to finish",
                            "community": _cview(sess)}), 409
        try:
            community_mod.retry(sess)
            # New guaranteed catches may have been registered - rebuild the preview.
            sess.preview = None
        finally:
            sess.lock.release()
        return jsonify(_cview(sess))

    # -----------------------------------------------------------------------
    # Family Graph connection
    # -----------------------------------------------------------------------
    @app.get("/api/familygraph")
    def fg_get():
        return jsonify(familygraph.redacted())

    @app.post("/api/familygraph")
    def fg_save():
        # JSON only: a form or text/plain body is what a cross-site page can
        # send without a preflight.
        if not request.is_json:
            return jsonify({"error": "send settings as application/json"}), 415
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "settings must be a JSON object"}), 400
        try:
            saved = familygraph.save(payload)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(saved)

    @app.delete("/api/familygraph")
    def fg_delete():
        familygraph.clear()
        return ("", 204)

    @app.post("/api/familygraph/test")
    def fg_test():
        return jsonify(familygraph.check())

    @app.get("/api/anonymize/<sid>/download/file")
    def anon_dl_file(sid: str):
        sess = pipeline.get_session(sid)
        if not sess:
            abort(404)
        try:
            data = pipeline.released_bytes(sess)
        except ReleaseBlocked as exc:
            return known_problem(exc)
        return send_file(io.BytesIO(data), as_attachment=True, download_name=sess.output_path.name)

    @app.get("/api/anonymize/<sid>/text")
    def anon_text(sid: str):
        """Return the scrubbed text for on-screen copy/paste.

        Verification gate applies here too - text is not released until
        the post-scrub verification pass succeeds (PRD 5.10).
        """
        sess = pipeline.get_session(sid)
        if not sess:
            abort(404)
        try:
            text = pipeline.anonymized_text(sess)
        except ReleaseBlocked as exc:
            return known_problem(exc)
        return jsonify({
            "text": text,
            "char_count": len(text),
            "filename": sess.output_path.name,
        })

    @app.post("/api/anonymize/<sid>/cancel")
    def anon_cancel(sid: str):
        pipeline.discard_session(sid)
        return jsonify({"discarded": sid})

    # -----------------------------------------------------------------------
    # Unanonymize
    # -----------------------------------------------------------------------
    def _private_upload(storage, suffix: str) -> Path:
        path = UPLOADS_DIR / f"{secrets.token_hex(16)}.{suffix}"
        storage.save(path)
        path.chmod(0o600)
        return path

    def _selected_keys(names, extra: Optional[tuple[str, dict]] = None, approve_multiple=False) -> KeyIndex:
        """Build the restore index from saved key names (+ an uploaded key)."""
        if isinstance(names, str):
            try:
                names = json.loads(names) if names.strip() else []
            except ValueError:
                raise ValueError("keys must be a JSON list of key file names")
        if not isinstance(names, list):
            raise ValueError("keys must be a list of key file names")
        pairs: list[tuple[str, dict]] = []
        for name in names:
            path = saved_key_path(name)
            if path is None:
                raise ValueError(f"key not found: {name}")
            pairs.append((path.name, load_key_file(path)))
        if extra is not None:
            pairs.append(extra)
        if not pairs:
            raise ValueError("select at least one key")
        if len(pairs) > 1 and not approve_multiple:
            # Least privilege: one file's names at a time, unless the operator
            # says this answer really draws on several files.
            raise ValueError(f"{len(pairs)} keys are selected. Confirm that this answer uses more than one "
                             "file, or select only the key it came from.")
        return build_index(pairs)

    @app.post("/api/unanonymize")
    def unanon():
        """Restore a file. Keys come from `keys` (JSON list of saved key
        names) and/or an uploaded `key` file."""
        if "file" not in request.files:
            return jsonify({"error": "need a file to restore"}), 400
        in_f = request.files["file"]
        if not in_f.filename:
            return jsonify({"error": "empty filename"}), 400
        safe_in = secure_filename(in_f.filename)
        suffix = Path(safe_in).suffix.lower().lstrip(".")
        if suffix not in SUPPORTED:
            return jsonify({"error": f"unsupported file type: .{suffix}"}), 400

        upload_path = _private_upload(in_f, suffix)
        key_path: Optional[Path] = None
        in_k = request.files.get("key")
        if in_k is not None and in_k.filename:
            key_path = _private_upload(in_k, "json")

        try:
            extra = None
            if key_path is not None:
                extra = ("uploaded key", read_external_key(key_path, request.form.get("passphrase", "")))
            index = _selected_keys(request.form.get("keys", ""), extra, request.form.get("approve_multiple") == "true")
            log.info("unanonymize start: type=%s keys=%d ids=%d",
                     suffix, len(index.key_names), index.size)
            result = unan.restore_file(upload_path, index, display_name=safe_in)
        except KeyConflictError as exc:
            log.error("unanonymize refused: key conflict")
            return jsonify({"error": str(exc)}), 409
        except ValueError as exc:
            log.error("unanonymize failed: %s", safe_error(exc))
            return jsonify({"error": _own_words(exc)}), 400
        except DocAnonError:
            raise
        except Exception as exc:
            log.exception("unanonymize failed: %s", type(exc).__name__)
            return jsonify({"error": safe_error(exc)}), 500
        finally:
            for tmp in (upload_path, key_path):
                try:
                    if tmp is not None and tmp.exists():
                        tmp.unlink()
                except OSError:
                    pass

        rid = secrets.token_hex(16)
        restored[rid] = (result.output_path, result.download_name)
        return jsonify({
            "output_filename": result.output_path.name,
            "download_name": result.download_name,
            "download_url": f"/api/unanonymize/download/{rid}",
            "report": result.report.as_dict(),
            "text": result.text,
        })

    @app.post("/api/unanonymize/text")
    def unanon_text():
        """Restore pasted text (an AI tool's answer). Nothing is written to disk."""
        payload = request.get_json(force=True, silent=True)
        if not isinstance(payload, dict):
            payload = {}
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            log.warning("text restore refused: empty input")
            return jsonify({"error": "paste some text to restore"}), 400
        try:
            index = _selected_keys(payload.get("keys") or [], approve_multiple=payload.get("approve_multiple") is True)
            restored, report = restore_text(text, index)
        except KeyConflictError as exc:
            log.error("text restore refused: key conflict")
            return jsonify({"error": str(exc)}), 409
        except ValueError as exc:
            log.warning("text restore refused: %s", safe_error(exc))
            return jsonify({"error": _own_words(exc)}), 400
        return jsonify({"text": restored, "report": report.as_dict()})

    @app.get("/api/unanonymize/download/<rid>")
    def unanon_download(rid: str):
        # An id this process handed out, never a file name.
        path, name = restored.get(rid, (None, ""))
        if path is None or path.parent != RESTORED_DIR or not path.is_file():
            abort(404)
        return send_file(path, as_attachment=True, download_name=name)

    # -----------------------------------------------------------------------
    # Keys + log tail
    # -----------------------------------------------------------------------
    @app.get("/api/keys")
    def keys_index():
        if vaultkeeper.status()["locked"]:
            return jsonify({"keys": [], "locked": True, "plaintext_backups": len(plaintext_backups())})
        return jsonify({"keys": list_recent(), "plaintext_backups": len(plaintext_backups())})

    @app.post("/api/keys/export")
    def keys_export():
        p = request.get_json(silent=True) or {}
        try:
            raw = export_key_file(str(p.get("name") or ""), str(p.get("passphrase") or ""))
        except ValueError as exc:
            return jsonify({"error": _own_words(exc)}), 400
        return send_file(io.BytesIO(raw), as_attachment=True, download_name="key-export.docanon.json",
                         mimetype="application/json")

    @app.post("/api/keys/migrate")
    def keys_migrate():
        if (request.get_json(silent=True) or {}).get("consent") is not True:
            return jsonify({"error": "say yes to encrypting the old keys first"}), 400
        return jsonify(migrate(True))

    @app.post("/api/keys/delete-plaintext")
    def keys_delete_plaintext():
        if (request.get_json(silent=True) or {}).get("confirm") is not True:
            return jsonify({"error": "confirm that the originals may be deleted"}), 400
        return jsonify({"deleted": delete_plaintext_backups(True)})

    @app.get("/api/vault")
    def vault_status():
        return jsonify(vaultkeeper.status())

    @app.post("/api/vault/unlock")
    def vault_unlock():
        vaultkeeper.unlock(str((request.get_json(silent=True) or {}).get("passphrase") or ""))
        return jsonify(vaultkeeper.status())

    @app.post("/api/vault/lock")
    def vault_lock():
        """Locks the vault and ends every browser session. The way back in is
        the launch link (and the passphrase, when one is set)."""
        vaultkeeper.lock()
        restored.clear()
        gate.close_all()
        return jsonify({"locked": True})

    @app.post("/api/keys/import")
    def keys_import():
        in_k = request.files.get("key")
        if in_k is None or not in_k.filename:
            return jsonify({"error": "no key file"}), 400
        tmp = _private_upload(in_k, "json")
        try:
            dest = import_key_file(tmp, passphrase=request.form.get("passphrase", ""))
        except (ValueError, OSError, VaultError) as exc:
            log.warning("key import refused: %s", type(exc).__name__)
            return jsonify({"error": f"not a valid key file: {_own_words(exc)}"}), 400
        finally:
            tmp.unlink(missing_ok=True)
        return jsonify({"imported": dest.name})

    @app.get("/api/log/tail")
    def log_tail():
        n = request.args.get("n", 100, type=int) or 100
        n = max(1, min(n, 500))
        if not LOG_FILE.exists():
            return jsonify({"lines": []})
        # Tail the file. For local logs this is fast enough.
        with LOG_FILE.open("r", encoding="utf-8", errors="replace") as f:
            tail = f.readlines()[-n:]
        return jsonify({"lines": [ln.rstrip("\n") for ln in tail]})

    return app


# Polls the open page makes by itself: they do not keep a session alive.
_BACKGROUND = {"/api/endpoints/health", "/api/health", "/api/log/tail"}


def _own_words(exc: BaseException) -> str:
    """ValueErrors raised in this app carry fixed sentences. A decoder error is
    also a ValueError and quotes its input, so only the exact type passes."""
    if isinstance(exc, DocAnonError) or type(exc) is ValueError:
        return str(exc)
    return "the file could not be read"


def _closed_page() -> str:
    return ("<!doctype html><meta charset=utf-8><title>Doc Anonymizer</title>"
            "<body style='font-family:ui-monospace,Menlo,monospace;background:#0a0a0a;color:#e8e8e8;padding:48px'>"
            "<p>This page is locked.</p><p>Open the link shown in the terminal where Doc Anonymizer was started. "
            "It changes every time the app starts.</p>")


_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _host_name(netloc: str) -> str:
    """The host name of a Host header or an origin's netloc, lower case."""
    try:
        return (urlparse("//" + (netloc or "")).hostname or "").lower()
    except ValueError:
        return ""


def _cross_site_reason(req) -> str:
    """Why a state-changing request looks cross-site, or "" when it doesn't.
    Origin (or Referer) must name exactly this app's scheme-less host:port;
    Sec-Fetch-Site must be same-origin (or none: typed by the user)."""
    own = (req.host or "").lower()
    origin = req.headers.get("Origin")
    if origin is not None:
        if origin.strip().lower() == "null":
            return "opaque origin"
        try:
            o = urlparse(origin.strip())
        except ValueError:
            return "bad origin"
        if o.scheme not in ("http", "https") or o.netloc.lower() != own:
            return "origin mismatch"
    else:
        referer = req.headers.get("Referer")
        if referer:
            try:
                r = urlparse(referer)
            except ValueError:
                return "bad referer"
            if r.netloc.lower() != own:
                return "referer mismatch"
    site = req.headers.get("Sec-Fetch-Site")
    if site and site.lower() not in ("same-origin", "none"):
        return f"sec-fetch-site {site.lower()}"
    return ""


def _community_results(sess) -> Optional[dict]:
    """The results-table summary, with people and households counted by
    what the commit did to them (not by Family Graph's verdict)."""
    out = community_mod.summary_for_results(sess.community)
    counts = community_mod.outcome_counts(sess.community)
    if out is not None and counts:
        out.update(counts)
    return out


def _busy(sess, own_lock: bool = False) -> str:
    """"plan" / "commit" while a Family Graph call runs; "working" while a
    confirm or retry holds the session (the moments either side of the call).
    `own_lock`: the caller holds the lock itself and is answering now."""
    if sess.fg_busy:
        return sess.fg_busy
    return "working" if (not own_lock and sess.lock.locked()) else ""


def _cview(sess, own_lock: bool = False) -> dict:
    """The community view for a session, with any in-flight Family Graph call."""
    return community_mod.view(sess.community, busy=_busy(sess, own_lock))


def _preview_payload(sess) -> dict:
    """Build the preview body for the UI - first 10,000 chars + spans.

    Built once and cached on the session: the UI polls status repeatedly and
    the registry does not change until confirm.
    """
    if sess.registry is None or sess.extract is None:
        return {}
    if sess.preview is not None:
        return sess.preview
    text = sess.extract.text
    truncated = False
    head = text
    if len(head) > 10_000:
        head = head[:10_000]
        truncated = True
    # Same single-pass engine the scrubber uses, so the preview shows exactly
    # what will be written (non-overlapping, longest match wins - M2).
    spans = [
        {"start": s0, "end": e0, "original": head[s0:e0], "placeholder": ph}
        for s0, e0, ph in LiteralReplacer(sess.registry.as_replacement_map()).find(head)
    ]
    sess.preview = {
        "text_head": head,
        "char_count": len(text),
        "truncated": truncated,
        "spans": spans,
        "counts": sess.registry.counts_per_type(),
        "entities": sess.registry.total_entities(),
        "replacements": sess.registry.total_replacements(),
        "kept_amounts": len(sess.registry.skipped_amounts),
        # Details come from /community (decisions change them; this is cached).
        "community": {"status": (sess.community.status if sess.community else "off")},
    }
    return sess.preview


def _log_startup() -> None:
    eps = endpoints_mod.list_endpoints()
    active = endpoints_mod.get_active() or {}
    gh_count = len(github_mgr.list_connections()) if DEV_GITHUB_EXPORT else 0
    fg = familygraph.redacted()
    log.info(
        "startup: port=%d endpoints=%d active=%s github_connections=%d familygraph=%s",
        PORT, len(eps), active.get("id"), gh_count,
        "connected" if fg["configured"] else "off",
    )
