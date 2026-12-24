"""Visible text of an RTF file, without LibreOffice. The desktop app reads RTF
as text only. Everything that is not body text (font tables, author, comments,
pictures, field codes, hidden text) is skipped as a whole group."""

from __future__ import annotations

import re

_TOKEN = re.compile(r"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-fA-F]{2})|\\([^a-zA-Z'])|([{}])|([\r\n]+)|([^\\{}\r\n]+)|(\\)")
# Groups that hold something other than the text on the page.
_SKIP = {"fonttbl", "colortbl", "stylesheet", "listtable", "listoverridetable", "revtbl", "rsidtbl", "generator", "info", "pict",
         "object", "objdata", "fldinst", "annotation", "atnid", "atnauthor", "atndate", "atnref", "atrfstart", "atrfend", "xmlnstbl",
         "themedata", "colorschememapping", "latentstyles", "datastore", "datafield", "bkmkstart", "bkmkend", "nonshppict", "pntext",
         "xe", "tc", "tcn", "userprops", "mmathPr", "filetbl", "template", "passwordhash", "deleted"}
_CHAR = {"par": "\n", "line": "\n", "sect": "\n", "page": "\n", "row": "\n", "cell": "\t", "tab": "\t", "emdash": "\u2014",
         "endash": "\u2013", "lquote": "\u2018", "rquote": "\u2019", "ldblquote": "\u201c", "rdblquote": "\u201d", "bullet": "\u2022",
         "emspace": " ", "enspace": " ", "nestcell": "\t", "nestrow": "\n"}
_CHARSETS = {128: "cp932", 129: "cp949", 134: "gbk", 136: "cp950", 161: "cp1253", 162: "cp1254", 163: "cp1258", 177: "cp1255",
             178: "cp1256", 186: "cp1257", 204: "cp1251", 222: "cp874", 238: "cp1250"}


def rtf_text(data: bytes) -> str:
    src = data.decode("latin-1")
    page = "cp1252"
    m = re.search(r"\\ansicpg(\d{3,5})", src[:2000])
    if m:
        page = "utf-8" if m[1] == "65001" else "cp" + m[1]
    fonts = {int(f): _CHARSETS[int(c)] for f, c in re.findall(r"\{\\f(\d+)[^{}]*?\\fcharset(\d+)", src) if int(c) in _CHARSETS}
    out: list[str] = []
    raw = bytearray()                       # \'xx bytes of one character set, decoded together
    stack: list[tuple] = []
    skip, hidden, uc, code = False, False, 1, page
    drop = 0                                # fallback characters after \u
    fresh = False                           # right after "{"

    def flush() -> None:
        if raw:
            try:
                out.append(raw.decode(code, "replace"))
            except LookupError:
                out.append(raw.decode("cp1252", "replace"))
            raw.clear()

    for t in _TOKEN.finditer(src):
        word, num, hx, sym, brace, eol, text, _ = t.groups()
        if brace == "{":
            flush()
            stack.append((skip, hidden, uc, code))
            fresh, drop = True, 0
            continue
        if brace == "}":
            flush()
            if stack:
                skip, hidden, uc, code = stack.pop()
            fresh, drop = False, 0
            continue
        if eol:
            continue
        first, fresh = fresh, False
        if sym == "*" and first:
            skip = True                     # a destination this reader does not know
            continue
        if word:
            n = int(num) if num else None
            if word in _SKIP:
                skip = True
            elif word == "bin" and n:
                skip = True                 # raw bytes follow; the rest of the group is not text
            elif word == "uc" and n is not None:
                uc = max(0, n)
            elif word in ("v", "deleted"):
                flush()
                hidden = n != 0
            elif word == "plain":
                flush()
                hidden, code = False, page
            elif word == "f" and n is not None:
                flush()
                code = fonts.get(n, page)
            elif word == "u" and n is not None:
                flush()
                if not (skip or hidden):
                    out.append(chr(n % 65536))
                drop = uc
                continue
            elif word in _CHAR and not (skip or hidden):
                flush()
                out.append(_CHAR[word])
            drop = 0
            continue
        if hx or sym:
            if drop:
                drop -= 1
                continue
            if skip or hidden:
                continue
            if hx:
                raw.append(int(hx, 16))
            else:
                flush()
                out.append({"~": " ", "_": "-", "-": "", "\n": "\n", "\r": "\n"}.get(sym, sym if sym in "\\{}" else ""))
            continue
        if text:
            cut = min(drop, len(text))
            drop -= cut
            if not (skip or hidden):
                flush()
                out.append(text[cut:].encode("latin-1").decode(code if code != "utf-8" else "utf-8", "replace") if not text.isascii() else text[cut:])
    flush()
    s = "".join(out).encode("utf-16", "surrogatepass").decode("utf-16", "replace")     # \u pairs for one emoji
    return re.sub(r"\n{3,}", "\n\n", s).strip()
