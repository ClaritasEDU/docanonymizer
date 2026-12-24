"""The standalone service (NVIDIA DGX Spark or any private server).

Runs as ONE process: case locks, sessions and jobs are in memory. Put a TLS
proxy in front; see docs/DEPLOY.md. All settings come from the environment,
secrets come from mounted files, and a missing required setting stops the
start instead of falling back to something weaker.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import secrets
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from flask import Flask, g, jsonify, redirect, request, send_from_directory

from ..anonymizer import Anonymizer
from ..core import errors as E
from ..core.access import Actor
from ..security.vault import FileKey, SealedStore, Vault
from .api import Api, problem
from .auth import Accounts, RateLimit
from .jobs import Jobs

log = logging.getLogger("docanon.service")
STATIC = Path(__file__).parent / "static"
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; form-action 'self'; "
       "base-uri 'none'; frame-ancestors 'none'")
_COOKIE = "docanon"


@dataclass
class Settings:
    data_dir: Path
    key_file: Path
    hosts: frozenset                                   # exact names the browser may use
    proxies: tuple = ()                                # networks the TLS proxy connects from
    bind: str = "127.0.0.1:8080"
    dev: bool = False                                  # loopback without TLS, for a synthetic trial
    parser_url: str = ""
    parser_secret_file: str = ""
    model_url: str = ""
    model_style: str = "ollama"
    model_name: str = ""
    model_ca_file: str = ""
    model_key_file: str = ""
    require_model: bool = True
    connectors_file: str = ""
    trusted_internal: frozenset = frozenset()          # "host:port" on the private container network that may use http
    ocr_lang: str = "eng"
    workers: int = 2
    max_waiting: int = 20
    log_file: str = ""

    @classmethod
    def from_env(cls, env=os.environ) -> "Settings":
        def need(k: str) -> str:
            v = env.get(k, "").strip()
            if not v:
                raise SystemExit(f"{k} is not set. See docs/DEPLOY.md.")
            return v
        many = lambda k: [x.strip() for x in env.get(k, "").split(",") if x.strip()]
        dev = env.get("DOCANON_DEV") == "1"
        s = cls(data_dir=Path(need("DOCANON_DATA_DIR")), key_file=Path(need("DOCANON_VAULT_KEY_FILE")),
                hosts=frozenset(x.lower() for x in many("DOCANON_ALLOWED_HOSTS")) or (frozenset({"localhost", "127.0.0.1"}) if dev else frozenset()),
                proxies=tuple(ipaddress.ip_network(x) for x in many("DOCANON_TRUSTED_PROXIES")), bind=env.get("DOCANON_BIND", "127.0.0.1:8080"),
                dev=dev, trusted_internal=frozenset(many("DOCANON_TRUSTED_INTERNAL")), require_model=env.get("DOCANON_REQUIRE_MODEL", "1") != "0",
                workers=int(env.get("DOCANON_WORKERS", "2")), max_waiting=int(env.get("DOCANON_MAX_WAITING", "20")),
                ocr_lang=env.get("DOCANON_OCR_LANG", "eng"), model_style=env.get("DOCANON_MODEL_STYLE", "ollama"),
                **{k: env.get("DOCANON_" + k.upper(), "") for k in ("parser_url", "parser_secret_file", "model_url", "model_name", "model_ca_file",
                                                                   "model_key_file", "connectors_file", "log_file")})
        s.check()
        return s

    def check(self) -> None:
        if not self.hosts or any("*" in h or "/" in h for h in self.hosts):
            raise SystemExit("DOCANON_ALLOWED_HOSTS must list exact host names. A wildcard is not accepted.")
        if self.dev and self.bind.rpartition(":")[0] not in ("127.0.0.1", "localhost", "::1", "[::1]"):
            raise SystemExit("DOCANON_DEV works on 127.0.0.1 only.")
        if not self.dev and not self.proxies:
            raise SystemExit("DOCANON_TRUSTED_PROXIES is not set. The service answers only through its TLS proxy.")
        if any(n.prefixlen == 0 for n in self.proxies):
            raise SystemExit("DOCANON_TRUSTED_PROXIES must name the proxy's own network, not every address.")
        if bool(self.parser_url) != bool(self.parser_secret_file):
            raise SystemExit("Set both DOCANON_PARSER_URL and DOCANON_PARSER_SECRET_FILE, or neither.")
        if self.model_style not in ("ollama", "openai"):
            raise SystemExit("DOCANON_MODEL_STYLE must be ollama or openai.")
        # The key must not travel with the data it protects.
        if self.data_dir.resolve() in self.key_file.resolve().parents:
            raise SystemExit("Keep the vault key outside DOCANON_DATA_DIR, so a copy of the data does not include it.")


def build_engine(s: Settings) -> Anonymizer:
    from ..formats.limits import Limits
    model = reader = None
    if s.model_url:
        from ..models import OllamaModel, OpenAIModel
        key = Path(s.model_key_file).read_text().strip() if s.model_key_file else ""
        model = (OllamaModel if s.model_style == "ollama" else OpenAIModel)(
            s.model_url, s.model_name, ca_file=s.model_ca_file or None, api_key=key, trusted_internal=s.trusted_internal)
    if s.parser_url:
        from ..workers.isolated import RemoteReader
        reader = RemoteReader(s.parser_url, Path(s.parser_secret_file).read_text().strip(), trusted_internal=s.trusted_internal)
    store = SealedStore(s.data_dir / "cases", Vault(FileKey(s.key_file)))
    return Anonymizer(store=store, model=model, reader=reader, require_model=s.require_model, ocr_lang=s.ocr_lang, limits=Limits())


def create_app(s: Settings, engine: Optional[Anonymizer] = None, *, sweep_every: int = 600) -> Flask:
    engine = engine or build_engine(s)
    engine.store.ids("case")
    engine.public_key()                                  # opens the vault: a wrong key stops the start
    accounts, jobs = Accounts(engine.store), Jobs(s.workers, s.max_waiting)
    app = Flask(__name__, static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=engine.limits.max_bytes + 4096, MAX_FORM_MEMORY_SIZE=1 << 20)
    cookie = _COOKIE if s.dev else "__Host-" + _COOKIE
    per_actor, per_peer = RateLimit(600, 60), RateLimit(1200, 60)

    def peer() -> str:
        """The browser's address, for rate limits only. Never identity."""
        r = request.remote_addr or ""
        if _from_proxy(r):
            last = request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
            try:
                return str(ipaddress.ip_address(last))
            except ValueError:
                pass
        return r

    def _from_proxy(addr: str) -> bool:
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            return False
        return any(ip in n for n in s.proxies)

    @app.before_request
    def gate():
        g.actor = g.session = None
        if request.path in ("/healthz", "/readyz") and request.method == "GET":
            return None                                  # say nothing but yes or no
        if not s.dev and not (_from_proxy(request.remote_addr or "") and request.headers.get("X-Forwarded-Proto") == "https"):
            return _no("forbidden", "use the https address of this service", 403)
        if re.sub(r":\d+$", "", request.host).lower() not in s.hosts:
            return _no("forbidden", "unknown host name", 403)
        try:
            per_peer.hit(peer())
            if request.headers.get("Authorization"):
                g.actor, g.how = accounts.bearer(request.headers["Authorization"]), "token"
            else:
                got = accounts.session(request.cookies.get(cookie))
                if got:
                    g.session, g.actor, g.how = got[0], got[1], "session"
            if g.actor:
                per_actor.hit(g.actor.id)
        except E.DocAnonError as exc:
            return problem(exc)
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("Origin")
            if (origin and origin != f"{'http' if s.dev else 'https'}://{request.host}") \
                    or request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
                return _no("forbidden", "cross-site request refused", 403)
            if g.session and not secrets.compare_digest(request.headers.get("X-CSRF", ""), g.session.csrf):
                return _no("csrf", "reload the page and try again", 403)
        # Say no from the headers, before a byte of a large body is parsed.
        if request.path == "/v1/session":
            if (request.content_length or 0) > 16 << 10:
                return _no("limit_exceeded", "the request is too large", 413)
        elif g.actor is None and request.method not in ("GET", "HEAD"):
            return _no("sign_in_required", "sign in first", 401)
        return None

    @app.after_request
    def headers(r):
        r.headers.setdefault("Cache-Control", "no-store")
        r.headers["Content-Security-Policy"] = CSP
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "no-referrer"
        r.headers["Cross-Origin-Opener-Policy"] = r.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        if not s.dev:
            r.headers["Strict-Transport-Security"] = "max-age=31536000"
        r.headers.pop("Server", None)
        return r

    @app.errorhandler(Exception)
    def failed(exc):
        return problem(exc)

    def _no(code: str, message: str, status: int):
        return jsonify({"error": {"code": code, "message": message}}), status

    def actor() -> Actor:
        if g.actor is None:
            raise E.NotAuthorized("sign in first", code="sign_in_required")
        return g.actor

    def admin() -> Actor:
        a = actor()
        if "administrator" not in a.roles:
            raise E.NotAuthorized()
        return a

    from ..connectors.handoff import Handoffs, load
    destinations = load(Path(s.connectors_file) if s.connectors_file else None)
    api = Api(engine, jobs, actor, handoffs=Handoffs(engine, destinations, s.trusted_internal), resolve_user=accounts.resolve_user,
              roles=lambda: sorted(actor().roles))
    route = api.route

    # ---- accounts and administration
    @app.post("/v1/session")
    def sign_in():
        from .api import check
        b = check({"user": (str, True, 80), "password": (str, True, 256)}, request.get_json(force=True, silent=True))
        sid, ses = accounts.sign_in(b["user"], b["password"], peer())
        accounts.sign_out(request.cookies.get(cookie))
        r = jsonify({"csrf": ses.csrf})
        r.set_cookie(cookie, sid, secure=not s.dev, httponly=True, samesite="Strict", path="/")
        return r

    @app.get("/v1/session")
    def who():
        if g.session is None:
            raise E.NotAuthorized("sign in first", code="sign_in_required")
        return jsonify({"user": g.session.user, "roles": sorted(g.actor.roles), "csrf": g.session.csrf})

    @app.delete("/v1/session")
    def sign_out():
        accounts.sign_out(request.cookies.get(cookie))
        r = jsonify({"signed_out": True})
        r.delete_cookie(cookie, path="/", secure=not s.dev, httponly=True, samesite="Strict")
        return r

    @route("GET", "/admin/users", "Accounts", roles="administrator")
    def _users(a):
        admin()
        return {"users": accounts.users()}

    @route("POST", "/admin/users", "Add an account", {"name": (str, True, 40), "password": (str, True, 256), "roles": (list, True, 5)}, roles="administrator")
    def _add_user(a, b):
        admin()
        accounts.add_user(b["name"], b["password"], b["roles"])
        return {"added": True}, 201

    @route("POST", "/admin/users/{name}", "Change an account. It is signed out everywhere",
           {"password": (str, False, 256), "roles": (list, False, 5), "disabled": (bool, False, 0)}, roles="administrator")
    def _change_user(a, b, name):
        admin()
        accounts.change_user(name, password=b.get("password"), roles=b.get("roles"), disabled=b.get("disabled"))
        return {"changed": True}

    @route("POST", "/session/password", "Change your own password", {"old": (str, True, 256), "new": (str, True, 256)})
    def _own_password(a, b):
        if g.session is None:
            raise E.NotAuthorized()
        accounts.sign_in(g.session.user, b["old"], peer())
        accounts.change_user(g.session.user, password=b["new"])
        return {"changed": True, "note": "Sign in again."}

    @route("GET", "/admin/tokens", "Service tokens, without their secrets", roles="administrator")
    def _tokens(a):
        admin()
        return {"tokens": accounts.tokens()}

    @route("POST", "/admin/tokens", "Make a service token. It is shown once", {"label": (str, True, 80), "days": (int, False, 365)}, roles="administrator")
    def _add_token(a, b):
        admin()
        return accounts.add_token(b["label"], b.get("days") or 90), 201

    @route("DELETE", "/admin/tokens/{tid}", "Revoke a service token", roles="administrator")
    def _revoke_token(a, tid):
        admin()
        accounts.revoke_token(tid)
        return {"revoked": True}

    @route("GET", "/admin/cases", "Every case by opaque id: size and expiry, no content", roles="administrator")
    def _all_cases(a):
        return {"cases": engine.list_meta(actor=admin())}

    @route("GET", "/admin/metrics", "Queue and timing numbers", roles="administrator")
    def _metrics(a):
        admin()
        import resource
        return {"jobs": jobs.metrics(), "memory_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
                "model": getattr(engine.model, "name", None)}

    @route("GET", "/openapi.json", "This description")
    def _openapi(a):
        from .api import openapi
        return openapi(api.routes)

    app.register_blueprint(api.bp)

    # ---- pages and probes
    @app.get("/healthz")
    def healthz():
        return "ok\n"

    @app.get("/readyz")
    def readyz():
        try:
            engine.store.ids("case")
            engine.store.get("system", "signing")
            for part in (engine.model, engine._reader):
                if hasattr(part, "ready") and not part.ready():
                    return "not ready\n", 503
        except Exception:
            return "not ready\n", 503
        return "ready\n"

    @app.get("/")
    def home():
        return redirect("/workspace")

    register_workspace(app)

    n = engine.recover()
    api.sweep()
    log.info("service ready dev=%s model=%s parser=%s destinations=%d interrupted=%d", s.dev, bool(engine.model), bool(s.parser_url), len(destinations), n)
    stop = threading.Event()

    def tick():
        while not stop.wait(sweep_every):
            try:
                api.sweep()
            except Exception as exc:
                from ..security.redact import safe_error
                log.error("cleanup failed: %s", safe_error(exc))
    threading.Thread(target=tick, daemon=True, name="docanon-sweep").start()
    app.extensions["docanon"] = {"engine": engine, "accounts": accounts, "jobs": jobs, "api": api, "stop": stop}
    return app


def register_workspace(app: Flask) -> None:
    @app.get("/workspace")
    def workspace():
        return send_from_directory(STATIC, "workspace.html", max_age=0)

    @app.get("/workspace/<name>")
    def workspace_file(name):
        if name not in ("workspace.js", "workspace.css"):
            raise E.NotFound()
        return send_from_directory(STATIC, name, max_age=0)


def main() -> None:
    from ..logs import setup
    s = Settings.from_env()
    os.umask(0o077)
    setup(Path(s.log_file) if s.log_file else None)
    app = create_app(s)
    if not app.extensions["docanon"]["accounts"].users():
        log.warning("no accounts yet - add the first administrator with: docanon service-user")
    from waitress import serve
    host, _, port = s.bind.rpartition(":")
    serve(app, host=host.strip("[]"), port=int(port), threads=16, ident=None, max_request_body_size=60 << 20, channel_timeout=300,
          clear_untrusted_proxy_headers=False)


if __name__ == "__main__":
    main()
