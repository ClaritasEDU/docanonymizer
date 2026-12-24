"""Envelope encryption for everything that can turn a token back into a person.

    record  --AES-256-GCM-->  body      key: a fresh 256-bit DEK per record
    DEK     --AES-256-GCM-->  wrap      key: the KEK of this installation

The header (format, version, kind, record id, owner) is authenticated with
both, so a record cannot be renamed, re-owned, or swapped for another. The KEK
never sits beside the data: see the `KeyProvider`s below. Uses the maintained
`cryptography` package; there is no home-made cryptography here.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import re
import secrets
from pathlib import Path
from typing import Optional, Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from ..core.errors import VaultError, VaultLocked, WrongKey
from .files import private_dir, write_private

FORMAT = "docanon-vault"
EXPORT_FORMAT = "docanon-export"
VERSION = 1
MAX_RECORD_BYTES = 256 * 1024 * 1024
MIN_PASSPHRASE = 12
_SCRYPT = {"n": 2 ** 16, "r": 8, "p": 1}
_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,128}")


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _unb64(s) -> bytes:
    if not isinstance(s, str):
        raise VaultError("not a valid encrypted record")
    try:
        return base64.b64decode(s, validate=True)
    except ValueError:
        raise VaultError("not a valid encrypted record") from None


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _derive(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(passphrase.encode("utf-8"))


# ---------------------------------------------------------------------------
# Where the KEK comes from
# ---------------------------------------------------------------------------

class KeyProvider(Protocol):
    name: str

    def key(self) -> bytes: ...          # raises VaultLocked when unavailable
    def lock(self) -> None: ...


class KeychainKey:
    """The operating system's keychain (macOS Keychain, Secret Service)."""
    name = "keychain"

    def __init__(self, account: str, service: str = "docanonymizer"):
        self.account, self.service = account, service

    @staticmethod
    def available() -> bool:
        try:
            import keyring
            from keyring.backends import fail
        except ImportError:
            return False
        kr = keyring.get_keyring()
        # Never a plaintext or null backend dressed up as a keychain.
        return not isinstance(kr, fail.Keyring) and getattr(kr, "priority", 0) >= 1 \
            and "plaintext" not in type(kr).__name__.lower()

    def key(self) -> bytes:
        import keyring
        try:
            have = keyring.get_password(self.service, self.account)
            if not have:
                have = _b64(secrets.token_bytes(32))
                keyring.set_password(self.service, self.account, have)
        except Exception:
            raise VaultLocked("the system keychain is locked or refused access") from None
        return _unb64(have)

    def lock(self) -> None:
        pass


class FileKey:
    """A 32-byte key in its own 0600 file: a mounted secret on a server, or the
    desktop fallback when there is no keychain. Protects backups and copies of
    the data folder, not against someone who can already read this account."""
    name = "file"

    def __init__(self, path: Path, create: bool = False):
        self.path, self.create = Path(path), create

    def key(self) -> bytes:
        if not self.path.exists():
            if not self.create:
                raise VaultLocked("the vault key file is missing")
            write_private(self.path, _b64(secrets.token_bytes(32)).encode())
        k = _unb64(self.path.read_text("ascii", errors="replace").strip())
        if len(k) != 32:
            raise VaultError("the vault key file is not a 256-bit key")
        return k

    def lock(self) -> None:
        pass


class PassphraseKey:
    """KEK derived from a passphrase (scrypt). Locked until `unlock()`."""
    name = "passphrase"

    def __init__(self, params_file: Path, passphrase: Optional[str] = None):
        self.params_file = Path(params_file)
        self._key: Optional[bytes] = None
        if passphrase:
            self.unlock(passphrase)

    @property
    def initialized(self) -> bool:
        return self.params_file.exists()

    def unlock(self, passphrase: str) -> None:
        if len(passphrase or "") < MIN_PASSPHRASE:
            raise VaultError(f"the passphrase must be at least {MIN_PASSPHRASE} characters")
        if not self.initialized:
            salt = secrets.token_bytes(16)
            key = _derive(passphrase, salt, **_SCRYPT)
            nonce = secrets.token_bytes(12)
            check = AESGCM(key).encrypt(nonce, b"docanon-vault-check", b"check")
            write_private(self.params_file, json.dumps(
                {"salt": _b64(salt), **_SCRYPT, "nonce": _b64(nonce), "check": _b64(check)}).encode())
            self._key = key
            return
        try:
            p = json.loads(self.params_file.read_text())
            key = _derive(passphrase, _unb64(p["salt"]), int(p["n"]), int(p["r"]), int(p["p"]))
            AESGCM(key).decrypt(_unb64(p["nonce"]), _unb64(p["check"]), b"check")
        except InvalidTag:
            raise WrongKey("wrong passphrase") from None
        except (KeyError, TypeError, ValueError):
            raise VaultError("the vault parameter file is damaged") from None
        self._key = key

    def key(self) -> bytes:
        if self._key is None:
            raise VaultLocked("the vault is locked - enter the passphrase")
        return self._key

    def lock(self) -> None:
        self._key = None


