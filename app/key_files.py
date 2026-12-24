"""Key file save / load (PRD 5.7).

A key file turns identifiers back into people, so it is encrypted at rest
(SEC-01): AES-256-GCM, its own data key per file, wrapped by the vault key
that the system keychain holds. `*.key.json` keeps its name, but the content
is an encrypted envelope. Leaving this computer it is encrypted again under a
passphrase the operator chooses (`export_key_file`). Keys written by earlier
versions are plain JSON; they still restore, are flagged in the list, and are
converted only when the operator asks (`migrate`).

Inside the envelope:

Schema:
{
  "session_id":       "a3f9c1b2",
  "original_filename": "donor_list.xlsx",
  "created_at":       "2026-05-01T14:32:00Z",
  "id_format":        "hex12",
  "llm_endpoint":     "http://localhost:11434",
  "llm_api_style":    "ollama",
  "model_used":       "llama3.2",
  "pii_types_scrubbed": [...],
  "entity_registry":  {"3A4F9C2B1D0E": {"types": ["PERSON"], "values": {...},
                                        "linked_to": "<id>" (optional)}},
  "replacement_map":  {"Jane Smith": "[PERSON_3A4F9C2B1D0E]", ...},
  "sheet_titles":     {"ORG_B9442179E0EE": "Smith Family"}   (XLSX only, optional)

  Rosters with community identifiers (optional, 2026-09-28):
  "identity_registry": {"I3A4F9C2B1D0E7F21": {"kind": "person", "display": "Jane Smith",
                                               "family": "F9B0C11D2E3F4A5B6"},
                        "F9B0C11D2E3F4A5B6": {"kind": "family", "display": "Smith Family"}},
  "identity_cells":    [{"sheet": 0, "row": 4, "col": 1, "written": "[I3A4F...]",
                         "original": "Jane"}],
  "identity_columns":  [{"sheet": 0, "col": 11, "header_row": 0, "header": "FAMILY_ID"}],
  "community_source":  {"familygraph_host": "127.0.0.1", "import_runs": ["imp_..."], ...}
}

`id_format` is "hex12" for current keys (one unique 12-char ID per value).
Keys without it are v1.3 "legacy" keys (4-char IDs shared across an
entity's tags). Both restore; legacy IDs need their tag to match.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import secrets
from pathlib import Path
from typing import Optional

from docanon.core.errors import VaultError
from docanon.security.files import private_dir, write_private

from . import ids, vaultkeeper
from .config import KEYS_DIR
from .logging_setup import get_logger
from .mapper import EntityRegistry

log = get_logger("key")

ID_FORMAT = "hex12"


def new_session_id() -> str:
    return secrets.token_hex(16)  # 128 bits


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def save_key_file(
    session_id: str,
    original_filename: str,
    endpoint: dict,
    pii_types_scrubbed: list[str],
    registry: EntityRegistry,
    sheet_titles: Optional[dict[str, str]] = None,
    extra: Optional[dict] = None,
) -> Path:
    payload = {
        "session_id": session_id,
        "original_filename": original_filename,
        "created_at": _now_iso(),
        "id_format": ID_FORMAT,
        "llm_endpoint": endpoint.get("base_url", ""),
        "llm_api_style": endpoint.get("api_style", ""),
        "model_used": endpoint.get("model", ""),
        "pii_types_scrubbed": sorted(set(pii_types_scrubbed)),
        "entity_registry": registry.as_serializable(),
        "replacement_map": registry.as_replacement_map(),
    }
    if sheet_titles:
        # anonymized sheet title -> original (restore puts the exact title back)
        payload["sheet_titles"] = dict(sheet_titles)
    if extra:
        # Community identifiers (community.key_fields). Never in the ledger:
        # those ids belong to Family Graph, not to this app's id space.
        payload.update(extra)
    # Nothing about the document in the file name: it shows up in backups,
    # file pickers and logs. The original name is inside the envelope.
    path = KEYS_DIR / f"key_{session_id}.key.json"
    _write_sealed(path, payload)
    log.info("key file saved: %s ids=%d community_ids=%d", path.name, len(registry.entities),
             len((extra or {}).get("identity_registry") or {}))
    # The IDs are now released - make sure they are never issued again, even
    # if this key file is later moved out of /keys.
    ids.record_issued(ids.ids_in_key_payload(payload))
    return path


MAX_KEY_BYTES = 64 * 1024 * 1024


def _write_sealed(path: Path, payload: dict) -> None:
    env = vaultkeeper.vault().seal("key", path.name, payload)
    write_private(path, json.dumps(env).encode("utf-8"))


def is_plaintext(path: Path) -> bool:
    """A key from before encryption (or one that is not JSON at all)."""
    with path.open("rb") as f:
        return b'"docanon-vault"' not in f.read(4096)


def load_key_file(path: Path) -> dict:
    """The key's content. Raises ValueError for anything that is not a key,
    VaultError when it is locked, tampered with, or from another vault."""
    if path.stat().st_size > MAX_KEY_BYTES:
        raise ValueError("key file is too large")
    with path.open("r", encoding="utf-8") as f:
        payload = json.load(f)
    if vaultkeeper.is_encrypted(payload):
        payload = vaultkeeper.vault().open(payload, "key", path.name)
    return _validated(payload)


def _validated(payload) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("key file is not a JSON object")
    required = ("session_id", "original_filename", "replacement_map")
    for k in required:
        if k not in payload:
            raise ValueError(f"key file missing required field: {k}")
    if not isinstance(payload["replacement_map"], dict):
        raise ValueError("key file replacement_map is not an object")
    if len(payload["replacement_map"]) > 2_000_000 or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in payload["replacement_map"].items()):
        raise ValueError("key file replacement_map is not text to text")
    return payload


def export_key_file(name: str, passphrase: str) -> bytes:
    """The one way a key leaves this computer: sealed under a passphrase."""
    path = saved_key_path(name)
    if path is None:
        raise ValueError("key not found")
    raw = vaultkeeper.export_sealed(load_key_file(path), passphrase, "key")
    log.info("key exported under a passphrase: %s bytes=%d", path.name, len(raw))
    return raw


BACKUP_DIR = KEYS_DIR / "plaintext-backup"


def migrate(consent: bool) -> dict:
    """Encrypt keys written by earlier versions. Only on an explicit yes. The
    encrypted file is read back and compared before the original is moved to
    keys/plaintext-backup/; the original is never deleted here."""
    if consent is not True:
        raise ValueError("migration needs an explicit yes")
    done = failed = 0
    for p in sorted(KEYS_DIR.glob("*.key.json")):
        if not is_plaintext(p):
            continue
        try:
            payload = load_key_file(p)
            tmp = KEYS_DIR / f"key_{secrets.token_hex(16)}.key.json"
            _write_sealed(tmp, payload)
            if load_key_file(tmp) != payload:
                tmp.unlink()
                raise ValueError("read-back mismatch")
            private_dir(BACKUP_DIR)
            dest = BACKUP_DIR / p.name
            if dest.exists():
                dest = BACKUP_DIR / f"{secrets.token_hex(4)}_{p.name}"
            p.replace(dest)
            dest.chmod(0o600)
            done += 1
        except (OSError, ValueError, VaultError) as exc:
            failed += 1
            log.error("key not migrated: %s", type(exc).__name__)
    log.info("key migration: encrypted=%d failed=%d", done, failed)
    return {"encrypted": done, "failed": failed, "backup": len(plaintext_backups())}


def plaintext_backups() -> list[Path]:
    return sorted(BACKUP_DIR.glob("*.key.json")) if BACKUP_DIR.exists() else []


def delete_plaintext_backups(confirm: bool) -> int:
    """A separate yes, after the operator has tried the encrypted keys."""
    if confirm is not True:
        raise ValueError("deleting the originals needs an explicit yes")
    n = 0
    for p in plaintext_backups():
        p.unlink()
        n += 1
    log.info("plaintext key originals deleted: %d", n)
    return n


def saved_key_path(name: str) -> Optional[Path]:
    """Resolve a key name from the UI to a file directly inside /keys, or None.

    Any file name the picker lists is accepted (keys dragged in by hand may
    have spaces or parentheses) - but never a path: no separators, no dot
    prefix, and the resolved file must sit directly in /keys.
    """
    if (not isinstance(name, str) or not name.endswith(".key.json")
            or "/" in name or "\\" in name or "\x00" in name or name.startswith(".")):
        return None
    path = KEYS_DIR / name
    try:
        if path.resolve().parent != KEYS_DIR.resolve() or not path.is_file():
            return None
    except OSError:
        return None
    return path


def key_format(payload: dict) -> str:
    """'hex12' for current keys, 'legacy' for v1.3 4-char keys."""
    if payload.get("id_format") == ID_FORMAT:
        return ID_FORMAT
    return ID_FORMAT if ids.ids_in_key_payload(payload) else "legacy"


def list_recent(limit: int = 1000) -> list[dict]:
    """Directory listing for the unanonymize key picker, newest first."""
    items: list[dict] = []
    if not KEYS_DIR.exists():
        return items
    for p in sorted(KEYS_DIR.glob("*.key.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            stat = p.stat()
            payload = load_key_file(p)
        except (OSError, ValueError, VaultError):
            continue
        items.append({
            "name": p.name,
            "size": stat.st_size,
            "modified": _fmt_mtime(stat.st_mtime),
            "original_filename": str(payload.get("original_filename") or ""),
            "created_at": str(payload.get("created_at") or ""),
            "ids": len(payload.get("replacement_map") or {}),
            "format": key_format(payload),
            "encrypted": not is_plaintext(p),
        })
        if len(items) >= limit:
            break
    return items


def read_external_key(src: Path, passphrase: str = "") -> dict:
    """A key brought in from outside: a passphrase export, or a plain JSON key
    from an earlier version. Never another vault's envelope - that needs an
    export made where its key lives."""
    if src.stat().st_size > 2 * MAX_KEY_BYTES:
        raise ValueError("key file is too large")
    raw = src.read_bytes()
    try:
        env = json.loads(raw)
    except ValueError:
        raise ValueError("not a key file") from None
    if vaultkeeper.is_encrypted(env):
        if env.get("format") != "docanon-export":
            raise ValueError("this key is locked to another computer - export it there with a passphrase first")
        env = vaultkeeper.import_sealed(raw, passphrase, "key")
    return _validated(env)


def import_key_file(src: Path, original_name: str = "", passphrase: str = "") -> Path:
    """Bring a key into this vault so it can be selected for restores. It is
    validated, then stored encrypted under a new name."""
    payload = read_external_key(src, passphrase)
    dest = KEYS_DIR / f"key_{secrets.token_hex(16)}.key.json"
    _write_sealed(dest, payload)
    log.info("key file imported: %s ids=%d format=%s",
             dest.name, len(payload.get("replacement_map") or {}), key_format(payload))
    return dest


def _fmt_mtime(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
