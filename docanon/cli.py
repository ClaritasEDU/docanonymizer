"""`docanon` - local operator and automation commands.

Prints ids, counts and places, never document text or a found value. A file is
released only by its digest, after its check came back clean.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import __version__
from .core.errors import DocAnonError


def _engine(a):
    from .anonymizer import Anonymizer
    from .models import OllamaModel, OpenAIModel
    from .security.vault import FileKey, SealedStore, Vault, default_provider
    root = Path(a.data).expanduser()
    provider = FileKey(Path(a.key_file)) if a.key_file else default_provider(root / "vault")
    model = None
    if a.model_url:
        model = (OllamaModel if a.model_style == "ollama" else OpenAIModel)(a.model_url, a.model, ca_file=a.model_ca)
    return Anonymizer(store=SealedStore(root / "cases", Vault(provider)), model=model, require_model=not a.no_model)


def _new_file(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)      # never over an existing file
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def _status(e, cid, did, r) -> bool:
    ready = r["state"] == "READY FOR APPROVED AI"
    print(f"{did}  {r['state']}")
    for i in r["issues"]:
        print(f"   {i['kind']} {i['type']} {i['loc']} {i['why']}".rstrip())
    print(f"   digest {r['digest']}")
    return ready


def cmd_sanitize(a) -> int:
    e = _engine(a)
    cid = a.case or e.create_case(a.profile)
    print(f"case {cid}")
    dids = []
    for f in a.files:
        p = Path(f)
        did = e.add_document(cid, p.read_bytes(), p.name)
        e.process(cid, did, p.read_bytes(), progress=lambda w, i, n: print(f"   {w} {i}/{n}", file=sys.stderr))
        dids.append(did)
    if a.leave_unknown:
        e.leave_unknown(cid)
    if a.coverage_checked:
        for d in dids:
            e.accept_coverage(cid, d)
    ok = all([_status(e, cid, d, e.build(cid, d, a.target)) for d in dids])
    print("Release each file with: docanon release CASE DOCUMENT --digest DIGEST --out FOLDER" if ok
          else "Not ready. Answer the open points in the workspace, or see docanon sanitize --help.")
    return 0 if ok else 3


def cmd_release(a) -> int:
    e = _engine(a)
    e.approve(a.case, a.document, a.digest)
    data, man = e.artifact(a.case, a.document)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    _new_file(out / man["filename"], data)
    _new_file(out / (man["filename"] + ".manifest.json"), json.dumps(man, indent=2).encode())
    print(out / man["filename"])
    return 0


def cmd_restore(a) -> int:
    e = _engine(a)
    p = Path(a.file)
    data, tg, rep = e.restore_file(a.case, p.read_bytes(), p.name, target=a.target)
    out = Path(a.out)
    _new_file(out, data)
    print(f"restored {rep.restored}, not resolved {len(rep.unresolved)}. The new file holds personal data.")
    return 0 if rep.complete else 4


def cmd_cases(a) -> int:
    for c in _engine(a).list_cases():
        print(f"{c['id']}  {c['profile']}  documents {len(c['documents'])}  expires {c['expires_at']}")
    return 0


def cmd_delete(a) -> int:
    _engine(a).delete_case(a.case)
    print("deleted; restoring files of this case is no longer possible")
    return 0


def cmd_receipt(a) -> int:
    print(json.dumps(_engine(a).receipt(a.case), indent=2))
    return 0


def cmd_verify(a) -> int:
    from .core.release import verify_release
    verify_release(json.loads(Path(a.manifest).read_text("utf-8")), Path(a.file).read_bytes(), a.public_key)
    print("these are the approved bytes, signed and not expired")
    return 0


def cmd_new_key(a) -> int:
    import base64
    import secrets
    _new_file(Path(a.path), base64.b64encode(secrets.token_bytes(32)))
    print("key written. Keep a copy apart from the data and its backups; without it nothing can be opened.")
    return 0


def _service_store(a):
    from .security.vault import FileKey, SealedStore, Vault
    return SealedStore(Path(a.service_data) / "cases", Vault(FileKey(Path(a.service_key))))


def cmd_service_user(a) -> int:
    from .service.auth import Accounts
    acc = Accounts(_service_store(a))
    pw = sys.stdin.readline().rstrip("\n") if a.password_stdin else getpass.getpass("New password (12 characters or more): ")
    if not a.password_stdin and pw != getpass.getpass("Again: "):
        raise DocAnonError("the two passwords differ")
    if a.reset:
        acc.change_user(a.name, password=pw)
    else:
        acc.add_user(a.name, pw, a.roles.split(","))
    print("done")
    return 0


def cmd_backup(a) -> int:
    from .backup import backup
    print(f"{backup(Path(a.service_data), Path(a.out))} records written")
    return 0


def cmd_restore_backup(a) -> int:
    from .backup import restore
    from .security.vault import FileKey
    print(f"{restore(Path(a.archive), Path(a.service_data), FileKey(Path(a.service_key)))} records restored and opened")
    return 0


def cmd_rotate_key(a) -> int:
    from .security.vault import FileKey
    n = _service_store(a).rotate(FileKey(Path(a.new_key)))
    print(f"{n} records now use the new key. Point the service at it before you start it again. Older backups still need the old key.")
    return 0


def cmd_doctor(a) -> int:
    from .formats.convert import available, no_network_prefix
    ok = True

    def line(good, what, note=""):
        print(f"[{'x' if good else '!'}] {what}{' - ' + note if note and not good else ''}")
    line(sys.version_info >= (3, 11), "Python 3.11 or newer")
    line(available(), "LibreOffice", "older Office formats and Word to PDF need it")
    t = shutil.which("tesseract")
    langs = subprocess.run([t, "--list-langs"], capture_output=True, text=True).stdout.splitlines()[1:] if t else []
    line(bool(t), "Tesseract OCR " + ",".join(langs), "scans cannot be read without it")
    line(bool(no_network_prefix()), "parser without a network interface", "this system does not allow it; use the container network policy")
    try:
        import keyring                                       # noqa: F401
        line(True, "keychain support")
    except ImportError:
        line(False, "keychain support", "the vault key is kept in a private file instead")
    if a.model_url:
        from .models import OllamaModel, OpenAIModel
        good = (OllamaModel if a.model_style == "ollama" else OpenAIModel)(a.model_url, a.model or "x", ca_file=a.model_ca).ready()
        line(good, "local model server", "it does not answer")
        ok = ok and good
    else:
        line(False, "local model server", "give --model-url to check it")
    free = shutil.disk_usage(Path(a.data).expanduser().parent if Path(a.data).expanduser().parent.exists() else Path.home()).free >> 30
    line(free >= 5, f"disk space ({free} GB free)", "at least 5 GB is better")
    return 0 if ok else 1


SAMPLE = """Student,Student ID,Parent Email,Grade,Score
Ava Example,00123,parent.one@example.com,4,91
Ava Example,00456,parent.two@example.com,6,78
Noah Sample,00789,parent.three@example.com,4,85
"""


def cmd_demo(a) -> int:
    """The whole round trip on made-up data, in memory."""
    from .anonymizer import Anonymizer
    e = Anonymizer(require_model=False)
    c = e.create_case("academic")
    d = e.run(c, SAMPLE.encode(), "sample.csv")
    e.leave_unknown(c)
    e.accept_coverage(c, d)                                 # the sample needs no model
    r = e.build(c, d)
    e.approve(c, d, r["digest"])
    data, _ = e.artifact(c, d)
    print("Made-up source\n\n" + SAMPLE + "\nWhat leaves\n\n" + data.decode("utf-8-sig"))
    text, rep = e.restore_text(c, data.decode("utf-8-sig"))
    print(f"Restored on this machine: {rep.restored} codes, {len(rep.unresolved)} not resolved\n\n{text}")
    return 0


def cmd_dev(a) -> int:
    """A throwaway service on this machine with one account. Made-up data only."""
    import base64
    import secrets
    from waitress import serve

    from .logs import setup
    from .service.app import Settings, create_app
    from .service.auth import Accounts
    setup()
    with tempfile.TemporaryDirectory(prefix="docanon-dev-") as td:
        key = Path(td) / "key"
        _new_file(key, base64.b64encode(secrets.token_bytes(32)))
        s = Settings(data_dir=Path(td) / "data", key_file=key, hosts=frozenset({"127.0.0.1", "localhost"}), dev=True, bind=f"127.0.0.1:{a.port}",
                     model_url=a.model_url or "", model_name=a.model or "", model_style=a.model_style, require_model=bool(a.model_url))
        s.check()
        app = create_app(s)
        pw = secrets.token_urlsafe(12)
        Accounts(app.extensions["docanon"]["engine"].store).add_user("demo", pw, ["operator", "administrator"])
        print(f"\n  http://127.0.0.1:{a.port}/workspace\n  user demo, password {pw}\n  Made-up data only. Everything is deleted when you stop it with Ctrl+C.\n", flush=True)
        serve(app, host="127.0.0.1", port=a.port, threads=8, ident=None)
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="docanon", description="Replace personal data in documents, check it, and restore it later. Local only.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    core = argparse.ArgumentParser(add_help=False)
    core.add_argument("--data", default="~/.docanon", help="encrypted case folder")
    core.add_argument("--key-file", default="", help="32-byte key file; default is the system keychain")
    core.add_argument("--model-url", default="", help="local model server, such as http://127.0.0.1:11434")
    core.add_argument("--model", default="", help="model name")
    core.add_argument("--model-style", choices=("ollama", "openai"), default="ollama")
    core.add_argument("--model-ca", default=None, help="CA file for a model server on the LAN")
    core.add_argument("--no-model", action="store_true", help="use rules only; every file then asks for a manual read")
    svc = argparse.ArgumentParser(add_help=False)
    svc.add_argument("--service-data", default=os.environ.get("DOCANON_DATA_DIR", ""))
    svc.add_argument("--service-key", default=os.environ.get("DOCANON_VAULT_KEY_FILE", ""))

    def add(name, fn, about, parents=()):
        s = sub.add_parser(name, help=about, description=about, parents=list(parents))
        s.set_defaults(fn=fn)
        return s
    s = add("sanitize", cmd_sanitize, "Read files into a case and check the sanitized version", [core])
    s.add_argument("files", nargs="+")
    s.add_argument("--profile", default="general")
    s.add_argument("--case", default="", help="add to an existing case, so codes match")
    s.add_argument("--target", default=None, help="output type")
    s.add_argument("--leave-unknown", action="store_true", help="leave every open identity question as separate, unidentified people")
    s.add_argument("--coverage-checked", action="store_true", help="I read the parts that could not be read reliably")
    s = add("release", cmd_release, "Approve one checked file by its digest and write it", [core])
    s.add_argument("case")
    s.add_argument("document")
    s.add_argument("--digest", required=True)
    s.add_argument("--out", required=True)
    s = add("restore", cmd_restore, "Put the originals back into a returned file", [core])
    s.add_argument("case")
    s.add_argument("file")
    s.add_argument("--out", required=True)
    s.add_argument("--target", default=None)
    add("cases", cmd_cases, "List cases", [core])
    add("delete", cmd_delete, "Delete a case and its mapping", [core]).add_argument("case")
    add("receipt", cmd_receipt, "Print the audit receipt of a case", [core]).add_argument("case")
    s = add("verify", cmd_verify, "Check a file against its signed manifest")
    s.add_argument("file")
    s.add_argument("manifest")
    s.add_argument("--public-key", required=True)
    add("doctor", cmd_doctor, "Check this machine", [core])
    add("demo", cmd_demo, "Show a round trip on made-up data")
    s = add("dev", cmd_dev, "Start a throwaway service on this machine", [core])
    s.add_argument("--port", type=int, default=8080)
    add("new-key", cmd_new_key, "Write a new vault key file").add_argument("path")
    s = add("service-user", cmd_service_user, "Add a service account, or reset its password", [svc])
    s.add_argument("name")
    s.add_argument("--roles", default="operator")
    s.add_argument("--reset", action="store_true")
    s.add_argument("--password-stdin", action="store_true")
    add("backup", cmd_backup, "Write an encrypted backup of the service data", [svc]).add_argument("out")
    add("restore-backup", cmd_restore_backup, "Restore a backup into an empty data folder", [svc]).add_argument("archive")
    add("rotate-key", cmd_rotate_key, "Move every record to a new key. Stop the service first", [svc]).add_argument("new_key")
    return p


def main(argv=None) -> int:
    a = parser().parse_args(argv)
    if hasattr(a, "service_data") and not a.service_data:
        print("give --service-data or set DOCANON_DATA_DIR", file=sys.stderr)
        return 2
    try:
        return a.fn(a)
    except DocAnonError as exc:
        print(f"{exc} ({exc.code})", file=sys.stderr)
    except FileExistsError:
        print("that output file already exists; nothing was overwritten", file=sys.stderr)
    except FileNotFoundError:
        print("a file was not found", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
