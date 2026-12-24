"""Optional: ask a local Family Graph who two people with one name are.

Read only. It uses the roster *plan*, a dry run that writes nothing, and never
the commit. Only a match the directory made itself counts; a "maybe" is no
evidence. The answer is one more ID beside each mention: it can join or
separate people with the same name, and a contradiction still stops a merge.
When the server is off, slow or wrong, matching goes on without it.

    Anonymizer(evidence=FamilyGraphEvidence("http://127.0.0.1:3001", key))
"""

from __future__ import annotations

import hashlib
import re
from typing import Optional

from ..core import normalize as nz
from ..security.netguard import LocalHTTP

HEADERS = ["First Name", "Last Name", "Email", "Phone", "Date of Birth"]
_ID = re.compile(r"I[0-9A-F]{16}")
MAX_PEOPLE = 5000


class FamilyGraphEvidence:
    def __init__(self, url: str, api_key: str, *, ca_file: Optional[str] = None, timeout_s: int = 60):
        self._http, self._key, self._timeout = LocalHTTP(url, ca_file=ca_file), api_key, timeout_s

    def __call__(self, people: list[dict]) -> dict[str, str]:
        rows, ids = [], []
        for p in people[:MAX_PEOPLE]:
            w = nz.name_parts(p["name"])
            # A name alone proves nothing, so it is not even asked.
            if len(w) < 2 or not (p["birth_date"] or p["email"] or p["phone"]):
                continue
            rows.append([w[0], w[-1], (p["email"] or [""])[0], (p["phone"] or [""])[0], p["birth_date"]])
            ids.append(p["id"])
        if not rows:
            return {}
        r = self._http.request("POST", "/api/identity/roster/plan", timeout=(5, self._timeout), headers={"Authorization": f"Bearer {self._key}"},
                               json={"sheets": [{"headers": HEADERS, "rows": rows}]})
        if r.status_code != 200:
            raise RuntimeError(r.status_code)
        out = {}
        for sheet in r.json().get("sheets") or []:
            for row in sheet.get("rows") or []:
                i, ps = row.get("index"), row.get("persons") or []
                if isinstance(i, int) and 0 <= i < len(ids) and len(ps) == 1 and ps[0].get("action") == "matched" and not ps[0].get("review_reasons"):
                    cid = (ps[0].get("matched") or {}).get("community_id")
                    if isinstance(cid, str) and _ID.fullmatch(cid):
                        out[ids[i]] = hashlib.sha256(cid.encode()).hexdigest()[:32]       # the permanent id itself is not kept
        return out
