"""Errors a person can act on.

Every error that can reach a screen has a stable `code` (`<module>.<name>`), a plain sentence in `detail` and
what to do in `next_step`. The API turns it into an `application/problem+json` answer.

Inherit from one of these classes in your contract, or write your own class with the same three attributes. The
API accepts both. Set `status` when the HTTP status that the name suggests is not the right one.
"""

from __future__ import annotations


class AppError(Exception):
    """An error with a stable code, a plain sentence and a next step."""

    code: str = "core.error"
    status: int = 500
    title: str = "Something went wrong"

    def __init__(self, detail: str, *, next_step: str, code: str | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        self.next_step = next_step
        if code is not None:
            self.code = code


class InvalidError(AppError):
    """The request does not make sense as it stands."""

    code = "core.invalid"
    status = 422
    title = "The request is not valid"


class NotFoundError(AppError):
    """The thing asked for does not exist, or no longer does."""

    code = "core.not_found"
    status = 404
    title = "Not found"


class ConflictError(AppError):
    """The request clashes with what is already there."""

    code = "core.conflict"
    status = 409
    title = "This clashes with something that already exists"


class RefusedError(AppError):
    """A rule of the app forbids this. Name the rule and the number behind it in `detail`."""

    code = "core.refused"
    status = 403
    title = "The app refused this"


class DesktopOnlyError(ConflictError):
    """Something that makes sense only on the computer of one user, such as choosing a folder."""

    code = "core.desktop_only"
    title = "Not possible on a team server"

    def __init__(self, what: str = "This") -> None:
        super().__init__(
            f"{what} is possible only in the desktop app, not on a team server.",
            next_step="Use the desktop app without a connection to the server, or ask the admin of the server.",
        )


class NotAvailableError(AppError):
    """A part of the app, or something it needs, is not available now."""

    code = "core.not_available"
    status = 503
    title = "Not available"


class StorageError(AppError):
    """The workspace could not be read or written."""

    code = "core.storage"
    status = 507
    title = "The workspace could not be saved"
