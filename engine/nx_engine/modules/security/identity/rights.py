"""The one table of rights: which role has which, and which right each route needs (ADM-2).

`docs/roles.md` and the screens are made from it. What a person may do is always a right in
certain projects: their roles come with a project, or with "every project".
"""

from __future__ import annotations

import tomllib
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from re import Pattern
from typing import Any, Final

from starlette.routing import compile_path

from nx_engine.contracts.security import Right, RightRequiredError, SecurityError
from nx_engine.modules.security.identity.roles import EVERY_PROJECT, AnyRole, Grant, Role

MARK: Final = "x-right"
API: Final = "/api/v1/"

RIGHTS_OF: Final[Mapping[Role, frozenset[Right]]] = {
    Role.ADMIN: frozenset({Right.LOOK, Right.MANAGE}),
    Role.BUILDER: frozenset({Right.LOOK, Right.READ_CONTENT, Right.REVIEW, Right.BUILD}),
    Role.APPROVER: frozenset(
        {
            Right.LOOK,
            Right.READ_CONTENT,
            Right.REVIEW,
            Right.SET_RULES,
            Right.READ_BLIND_TEST,
            Right.APPROVE,
        }
    ),
    Role.VIEWER: frozenset({Right.LOOK, Right.REVIEW}),
}

TITLES: Final[Mapping[Right, str]] = {
    Right.LOOK: "See dashboards, lists, logs and evidence packs",
    Right.READ_CONTENT: "Read documents, training data, test cases and answers",
    Right.REVIEW: "Review and label",
    Right.BUILD: "Connect sources, prepare data, train and compare",
    Right.SET_RULES: "Write the tests and the rules for a release",
    Right.READ_BLIND_TEST: "Open the blind test set",
    Right.APPROVE: "Approve datasets, models and routing",
    Right.MANAGE: "Manage budgets, prices, allowed models and settings",
}
ROLE_TITLES: Final[Mapping[Role, str]] = {
    Role.ADMIN: "Admin",
    Role.BUILDER: "Builder",
    Role.APPROVER: "Approver",
    Role.VIEWER: "Viewer",
}


# -- where somebody has a right --------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class Reach:
    """The projects in which somebody may do something."""

    projects: frozenset[str] = frozenset()
    everywhere: bool = False
    """Every project, also those that are made later, and what all projects share."""

    def __bool__(self) -> bool:
        return self.everywhere or bool(self.projects)

    def covers(self, project_id: str | None) -> bool:
        return self.everywhere or (project_id is not None and project_id in self.projects)

    def __and__(self, other: Reach) -> Reach:
        if self.everywhere:
            return other
        if other.everywhere:
            return self
        return Reach(self.projects & other.projects)


NOWHERE: Final = Reach()
EVERYWHERE: Final = Reach(everywhere=True)


def rights_of(role: AnyRole) -> frozenset[Right]:
    return RIGHTS_OF[role] if isinstance(role, Role) else role.rights


def title_of(role: AnyRole) -> str:
    return ROLE_TITLES[role] if isinstance(role, Role) else role.title


def reach_of(grants: Iterable[Grant], right: Right) -> Reach:
    """Several roles are added up."""
    projects = {it.project_id for it in grants if right in rights_of(it.role)}
    return EVERYWHERE if EVERY_PROJECT in projects else Reach(frozenset(projects))


def in_order(rights: Collection[Right]) -> list[Right]:
    return [right for right in Right if right in rights]


def roles_with(right: Right) -> Sequence[Role]:
    return [role for role in Role if right in RIGHTS_OF[role]]


# -- what a route needs --------------------------------------------------------------------------- #


class DesktopOnlyError(SecurityError):
    code = "security.desktop_only_not_allowed"
    next_step = "Do this in the app on one computer, or ask whoever runs the server."


