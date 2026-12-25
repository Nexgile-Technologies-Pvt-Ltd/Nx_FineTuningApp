"""INT-1: every action on a screen goes through a documented route.

A new route needs a sentence that says what it does. A new action that does not go through the engine needs a line
in `docs/api/desktop-only.md`, with the reason.
"""

from __future__ import annotations

import re
from pathlib import Path

from .conftest import ROOT, Route

SCREENS = ROOT / "apps/desktop/src/renderer"
BRIDGE = ROOT / "apps/desktop/src/preload/contract.ts"
DESKTOP_ONLY = ROOT / "docs/api/desktop-only.md"

#: Routes whose owner was asked for a description on 2026-12-25. Take one off as soon as it has one.
WITHOUT_DESCRIPTION = {
    "POST /api/v1/llm/connections",
    "PUT /api/v1/llm/connections/{connection_id}",
    "DELETE /api/v1/llm/connections/{connection_id}",
    "DELETE /api/v1/llm/answers",
    "GET /api/v1/registry/exports/{export_id}",
    "GET /api/v1/registry/imports/{import_id}",
    "DELETE /api/v1/registry/imports/{import_id}",
    "GET /api/v1/registry/versions/{version_id}/evidence",
    "GET /api/v1/security/network-settings",
    "GET /api/v1/security/licences/{number}",
}

_CALL = re.compile(r"\bengine\s*\.\s*(GET|POST|PUT|PATCH|DELETE)\(\s*['\"`](/api/v1/[^'\"`]+)")
_ADDRESS = re.compile(r"['\"`](/api/v1/[^'\"`\s]*)")
_COMMENT = re.compile(r"^\s*(?:/?\*|//).*$", re.M)
_PLACEHOLDER = re.compile(r"\{[^}]*\}")


def sources() -> dict[Path, str]:
    """The code of the screens, without comments, and without their tests and made-up engines."""
    return {
        file: _COMMENT.sub("", text)
        for file in sorted(SCREENS.rglob("*.ts*"))
        if ".test." not in file.name and "vitest" not in (text := file.read_text("utf-8"))
    }


def shape(path: str) -> str:
    """`/a/{id}` and `/a/${row.id}?x=1` are the same address."""
    text = re.sub(r"\$\{[^}]*\}", "{}", path)
    return _PLACEHOLDER.sub("{}", text).partition("?")[0]


def test_every_call_of_a_screen_is_a_documented_route(routes: list[Route]) -> None:
    known = {(route.method.upper(), route.path): route for route in routes}
    calls = {
        (method, path, file.relative_to(SCREENS).as_posix())
        for file, text in sources().items()
        for method, path in _CALL.findall(text)
    }
    assert len(calls) > 200, "the pattern does not find the calls any more"
    lost = sorted(call for call in calls if call[:2] not in known)
    assert not lost, f"these routes do not exist: {lost}"


def test_every_other_address_in_a_screen_exists(routes: list[Route]) -> None:
    """Uploads, downloads and the stream of events do not use the typed client."""
    known = {shape(route.path) for route in routes}
    lost = []
    for file, text in sources().items():
        for address in _ADDRESS.findall(text):
            wanted = shape(address).rstrip("/")
            # A constant such as '/api/v1/evaluation' is the beginning of an address.
            if not any(path == wanted or path.startswith(f"{wanted}/") for path in known):
                lost.append((file.relative_to(SCREENS).as_posix(), address))
    assert not lost, f"these addresses do not exist: {lost}"


def test_every_route_says_what_it_does(routes: list[Route]) -> None:
    silent = {
        str(route) for route in routes if not route.about.get("description") and not route.internal
    }
    assert silent <= WITHOUT_DESCRIPTION, (
        "Give these routes a docstring, because the reference in the app is made from it: "
        f"{sorted(silent - WITHOUT_DESCRIPTION)}"
    )


def test_a_route_for_the_app_itself_says_why(routes: list[Route]) -> None:
    for route in routes:
        if "x-internal" in route.about:
            assert isinstance(route.internal, str) and len(route.internal) > 10, (
                f"{route}: write the reason into `x-internal`"
            )


def test_what_only_the_desktop_can_do_is_listed() -> None:
    """The window of the app can do a few things that are no work of the engine."""
    text = BRIDGE.read_text("utf-8")
    body = text[text.index("export interface NxBridge") :]
    can: set[str] = set()
    part = ""
    for line in body.splitlines():
        if opened := re.fullmatch(r"  (\w+): \{", line):
            part = opened[1]
        elif part and (member := re.match(r"    (\w+)\??\(", line)):
            can.add(f"{part}.{member[1]}")
    assert "files.choose" in can, "the pattern does not find the bridge any more"
    listed = set(re.findall(r"^\| `(\w+\.\w+)` \|", DESKTOP_ONLY.read_text("utf-8"), re.M))
    assert can == listed, (
        f"add these lines to docs/api/desktop-only.md, or take them out: {sorted(can ^ listed)}"
    )
