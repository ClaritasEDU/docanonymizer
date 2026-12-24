"""The one class a host application needs.

    from docanon import Anonymizer, OllamaModel

    anon = Anonymizer(data_dir="/srv/myapp/docanon", key=KEY_32_BYTES,
                      model=OllamaModel("http://127.0.0.1:11434", "llama3.2"))
    case = anon.create_case("academic")
    doc  = anon.run(case, file_bytes, "roster.xlsx")
    for q in anon.review(case)["questions"]: ...        # a person decides
    check = anon.build(case, doc)                       # check["state"], check["issues"]
    anon.approve(case, doc, check["digest"])
    safe_bytes, manifest = anon.artifact(case, doc)     # raises unless approved
    text, report = anon.restore_text(case, ai_answer)

Everything in `STABLE` keeps its name and arguments within a major version.
Defaults: files are parsed in a separate locked-down process, a local model is
required, nothing is released without review, no network connection is opened
except to the model you pass in.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .core.engine import Engine
from .core.errors import DocAnonError
from .formats.limits import Limits
from .security.store import MemoryStore

STABLE = ("create_case", "list_cases", "case", "delete_case", "expire", "recover", "grant", "add_document", "process", "run",
          "cancel", "review", "decide", "leave_unknown", "mask", "accept", "accept_coverage", "build", "preview", "approve",
          "artifact", "revoke", "restore_text", "restore_file", "export_case", "import_case", "public_key", "receipt",
          "ask", "calculate", "tables")


class Anonymizer(Engine):
    def __init__(self, *, store=None, data_dir=None, key: Optional[bytes] = None, model=None, reader=None,
                 isolate: bool = True, require_model: bool = True, limits: Limits = Limits(), ocr_lang: str = "eng", **kw):
        """Storage, pick one:
             store     your own object with put / get / delete / ids. It gets
                       plain Python data: encrypt it, it holds the decoder.
             data_dir  an encrypted folder. `key` is 32 bytes you keep
                       elsewhere; without it the OS keychain (or a private key
                       file beside the data) is used.
             neither   memory only, gone when the process ends.
           isolate=False parses in this process: only for files you made
           yourself. See docs/INTEGRATION.md."""
        if store is not None and data_dir is not None:
            raise DocAnonError("pass store or data_dir, not both", code="invalid_request")
        if store is None and data_dir is not None:
            from .security.vault import SealedStore, StaticKey, Vault, default_provider
            root = Path(data_dir)
            provider = StaticKey(key) if key is not None else default_provider(root / "vault", {})
            store = SealedStore(root / "cases", Vault(provider))
        elif key is not None:
            raise DocAnonError("a key needs data_dir", code="invalid_request")
        if reader is None and isolate:
            from .workers.isolated import IsolatedReader
            reader = IsolatedReader(limits, ocr_lang)
        super().__init__(store or MemoryStore(), model=model, reader=reader, limits=limits, ocr_lang=ocr_lang,
                         require_model=require_model, **kw)
