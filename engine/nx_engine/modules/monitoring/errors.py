"""What an error says to a person."""

from __future__ import annotations


def detail_of(error: Exception) -> str | None:
    """The sentence of an error of the app. None: nobody expected this error, so it belongs in the
    log. The errors of SQLAlchemy have a `detail` too, an empty list."""
    detail = getattr(error, "detail", None)
    return detail if isinstance(detail, str) and detail else None
