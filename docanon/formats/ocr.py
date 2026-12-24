"""Local OCR with the system Tesseract binary. No network, no Python wrapper."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from io import BytesIO

from ..core.errors import LimitExceeded, UnreadableDocument

MIN_WORD = 60.0          # below this a word is not trusted
MIN_PAGE = 75.0          # below this mean, the page needs a person


@dataclass
class OcrLine:
    text: str
    confidence: float
    box: tuple = (0, 0, 0, 0)          # left, top, right, bottom in pixels
    first_width: float = 0              # width of the first word


@dataclass
class OcrPage:
    lines: list[OcrLine] = field(default_factory=list)
    width: int = 0
    confidence: float = 0.0
    weak_words: int = 0
    words: int = 0

    @property
    def reliable(self) -> bool:
        return self.words > 0 and self.confidence >= MIN_PAGE and self.weak_words <= max(1, self.words // 10)


def available() -> bool:
    return shutil.which("tesseract") is not None


def languages() -> list[str]:
    if not available():
        return []
    p = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=20)
    return sorted(x for x in (p.stdout + p.stderr).split() if re.fullmatch(r"[a-z]{3}(?:_\w+)?", x) and x != "osd")


def ocr(image, lang: str = "eng", timeout: int = 120) -> OcrPage:
    """`image` is a PIL image."""
    if not available():
        raise UnreadableDocument("text recognition (Tesseract) is not installed", code="ocr_unavailable")
    if not re.fullmatch(r"[a-z]{3}(?:_[A-Za-z]+)?(?:\+[a-z]{3}(?:_[A-Za-z]+)?)*", lang):
        raise ValueError("invalid OCR language")
    buf = BytesIO()
    image.convert("L").save(buf, "PNG")
    env = {"PATH": os.environ.get("PATH", ""), "OMP_THREAD_LIMIT": "2", "LC_ALL": "C.UTF-8"}
    if os.environ.get("TESSDATA_PREFIX"):
        env["TESSDATA_PREFIX"] = os.environ["TESSDATA_PREFIX"]
    try:
        p = subprocess.run(["tesseract", "stdin", "stdout", "-l", lang, "--dpi", "300", "tsv"],
                           input=buf.getvalue(), capture_output=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise LimitExceeded("text recognition took too long") from None
    if p.returncode != 0:
        raise UnreadableDocument("text recognition failed on this image", code="ocr_failed")
    page = _parse(p.stdout.decode("utf-8", "replace"))
    page.width = image.width
    return page


def _parse(tsv: str) -> OcrPage:
    page = OcrPage()
    cur, words, confs, boxes = None, [], [], []
    all_conf: list[float] = []

    def flush():
        if words:
            page.lines.append(OcrLine(" ".join(words), sum(confs) / len(confs),
                                      (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes),
                                       max(b[3] for b in boxes)), boxes[0][2] - boxes[0][0]))

    for row in tsv.splitlines()[1:]:
        c = row.split("\t")
        if len(c) < 12 or c[0] != "5" or not c[11].strip():
            continue
        key, conf = (c[2], c[3], c[4]), float(c[10])
        if key != cur:
            flush()
            cur, words, confs, boxes = key, [], [], []
        words.append(c[11].strip())
        x, y, w, h = (int(v) for v in c[6:10])
        boxes.append((x, y, x + w, y + h))
        confs.append(conf)
        all_conf.append(conf)
    flush()
    page.words = len(all_conf)
    page.confidence = round(sum(all_conf) / len(all_conf), 1) if all_conf else 0.0
    page.weak_words = sum(1 for x in all_conf if x < MIN_WORD)
    return page
