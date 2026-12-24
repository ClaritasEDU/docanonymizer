"""The child side of an isolated parse. Reads one untrusted file and writes the
canonical document as JSON. It has no key, no store and no network."""

from __future__ import annotations

import json
import os
import sys


def main(argv: list[str]) -> int:
    src, dst, kind, opts = argv[0], argv[1], argv[2], json.loads(argv[3])
    from docanon.formats.limits import Limits
    lim = Limits(**opts["limits"])
    if os.name == "posix":
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_CPU, (lim.job_cpu_s, lim.job_cpu_s + 10))
        resource.setrlimit(resource.RLIMIT_FSIZE, (lim.max_expanded_bytes, lim.max_expanded_bytes))
        if sys.platform.startswith("linux"):
            resource.setrlimit(resource.RLIMIT_AS, (lim.job_memory_mb << 20, lim.job_memory_mb << 20))
    from docanon.core.errors import DocAnonError
    from docanon.formats.read import read

    def say(o) -> None:
        print(json.dumps(o), flush=True)
    try:
        doc = read(src, name=f"x.{kind}", limits=lim, ocr_lang=opts["ocr_lang"],
                   progress=lambda what, i, n: say({"p": [what, i, n]}))
        with open(dst, "w", encoding="utf-8") as f:
            json.dump(doc.to_dict(), f, ensure_ascii=False)
        say({"ok": True})
    except MemoryError:
        say({"error": "limit_exceeded", "message": "the file needs more memory than this installation allows"})
    except DocAnonError as exc:
        say({"error": exc.code, "message": str(exc)})
    except BaseException as exc:                          # noqa: BLE001 - the type only, never the text
        say({"error": "unreadable_document", "message": f"the file could not be read ({type(exc).__name__})"})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
