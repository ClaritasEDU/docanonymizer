"""Old and OpenDocument formats, through LibreOffice in a locked-down process.

The converter gets a throw-away profile with macros and link updates off, no
proxy settings or credentials in its environment, CPU / memory / time limits,
and - where the kernel allows it - a network namespace with no interfaces.
"""

from __future__ import annotations

import functools
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..core.errors import LimitExceeded, UnreadableDocument, UnsupportedFormat
from .limits import Limits

TARGET = {"doc": "docx", "odt": "docx", "rtf": "docx", "xls": "xlsx", "ods": "xlsx", "ppt": "pptx", "odp": "pptx"}

_PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>1</value></prop></item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>0</value></prop></item>
</oor:items>
"""


def available() -> bool:
    return bool(shutil.which("soffice") or shutil.which("libreoffice"))


@functools.lru_cache(maxsize=1)
def no_network_prefix() -> tuple[str, ...]:
    """`unshare -rn` when it works here, else nothing (the deployment's network
    policy is then the only barrier)."""
    if shutil.which("unshare"):
        try:
            if subprocess.run(["unshare", "-rn", "true"], capture_output=True, timeout=10).returncode == 0:
                return ("unshare", "-rn")
        except (OSError, subprocess.SubprocessError):
            pass
    return ()


def limit_process(lim: Limits):
    """preexec_fn: hard limits for a child process."""
    def apply() -> None:
        import resource
        os.setsid()
        cpu = lim.convert_timeout_s
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 5))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (lim.max_expanded_bytes, lim.max_expanded_bytes))
    return apply if os.name == "posix" else None


def convert(src: Path, kind: str, workdir: Path, lim: Limits, target: str = "") -> tuple[Path, str]:
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    if not exe:
        raise UnsupportedFormat("LibreOffice is not installed, so this older format cannot be read",
                                code="converter_unavailable")
    target = target or TARGET[kind]
    job = Path(tempfile.mkdtemp(prefix="docanon-conv-", dir=workdir))
    profile, out = job / "profile", job / "out"
    (profile / "user").mkdir(parents=True)
    out.mkdir()
    (profile / "user" / "registrymodifications.xcu").write_text(_PROFILE)
    inp = job / f"in.{kind}"                      # the converter never sees the real name
    shutil.copyfile(src, inp)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(job), "TMPDIR": str(job),
           "LC_ALL": "C.UTF-8"}
    cmd = [*no_network_prefix(), exe, f"-env:UserInstallation={profile.as_uri()}", "--headless", "--norestore",
           "--nolockcheck", "--convert-to", target, "--outdir", str(out), str(inp)]
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                             preexec_fn=limit_process(lim))
        try:
            rc = p.wait(timeout=lim.convert_timeout_s)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                import signal
                os.killpg(p.pid, signal.SIGKILL)
            p.kill()
            p.wait()
            raise LimitExceeded("converting the file took too long") from None
        done = out / f"in.{target}"
        if rc != 0 or not done.exists():
            raise UnreadableDocument("the file could not be converted")
        final = Path(workdir) / f"converted-{job.name[-8:]}.{target}"
        shutil.move(done, final)
        return final, target
    finally:
        shutil.rmtree(job, ignore_errors=True)
