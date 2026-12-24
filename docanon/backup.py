"""Encrypted backup and recovery of a service data folder.

The records are already sealed, so the archive holds no readable content. The
key is NOT inside: keep it somewhere else, or the backup cannot be opened, and
never beside the backup. Restoring opens every record with the key before
anything is put in place.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import shutil
import tarfile
from pathlib import Path

from .core.errors import Conflict, DocAnonError
from .core.release import iso, now
from .security.vault import SealedStore, Vault

log = logging.getLogger("docanon.backup")
_MEMBER = re.compile(r"cases/[a-z]{1,20}/[\w-]{1,80}\.sealed")


def backup(data_dir: Path, out: Path) -> int:
    root = Path(data_dir) / "cases"
    if out.exists():
        raise Conflict("that backup file already exists")
    part = out.with_name(out.name + ".part")
    sums = {}
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f, tarfile.open(fileobj=f, mode="w") as t:
        for p in sorted(root.rglob("*.sealed")):
            try:
                b = p.read_bytes()
            except FileNotFoundError:
                continue                                    # deleted while we were reading
            name = p.relative_to(data_dir).as_posix()
            sums[name] = hashlib.sha256(b).hexdigest()
            _add(t, name, b)
        _add(t, "index.json", json.dumps({"schema": "docanon-backup/1", "created_at": iso(now()), "files": sums}).encode())
    os.replace(part, out)
    log.info("backup written records=%d", len(sums))
    return len(sums)


def _add(t: tarfile.TarFile, name: str, b: bytes) -> None:
    i = tarfile.TarInfo(name)
    i.size, i.mode = len(b), 0o600
    t.addfile(i, io.BytesIO(b))


def restore(archive: Path, data_dir: Path, provider) -> int:
    """Into a new folder only. Nothing appears unless every record opens."""
    data_dir = Path(data_dir)
    if (data_dir / "cases").exists():
        raise Conflict("the data folder already has cases - restore into an empty one")
    tmp = data_dir / ".restoring"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, mode=0o700)
    try:
        files, index = {}, None
        with tarfile.open(archive, "r:") as t:
            for m in t:
                if m.name == "index.json" and m.isreg() and m.size < 50 << 20:
                    index = json.loads(t.extractfile(m).read())
                elif m.isreg() and _MEMBER.fullmatch(m.name) and m.name not in files:
                    b = t.extractfile(m).read()
                    files[m.name] = hashlib.sha256(b).hexdigest()
                    p = tmp / m.name
                    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    p.write_bytes(b)
                    p.chmod(0o600)
                else:
                    raise DocAnonError("the backup holds something that does not belong there", code="bad_backup")
        if not index or index.get("schema") != "docanon-backup/1" or index["files"] != files:
            raise DocAnonError("the backup is incomplete or was changed", code="bad_backup")
        store = SealedStore(tmp / "cases", Vault(provider))
        for n in files:
            _, kind, f = n.split("/")
            store.get(kind, f[:-7])                         # raises on a wrong key or a changed record
        if files:
            os.replace(tmp / "cases", data_dir / "cases")
        log.info("backup restored records=%d", len(files))
        return len(files)
    except (tarfile.TarError, ValueError, KeyError) as exc:
        raise DocAnonError("the backup file is damaged", code="bad_backup") from exc
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