@dataclass(frozen=True, slots=True)
class Need:
    """What a route asks for."""

    right: Right | None
    """None: nothing. Everybody who is signed in may call it."""
    everywhere: bool = False
    """The right has to be there for every project, because all projects share this."""
    desktop_only: bool = False
    login_service: bool = False
    """Only the login service of the company, with the token that an admin gave it (SCIM)."""

    def __str__(self) -> str:
        if self.login_service:
            return "login_service"
        if self.desktop_only:
            return "desktop_only"
        if self.right is None:
            return "everyone"
        return f"{self.right.value} everywhere" if self.everywhere else self.right.value


EVERYONE: Final = Need(None)
DESKTOP_ONLY: Final = Need(None, desktop_only=True)
LOGIN_SERVICE: Final = Need(None, login_service=True)


def need_from(text: object) -> Need:
    """Raises ValueError for a text that names no right."""
    if text == "everyone":
        return EVERYONE
    if text == "desktop_only":
        return DESKTOP_ONLY
    if text == "login_service":
        return LOGIN_SERVICE
    name, _, scope = str(text).partition(" ")
    if scope not in ("", "everywhere"):
        raise ValueError(f"“{text}”: after the right there can only be “everywhere”.")
    return Need(Right(name), everywhere=bool(scope))


def check(need: Need, grants: Sequence[Grant]) -> Reach:
    """Where the caller may do this. Raises RightRequiredError and DesktopOnlyError.

    It says "not allowed" only about the kind of action. Whether an object of another project
    exists never shows: the database does not find it (`separation.py`)."""
    if need.desktop_only:
        raise DesktopOnlyError("This works only in the app on one computer, not on a team server.")
    if need.login_service:
        raise RightRequiredError(
            "Only the login service of your company may do this, with its own token."
        )
    if need.right is None:
        return reach_of(grants, Right.LOOK)
    reach = reach_of(grants, need.right)
    if reach and (reach.everywhere or not need.everywhere):
        return reach
    roles = " or ".join(ROLE_TITLES[role] for role in roles_with(need.right))
    what = f"{_article(roles)} {roles} may do this"
    if reach:
        raise RightRequiredError(
            f"All projects share this. Only {what}, with that role for every project."
        )
    if need.right is Right.READ_CONTENT and reach_of(grants, Right.MANAGE):
        raise RightRequiredError(
            f"Admins do not read documents and training data. Only {what}.",
            next_step="If you need to read it, let your login service give you one of these roles.",
        )
    raise RightRequiredError(f"Only {what}.")


def _article(word: str) -> str:
    return "an" if word[:1] in "AEIOU" else "a"


# -- the routes -------------------------------------------------------------------------------------- #

FILE: Final = Path(__file__).parent / "rights.toml"


def written_down() -> Mapping[str, str]:
    """The table for the routes that do not say it in their own file."""
    modules = tomllib.loads(FILE.read_text("utf-8"))
    return {
        name.replace(" /", f" {API}{module}/", 1).removesuffix("/"): need
        for module, routes in modules.items()
        for name, need in routes.items()
    }


def needs(
    paths: Mapping[str, Mapping[str, Any]], table: Mapping[str, str]
) -> Iterator[tuple[str, str, Need | None]]:
    """The method, the path and the need of each route. `paths` is from the description of the
    API. None: nobody said it, or the text is wrong."""
    for path, methods in paths.items():
        for method, route in methods.items():
            text = route.get(MARK, table.get(f"{method.upper()} {path}"))
            try:
                yield method.upper(), path, need_from(text)
            except ValueError:
                yield method.upper(), path, None


class Routes:
    """Finds what a request needs."""

    def __init__(self, paths: Mapping[str, Mapping[str, Any]]) -> None:
        self._found: dict[tuple[str, int], list[tuple[Pattern[str], str, Need | None]]] = (
            defaultdict(list)
        )
        for method, path, need in needs(paths, written_down()):
            pattern, _format, _convertors = compile_path(path)
            self._found[method, path.count("/")].append((pattern, path, need))

    def matching(self, method: str, path: str) -> Sequence[tuple[str, Need | None]]:
        """Every route that this request could mean. Usually one. When there are two, as with
        `/runs/{id}` and `/runs/latest`, the caller needs what both ask for."""
        return [
            (name, need)
            for pattern, name, need in self._found.get((method, path.count("/")), ())
            if pattern.match(path)
        ]
