"""The document workspace inside the desktop app: the same screens and /v1 API
as the service, for the one person at this computer. Sign-in, CSRF and the
vault are the desktop's own (authgate.py, vaultkeeper.py)."""

from __future__ import annotations

from flask import Flask, jsonify, request

from docanon import Anonymizer
from docanon.core.access import LOCAL
from docanon.formats.limits import Limits
from docanon.service.api import Api, problem
from docanon.service.app import register_workspace
from docanon.service.jobs import Jobs

from . import endpoints, vaultkeeper
from .authgate import COOKIE, HEADER
from .config import MAX_UPLOAD_BYTES
from .llm import llm_call
from .logging_setup import get_logger

log = get_logger("workspace")


class ActiveModel:
    """The endpoint chosen in the desktop app, looked up at every call."""

    @property
    def name(self) -> str:
        return (endpoints.get_active() or {}).get("model") or "local"

    def complete(self, prompt: str, schema=None) -> str:
        return llm_call(prompt, schema=schema)


class DesktopVault:
    """The desktop vault as a store; follows lock and unlock."""

    def __getattr__(self, name):
        return getattr(vaultkeeper.store(), name)


def register(app: Flask, gate) -> None:
    engine = Anonymizer(store=DesktopVault(), model=ActiveModel(), limits=Limits(max_bytes=MAX_UPLOAD_BYTES))
    api = Api(engine, Jobs(workers=1, max_waiting=20), lambda: LOCAL, mode="desktop")
    if not vaultkeeper.status()["locked"]:
        try:
            engine.recover()
            api.sweep()
        except Exception as exc:                       # a damaged vault must not stop the older screens
            log.error("workspace cases could not be checked: %s", type(exc).__name__)

    @app.get("/v1/session")
    def v1_session():
        if vaultkeeper.status()["locked"]:
            from docanon.core.errors import VaultLocked
            return problem(VaultLocked("the vault is locked - unlock it on the first page"))
        return jsonify({"user": "you", "roles": ["operator"], "csrf": gate.csrf(request.cookies.get(COOKIE)), "csrf_header": HEADER})

    app.register_blueprint(api.bp)
    register_workspace(app)
    app.extensions["docanon_workspace"] = api
