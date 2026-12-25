"""One set of the parts for each open workspace."""

from __future__ import annotations

from nx_engine.contracts.security import Security
from nx_engine.core import registry
from nx_engine.core.errors import NotAvailableError

from .people import LoginPeople, People
from .post import Post
from .settings import MessageSettings


class Messages:
    def __init__(self, people: People | None = None) -> None:
        self.people = people or LoginPeople()
        self.settings = MessageSettings(_security, self.people, changed=lambda: self.post.wake())
        self.post = Post(self.settings, _security, self.people)


def _security() -> Security:
    return registry.get(Security)


_open: Messages | None = None


def start() -> None:
    """Runs when a workspace opens."""
    global _open
    _open = Messages()
    _open.post.start()


def stop() -> None:
    """Runs before a workspace closes."""
    global _open
    if _open is not None:
        _open.post.close()
        _open = None


def current() -> Messages:
    if _open is None:
        raise NotAvailableError("No workspace is open.", next_step="Open a workspace first.")
    return _open
