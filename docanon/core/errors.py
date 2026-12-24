"""Error types with stable codes.

A message here may be shown to a user or logged, so it must never contain
document text, a file name, a model answer, or a credential. Raise with a code
and a fixed sentence; put numbers in, never values.
"""

from __future__ import annotations


class DocAnonError(Exception):
    code = "error"

    def __init__(self, message: str = "", code: str = ""):
        super().__init__(message or self.__class__.__doc__ or "error")
        if code:
            self.code = code


class UnsupportedFormat(DocAnonError):
    """This file type is not supported."""
    code = "unsupported_format"


class UnreadableDocument(DocAnonError):
    """The file could not be read safely."""
    code = "unreadable_document"


class LimitExceeded(DocAnonError):
    """The file is larger or more complex than this installation allows."""
    code = "limit_exceeded"


class VaultError(DocAnonError):
    """The encrypted store could not be opened."""
    code = "vault_error"


class VaultLocked(VaultError):
    """The vault is locked."""
    code = "vault_locked"


class WrongKey(VaultError):
    """Wrong key or passphrase, or the file was changed."""
    code = "wrong_key_or_tampered"


class EgressDenied(DocAnonError):
    """That network destination is not allowed."""
    code = "egress_denied"


class ReleaseBlocked(DocAnonError):
    """This document has unresolved findings and cannot be released."""
    code = "release_blocked"


class NotAuthorized(DocAnonError):
    """Not allowed."""
    code = "not_authorized"


class NotFound(DocAnonError):
    """Not found."""
    code = "not_found"


class Conflict(DocAnonError):
    """The request conflicts with the current state."""
    code = "conflict"


class ModelError(DocAnonError):
    """The local model did not give a usable answer."""
    code = "model_error"


class Cancelled(DocAnonError):
    """The job was cancelled."""
    code = "cancelled"
