"""What happens to each kind of value. A profile is a purpose, not a switch
that turns protection off: protected types can never be set to `keep`."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .tokens import TYPES

TOKEN, REMOVE, YEAR, KEEP = "token", "remove", "year", "keep"
ACTIONS = {TOKEN, REMOVE, YEAR, KEEP}
PROTECTED = {"PERSON", "EMAIL", "PHONE", "ADDRESS", "ID", "SID", "FINANCIAL", "DOB", "SECRET", "MEDICAL",
             "IMMIGRATION", "USERNAME", "HOUSEHOLD"}


@dataclass(frozen=True)
class Policy:
    name: str
    title: str
    actions: dict = field(default_factory=dict)      # type -> action; default is token
    local_only: bool = False                         # released files never leave the appliance
    retention_days: int = 30
    version: int = 1

    def __post_init__(self):
        for t, a in self.actions.items():
            if t not in TYPES or a not in ACTIONS:
                raise ValueError("unknown type or action in a policy")
            if a == KEEP and t in PROTECTED:
                raise ValueError(f"{t} is protected and cannot be kept by policy")
            if a == YEAR and t != "DOB":
                raise ValueError("only a birth date can be reduced to a year")

    def action(self, tag: str) -> str:
        return self.actions.get(tag, REMOVE if tag == "SECRET" else TOKEN)


PROFILES = {p.name: p for p in (
    Policy("general", "General document"),
    Policy("donor_finance", "Donor and finance", {"ORG": KEEP}),
    Policy("academic", "Student academic", {"GRADE": KEEP, "ORG": KEEP, "DOB": YEAR}),
    Policy("enrollment_iep", "School enrollment, health or IEP", {"DOB": YEAR}, local_only=True, retention_days=7),
    Policy("payroll_hr", "Payroll and HR", {"DOB": REMOVE, "GENDER": REMOVE, "DEMO": REMOVE}, local_only=True, retention_days=7),
    Policy("vendor", "Vendor and contract", {"ORG": KEEP}),
    Policy("correspondence", "Letters and email"),
)}


def coarsen_year(text: str) -> str:
    m = re.search(r"\b(19|20)\d{2}\b", text)
    return m.group(0) if m else "[DATE REMOVED]"
