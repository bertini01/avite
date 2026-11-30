"""Expected, user-facing error types.

Anything raised as an ``AviteError`` is a handled condition: the message is
safe and meaningful to show the user. Any other exception is a defect and is
logged with its traceback.
"""


class AviteError(Exception):
    """Base class for handled errors."""


class ValidationError(AviteError):
    """Input failed validation."""


class NotFoundError(AviteError):
    """A referenced record does not exist."""


class PermissionDeniedError(AviteError):
    """The caller is not permitted to perform this operation."""


class NotAllowedError(AviteError):
    """The target is not on an allowlist (application, URL scheme, action)."""


class LaunchError(AviteError):
    """An allowed application or website could not be opened."""


class ApprovalStateError(AviteError):
    """An approval request is not in a state that permits the operation."""


class ApprovalIntegrityError(AviteError):
    """An approval payload no longer matches what was queued or approved."""


class DatabaseVersionError(AviteError):
    """The database was created by a newer, incompatible Avite version."""


class DatabaseOpenError(AviteError):
    """The database file could not be opened or upgraded (damaged, locked, unreadable)."""


class BackupError(AviteError):
    """A database backup or restore could not be completed safely."""
