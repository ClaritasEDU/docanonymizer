"""Conservative normal forms, one per type. Used to decide that two strings
are the same VALUE. Never used to decide that two people are the same."""

from __future__ import annotations

import re
import unicodedata

ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"))
_LIKE = {**{ord(c): "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"},
         **{ord(c): "'" for c in "\u2018\u2019\u02bc\u00b4`"}, **{ord(c): '"' for c in "\u201c\u201d"}}
# Letters from other scripts drawn exactly like Latin ones.
_LIKE.update(dict(zip(map(ord, "аеорсухіјѕԁӏАВЕКМНОРСТУХІЈЅΑΒΕΖΗΙΚΜΝΟΡΤΥΧο"),
                      "aeopcyxijsdlABEKMHOPCTYXIJSABEZHIKMNOPTYXo")))


def fold(text: str) -> tuple[str, list[int]]:
    """Text as a reader sees it, plus the original index of every character:
    zero-width characters gone, full-width digits, odd spaces, dashes and
    look-alike letters mapped to plain ones."""
    if text.isascii():
        return text, list(range(len(text) + 1))
    out, ix = [], []
    script_latin = bool(re.search(r"[A-Za-z0-9]", text))
    for i, ch in enumerate(text):
        o = ord(ch)
        if o in ZERO_WIDTH:
            continue
        r = _LIKE.get(o)
        if r is not None and ch.isalpha() and not script_latin:
            r = None                               # genuinely Greek or Cyrillic text
        if r is None:
            r = " " if ch.isspace() and ch not in "\n\t" else unicodedata.normalize("NFKC", ch) if o > 0x7f else ch
            if len(r) != 1:
                r = ch if not r or len(r) > 3 else r
        for c in r:
            out.append(c)
            ix.append(i)
    ix.append(len(text))
    return "".join(out), ix


def squash(s: str) -> str:
    s = unicodedata.normalize("NFKC", fold(s)[0])
    return re.sub(r"\s+", " ", s).strip().casefold()


def unaccent(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if not unicodedata.combining(c))


_STREET = {"street": "st", "avenue": "ave", "av": "ave", "boulevard": "blvd", "drive": "dr", "lane": "ln", "road": "rd",
           "court": "ct", "place": "pl", "circle": "cir", "parkway": "pkwy", "terrace": "ter", "trail": "trl",
           "highway": "hwy", "apartment": "apt", "suite": "ste", "unit": "apt", "#": "apt", "north": "n",
           "south": "s", "east": "e", "west": "w"}
TITLES = {"mr", "mrs", "ms", "miss", "mx", "dr", "fr", "father", "sr", "sister", "br", "rev", "reverend", "deacon", "coach",
          "prof", "professor", "msgr", "hon", "sir", "madam", "señor", "señora", "sra"}
SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "phd", "md", "esq"}


def phone(s: str) -> str:
    ext = re.search(r"(?:x|ext\.?|extension)\s*(\d{1,6})\s*$", s, re.I)
    d = re.sub(r"\D", "", s[:ext.start()] if ext else s)
    if s.strip().startswith("+") and not d.startswith("1"):
        d = "+" + d
    elif len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return d + (f"x{ext.group(1)}" if ext else "")


def email(s: str) -> str:
    s = squash(s)
    s = s[7:] if s.startswith("mailto:") else s
    local, _, dom = s.partition("@")
    return f"{local}@{dom.rstrip('.')}"             # dots and +tags are kept: they can be different mailboxes


def address(s: str) -> str:
    words = re.sub(r"[.,]", " ", squash(s)).replace("#", " # ").split()
    return " ".join(_STREET.get(w, w) for w in words)


def name_parts(s: str) -> list[str]:
    s = squash(s).replace(".", " ")
    if s.count(",") == 1:
        a, b = (x.strip() for x in s.split(","))
        if b and b not in SUFFIXES:
            s = f"{b} {a}"
    w = [x.strip(",;:()\"'") for x in s.split()]
    w = [x for x in w if x]
    while len(w) > 1 and w[0] in TITLES:
        w = w[1:]
    while len(w) > 1 and w[-1] in SUFFIXES:
        w = w[:-1]
    return w


def name(s: str) -> str:
    return " ".join(unaccent(x) for x in name_parts(s))


def suffix(s: str) -> str:
    w = squash(s).replace(".", "").replace(",", " ").split()
    return w[-1] if len(w) > 1 and w[-1] in ("jr", "sr", "ii", "iii", "iv") else ""


def identifier(s: str) -> str:
    """Leading zeros matter: "00123" is not "123". So does a dash between
    digits, "1-23" is not "12-3", unless the number is long enough to have one
    usual grouping (an SSN, an account)."""
    t = re.sub(r"\s", "", squash(s))
    bare = re.sub(r"[-.]", "", t)
    if bare.isdigit() and len(bare) >= 9:
        return bare
    return re.sub(r"(?<=[^\W\d_])-|-(?=[^\W\d_])", "", t)


def date(s: str) -> str:
    t = squash(s)
    m = re.fullmatch(r"(\d{4})-(\d\d?)-(\d\d?)(?: 00:00(?::00)?)?", t)
    if m:
        return f"{m[1]}-{int(m[2]):02}-{int(m[3]):02}"
    m = re.fullmatch(r"(\d\d?)[/.-](\d\d?)[/.-](\d{4})", t)      # US order
    if m and int(m[1]) <= 12:
        return f"{m[3]}-{int(m[1]):02}-{int(m[2]):02}"
    return t


_BY_TYPE = {"PHONE": phone, "EMAIL": email, "ADDRESS": address, "PERSON": name, "DOB": date,
            "ID": identifier, "SID": identifier, "FINANCIAL": identifier, "SECRET": lambda s: s.strip()}


def normalize(tag: str, s: str) -> str:
    return _BY_TYPE.get(tag, squash)(s) or squash(s)
