"""The desktop app's vault: one per data folder. See docanon/security/vault.py.

Also holds the small settings the app needs around it: is it locked, and the
passphrase-encrypted export format for a single key file.
"""

from __future__ import annotations

import threading
from typing import Optional

from docanon.security.vault import (FileKey, KeychainKey, PassphraseKey, SealedStore, Vault, default_provider,
                                    export_sealed, import_sealed, is_encrypted)

from .config import VAULT_DIR
from .logging_setup import get_logger

log = get_logger("vault")
_lock = threading.Lock()
_vault: Optional[Vault] = None

__all__ = ["vault", "store", "status", "lock", "unlock", "export_sealed", "import_sealed", "is_encrypted"]


def vault() -> Vault:
    global _vault
    with _lock:
        if _vault is None:
            _vault = Vault(default_provider(VAULT_DIR))
            log.info("vault opened: key source=%s", _vault.provider.name)
            if isinstance(_vault.provider, FileKey):
                log.warning("no system keychain in use: the vault key is a private file. It protects copies and "
                            "backups of the data folders, not this account. Set DOCANON_VAULT=passphrase for more.")
        return _vault


def store() -> SealedStore:
    return SealedStore(VAULT_DIR / "cases", vault())


def status() -> dict:
    p = vault().provider
    locked = isinstance(p, PassphraseKey) and p._key is None
    return {"key_source": p.name, "locked": locked,
            "needs_setup": isinstance(p, PassphraseKey) and not p.initialized,
            "uses_keychain": isinstance(p, KeychainKey)}


def lock() -> None:
    vault().lock()
    log.info("vault locked")


def unlock(passphrase: str) -> None:
    p = vault().provider
    if isinstance(p, PassphraseKey):
        p.unlock(passphrase)
        log.info("vault unlocked")
