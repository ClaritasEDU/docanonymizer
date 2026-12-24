"""DocAnonymizer core library.

One processing core for three deployment modes: the desktop app (`app/`),
the standalone service (`docanon.service`), and embedding in a host program.
Importing this package has no side effects: no Flask, no network, no global
configuration, no files created. Everything is injected.
"""

__version__ = "2.0.0"
API_VERSION = "1.0"

from .core.errors import DocAnonError  # noqa: E402,F401
