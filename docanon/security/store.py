"""An in-memory store for embedding and tests. `vault.SealedStore` is the
encrypted on-disk one. A host may supply its own with these four methods."""

from __future__ import annotations

import copy
from typing import Optional, Protocol


class Store(Protocol):
    def put(self, kind: str, rec_id: str, payload, owner: str = "") -> None: ...
    def get(self, kind: str, rec_id: str, owner: Optional[str] = None): ...
    def delete(self, kind: str, rec_id: str) -> bool: ...
    def ids(self, kind: str) -> list[str]: ...


class MemoryStore:
    def __init__(self):
        self.d: dict[tuple[str, str], object] = {}

    def put(self, kind, rec_id, payload, owner=""):
        self.d[(kind, rec_id)] = copy.deepcopy(payload)

    def get(self, kind, rec_id, owner=None):
        return copy.deepcopy(self.d.get((kind, rec_id)))

    def delete(self, kind, rec_id):
        return self.d.pop((kind, rec_id), None) is not None

    def ids(self, kind):
        return sorted(i for k, i in self.d if k == kind)
