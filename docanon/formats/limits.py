"""Check a file before any parser sees it: real type, size, archive bombs."""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

from ..core.errors import LimitExceeded, UnreadableDocument, UnsupportedFormat


@dataclass(frozen=True)
class Limits:
    max_bytes: int = 50 * 1024 * 1024
    max_zip_entries: int = 5_000
    max_expanded_bytes: int = 512 * 1024 * 1024
    max_ratio: int = 200                 # one entry, once it is over 10 MB
    max_pages: int = 1_000
    max_cells: int = 2_000_000
    max_rows: int = 200_000
    max_columns: int = 1_024
    max_chars: int = 50_000_000
    max_image_pixels: int = 60_000_000
    convert_timeout_s: int = 120
    ocr_timeout_s: int = 120
    job_cpu_s: int = 900
    job_memory_mb: int = 4_096


_OOXML = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}
_ODF = {"odt": b"opendocument.text", "ods": b"opendocument.spreadsheet", "odp": b"opendocument.presentation"}
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_MAGIC = {"pdf": (b"%PDF-",), "png": (b"\x89PNG\r\n\x1a\n",), "jpg": (b"\xff\xd8\xff",),
          "tiff": (b"II*\x00", b"MM\x00*"), "rtf": (b"{\\rtf",)}
TEXT = {"txt", "md", "csv", "html"}
ALIASES = {"jpeg": "jpg", "tif": "tiff", "htm": "html", "markdown": "md"}
SUPPORTED = sorted(set(_OOXML) | set(_ODF) | set(_MAGIC) | TEXT | {"doc", "xls", "ppt"} | set(ALIASES))


def kind_of(name: str) -> str:
    s = Path(name).suffix.lower().lstrip(".")
    s = ALIASES.get(s, s)
    if s not in SUPPORTED:
        raise UnsupportedFormat("this file type is not supported")
    return s


def check_file(path: Path, kind: str, lim: Limits) -> None:
    """The bytes must be what the name claims, inside the limits."""
    size = path.stat().st_size
    if size == 0:
        raise UnreadableDocument("the file is empty")
    if size > lim.max_bytes:
        raise LimitExceeded(f"the file is over the {lim.max_bytes // (1024 * 1024)} MB limit")
    with path.open("rb") as f:
        head = f.read(4096)
    if kind in _OOXML or kind in _ODF:
        if head.startswith(_OLE):
            raise UnreadableDocument("the file is password-protected or an older format under a new name")
        _check_zip(path, kind, lim)
    elif kind in ("doc", "xls", "ppt"):
        if not head.startswith(_OLE):
            raise UnreadableDocument("the file is not what its name says it is")
    elif kind in _MAGIC:
        body = head.lstrip() if kind == "rtf" else head
        ok = any(m in head[:1024] for m in _MAGIC[kind]) if kind == "pdf" else body.startswith(_MAGIC[kind])
        if not ok:
            raise UnreadableDocument("the file is not what its name says it is")
    elif kind in TEXT:
        if head.startswith((b"PK\x03\x04", _OLE, b"%PDF-")) or _binary(head):
            raise UnreadableDocument("the file is not plain text")


def _binary(head: bytes) -> bool:
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return False                                     # UTF-16 text
    return b"\x00" in head


def _check_zip(path: Path, kind: str, lim: Limits) -> None:
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
            if len(infos) > lim.max_zip_entries:
                raise LimitExceeded("the file has too many internal parts")
            total, names = 0, set()
            for i in infos:
                if i.flag_bits & 0x1:
                    raise UnreadableDocument("the file is password-protected")
                if i.filename in names or i.filename.startswith(("/", "\\")) or ".." in re.split(r"[/\\]", i.filename):
                    raise UnreadableDocument("the file's internal structure is not valid")
                names.add(i.filename)
                total += i.file_size
                if total > lim.max_expanded_bytes or (
                        i.file_size > 10 * 1024 * 1024 and i.file_size > lim.max_ratio * max(1, i.compress_size)):
                    raise LimitExceeded("the file expands to more data than this installation allows")
            if kind in _OOXML:
                if _OOXML[kind] not in names:
                    raise UnreadableDocument("the file is not what its name says it is")
            elif _ODF[kind] not in z.read("mimetype")[:200]:
                raise UnreadableDocument("the file is not what its name says it is")
            for i in infos:
                # Office files never carry a DTD; one is only ever an attack.
                if i.filename.lower().endswith((".xml", ".rels", ".vml")):
                    head = z.open(i).read(8192)
                    if b"<!DOCTYPE" in head or b"<!ENTITY" in head or "<!DOCTYPE".encode("utf-16-le") in head \
                            or "<!DOCTYPE".encode("utf-16-be") in head:
                        raise UnreadableDocument("the file contains a document type declaration, which is refused")
    except (zipfile.BadZipFile, KeyError, NotImplementedError, EOFError, OSError):
        raise UnreadableDocument("the file is damaged") from None
