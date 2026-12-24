"""Shared pytest fixtures.

Each test runs against an isolated temp ROOT so endpoints.json / github.json
/ uploads / output / keys don't leak between cases.
"""

from __future__ import annotations

import importlib
import sys
import threading
import time

import pytest


@pytest.fixture(autouse=True)
def isolated_root(tmp_path, monkeypatch):
    """Point the app at a fresh ROOT for every test."""
    monkeypatch.setenv("DOCANON_ROOT", str(tmp_path))
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    # Never touch the developer's own keychain from a test.
    monkeypatch.setenv("DOCANON_VAULT", "file")

    # Drop any cached app modules so they pick up the new env on reimport.
    for mod in list(sys.modules):
        if mod == "app" or mod.startswith("app."):
            del sys.modules[mod]

    # The desktop app only answers a browser that opened its launch link.
    # Clients made in tests have done that; tests of the gate itself use
    # `raw_client`.
    from flask import Flask
    real = Flask.test_client

    def opened(app, *a, **kw):
        c = real(app, *a, **kw)
        gate = app.extensions.get("docanon_gate")
        if gate is not None:
            cookie, csrf = gate.open_session()
            c.set_cookie("docanon_session", cookie)
            c.environ_base["HTTP_X_DOCANON_CSRF"] = csrf
        return c
    monkeypatch.setattr(Flask, "test_client", opened)
    monkeypatch.setattr(Flask, "raw_client", real, raising=False)

    yield tmp_path

    # Pipeline workers run in daemon threads. Let stragglers finish before the
    # next test tears down / reloads the app modules under them.
    main = threading.main_thread()
    deadline = time.monotonic() + 2.0
    for t in threading.enumerate():
        if t is not main and t.daemon and t.is_alive():
            t.join(timeout=max(0.0, deadline - time.monotonic()))