class StaticKey:
    """A key held by the host program (embedded mode) or a test."""
    name = "injected"

    def __init__(self, key: Optional[bytes] = None):
        self._key = secrets.token_bytes(32) if key is None else bytes(key)
        if len(self._key) != 32:
            raise ValueError("the key must be 32 bytes")

    def key(self) -> bytes:
        return self._key

    def lock(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------

def is_encrypted(obj) -> bool:
    return isinstance(obj, dict) and obj.get("format") in (FORMAT, EXPORT_FORMAT)


def _aad(header: dict) -> bytes:
    return json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _seal(kek: bytes, header: dict, body: bytes) -> dict:
    dek = AESGCM.generate_key(bit_length=256)
    aad = _aad(header)
    n1, n2 = secrets.token_bytes(12), secrets.token_bytes(12)
    return {**header,
            "wrap": {"nonce": _b64(n1), "ct": _b64(AESGCM(kek).encrypt(n1, dek, b"wrap" + aad))},
            "body": {"nonce": _b64(n2), "ct": _b64(AESGCM(dek).encrypt(n2, body, b"body" + aad))}}


def _open_dek(kek: bytes, env: dict) -> tuple[bytes, dict]:
    header = {k: v for k, v in env.items() if k not in ("wrap", "body")}
    try:
        w = env["wrap"]
        dek = AESGCM(kek).decrypt(_unb64(w["nonce"]), _unb64(w["ct"]), b"wrap" + _aad(header))
    except InvalidTag:
        raise WrongKey() from None
    except (KeyError, TypeError, ValueError):
        raise VaultError("not a valid encrypted record") from None
    return dek, header


def _open(kek: bytes, env: dict) -> bytes:
    dek, header = _open_dek(kek, env)
    try:
        b = env["body"]
        return AESGCM(dek).decrypt(_unb64(b["nonce"]), _unb64(b["ct"]), b"body" + _aad(header))
    except InvalidTag:
        raise WrongKey() from None
    except (KeyError, TypeError, ValueError):
        raise VaultError("not a valid encrypted record") from None


class Vault:
    def __init__(self, provider: KeyProvider):
        self.provider = provider

    def seal(self, kind: str, rec_id: str, payload, owner: str = "") -> dict:
        header = {"format": FORMAT, "v": VERSION, "kind": kind, "id": rec_id,
                  "owner": owner, "created_at": _now()}
        return _seal(self.provider.key(), header, json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def open(self, env: dict, kind: str, rec_id: Optional[str] = None, owner: Optional[str] = None):
        if not isinstance(env, dict) or env.get("format") != FORMAT or env.get("v") != VERSION:
            raise VaultError("not a record this version can open")
        if env.get("kind") != kind or (rec_id is not None and env.get("id") != rec_id) \
                or (owner is not None and env.get("owner") != owner):
            raise WrongKey("this record belongs to something else")
        return json.loads(_open(self.provider.key(), env))

    def rewrap(self, env: dict, new_provider: KeyProvider) -> dict:
        """Same record under a new KEK (key rotation). The body is untouched."""
        dek, header = _open_dek(self.provider.key(), env)
        _open(self.provider.key(), env)                   # refuse to carry damage forward
        n = secrets.token_bytes(12)
        return {**env, "wrap": {"nonce": _b64(n), "ct": _b64(
            AESGCM(new_provider.key()).encrypt(n, dek, b"wrap" + _aad(header)))}}

    def lock(self) -> None:
        self.provider.lock()


# ---------------------------------------------------------------------------
# Passphrase-encrypted exports: the only way a decoder leaves the vault
# ---------------------------------------------------------------------------

def export_sealed(payload, passphrase: str, kind: str) -> bytes:
    if len(passphrase or "") < MIN_PASSPHRASE:
        raise VaultError(f"the export passphrase must be at least {MIN_PASSPHRASE} characters")
    salt = secrets.token_bytes(16)
    header = {"format": EXPORT_FORMAT, "v": VERSION, "kind": kind, "created_at": _now(),
              "kdf": {"name": "scrypt", "salt": _b64(salt), **_SCRYPT}}
    kek = _derive(passphrase, salt, **_SCRYPT)
    return json.dumps(_seal(kek, header, json.dumps(payload, ensure_ascii=False).encode("utf-8"))).encode()


def import_sealed(raw: bytes, passphrase: str, kind: str):
    if len(raw) > MAX_RECORD_BYTES:
        raise VaultError("the export file is too large")
    try:
        env = json.loads(raw)
    except ValueError:
        raise VaultError("not an encrypted export") from None
    if not isinstance(env, dict) or env.get("format") != EXPORT_FORMAT or env.get("v") != VERSION \
            or env.get("kind") != kind:
        raise VaultError("not an encrypted export of this kind")
    kdf = env.get("kdf")
    # The parameters come from an untrusted file: bound them before spending
    # memory on them, and never accept weaker than what we write.
    try:
        n, r, p = int(kdf["n"]), int(kdf["r"]), int(kdf["p"])
        salt = _unb64(kdf["salt"])
    except (KeyError, TypeError, ValueError):
        raise VaultError("the export's key settings are invalid") from None
    if kdf.get("name") != "scrypt" or not (2 ** 15 <= n <= 2 ** 18) or n & (n - 1) or r != 8 or p != 1 \
            or len(salt) < 16:
        raise VaultError("the export's key settings are out of range")
    return json.loads(_open(_derive(passphrase or "", salt, n, r, p), env))


# ---------------------------------------------------------------------------
# A directory of sealed records
# ---------------------------------------------------------------------------

class SealedStore:
    """`<root>/<kind>/<id>.sealed`, one encrypted record per file."""

    def __init__(self, root: Path, vault: Vault):
        self.root, self.vault = Path(root), vault

    def _path(self, kind: str, rec_id: str) -> Path:
        if not (_ID_RE.fullmatch(kind) and _ID_RE.fullmatch(rec_id)) or rec_id.startswith("."):
            raise VaultError("invalid record id")
        return self.root / kind / f"{rec_id}.sealed"

    def put(self, kind: str, rec_id: str, payload, owner: str = "") -> None:
        env = self.vault.seal(kind, rec_id, payload, owner)
        write_private(self._path(kind, rec_id), json.dumps(env).encode())

    def get(self, kind: str, rec_id: str, owner: Optional[str] = None):
        p = self._path(kind, rec_id)
        try:
            env = json.loads(p.read_bytes())
        except FileNotFoundError:
            return None
        except ValueError:
            raise VaultError("the record is damaged") from None
        return self.vault.open(env, kind, rec_id, owner)

    def delete(self, kind: str, rec_id: str) -> bool:
        p = self._path(kind, rec_id)
        if not p.exists():
            return False
        p.unlink()
        return True

    def ids(self, kind: str) -> list[str]:
        d = self.root / kind
        return sorted(p.stem for p in d.glob("*.sealed")) if d.exists() else []

    def rotate(self, new_provider: KeyProvider) -> int:
        """Re-wrap every record. First every record is opened, so a damaged one
        stops the rotation with nothing changed. If the second pass is cut
        short, run it again with the same two keys: records that already use
        the new key are left as they are."""
        files = sorted(self.root.rglob("*.sealed"))
        for write in (False, True):
            for p in files:
                env = json.loads(p.read_bytes())
                try:
                    out = self.vault.rewrap(env, new_provider)
                except WrongKey:
                    _open(new_provider.key(), env)
                    continue
                if write:
                    write_private(p, json.dumps(out).encode())
        self.vault = Vault(new_provider)
        return len(files)


def default_provider(root: Path, env: Optional[dict] = None) -> KeyProvider:
    """Pick a key source from explicit configuration, never by guessing down:
      DOCANON_VAULT_KEY_FILE         a mounted 32-byte base64 secret (servers)
      DOCANON_VAULT=passphrase       unlock at launch
      otherwise                      the OS keychain, or - when there is none -
                                     a 0600 key file outside the data folders
    """
    env = os.environ if env is None else env
    private_dir(root)
    if env.get("DOCANON_VAULT_KEY_FILE"):
        return FileKey(Path(env["DOCANON_VAULT_KEY_FILE"]))
    mode = (env.get("DOCANON_VAULT") or "auto").lower()
    if mode == "passphrase":
        return PassphraseKey(root / "vault.params.json")
    if mode not in ("auto", "keychain", "file"):
        raise VaultError("DOCANON_VAULT must be auto, keychain, file or passphrase")
    marker = root / "vault.key"
    if mode == "keychain" or (mode == "auto" and not marker.exists() and KeychainKey.available()):
        return KeychainKey(account=str(root.resolve()))
    return FileKey(marker, create=True)
