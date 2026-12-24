"""Who may do what. Deny by default. Knowing an id proves nothing."""

from __future__ import annotations

from dataclasses import dataclass

from .errors import NotAuthorized, NotFound

ROLES = {
    "operator": {"create", "read", "review", "approve", "restore", "release", "export", "delete"},
    "reviewer": {"read", "review", "approve", "release"},
    "restorer": {"read", "restore", "release"},
    "service": {"release"},
    "administrator": {"list_meta", "purge"},
}


@dataclass(frozen=True)
class Actor:
    id: str
    roles: frozenset = frozenset({"operator"})

    def may(self, action: str) -> bool:
        return any(action in ROLES.get(r, ()) for r in self.roles)


LOCAL = Actor("local")


def require(actor: Actor, action: str, case: dict | None = None) -> None:
    """The role must allow the action, and the case must be the actor's own or
    explicitly granted for that action. Someone else's case is "not found"."""
    if case is not None and case["owner"] != actor.id:
        if action not in case.get("grants", {}).get(actor.id, []) and not (action == "purge" and actor.may("purge")):
            if any(case.get("grants", {}).get(actor.id, [])):
                raise NotAuthorized()
            raise NotFound()
    if not actor.may(action):
        raise NotAuthorized()
