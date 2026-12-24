"""Token format. 128 random bits, never derived from the value: a hash of a
name or a phone number can be reversed by trying them all."""

from __future__ import annotations

import re
import secrets

TYPES = ["PERSON", "EMAIL", "PHONE", "ADDRESS", "ID", "ORG", "FINANCIAL", "DOB", "SID", "IP", "USERNAME",
         "GRADE", "MEDICAL", "IMMIGRATION", "DEMO", "RELIGION", "GENDER", "URL", "SECRET", "HOUSEHOLD", "SHEET"]
HEX = 32
TOKEN_RE = re.compile(rf"\[({'|'.join(TYPES)})_([0-9A-F]{{{HEX}}})\]")


def new_hex(taken=()) -> str:
    while True:
        h = secrets.token_hex(HEX // 2).upper()
        # A letter and a digit, never digits-E-digits: a spreadsheet must not
        # read one as a number.
        if h not in taken and re.search(r"[A-F]", h) and re.search(r"\d", h) and not re.fullmatch(r"\d+E\d+", h):
            return h


def make(tag: str, hx: str) -> str:
    return f"[{tag}_{hx}]"
