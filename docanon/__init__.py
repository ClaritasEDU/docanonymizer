"""DocAnonymizer core library.

One processing core for three deployment modes: the desktop app (`app/`),
the standalone service (`docanon.service`), and embedding in a host program.
Importing this package has no side effects: no Flask, no network, no global
configuration, no files created. Everything is injected.
"""

__version__ = "2.0.0"
API_VERSION = "1.0"

_PUBLIC = {
    "Anonymizer": "anonymizer", "DocAnonError": "core.errors", "ReleaseBlocked": "core.errors", "NotFound": "core.errors",
    "NotAuthorized": "core.errors", "Conflict": "core.errors", "Cancelled": "core.errors", "VaultError": "core.errors",
    "Actor": "core.access", "Policy": "core.policy", "verify_release": "core.release", "Limits": "formats.limits",
    "MemoryStore": "security.store", "Store": "security.store", "SealedStore": "security.vault", "Vault": "security.vault",
    "StaticKey": "security.vault", "FileKey": "security.vault", "OllamaModel": "models", "OpenAIModel": "models",
    "SpacyNames": "core.detect", "FamilyGraphEvidence": "connectors.familygraph", "IsolatedReader": "workers.isolated", "RemoteReader": "workers.isolated",
}
__all__ = [*_PUBLIC, "API_VERSION", "__version__"]


def __getattr__(name):
    """Loaded on first use, so `import docanon` stays instant and clean."""
    if name in _PUBLIC:
        from importlib import import_module
        return getattr(import_module(f"{__name__}.{_PUBLIC[name]}"), name)
    raise AttributeError(name)
