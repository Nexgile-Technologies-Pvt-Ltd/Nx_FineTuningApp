"""Checks that every installed package has a licence that AGENTS.md allows."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from importlib.metadata import Distribution, distributions
from typing import Any

from .shell import TaskError, pnpm, run

ALLOWED = frozenset(
    {
        "0BSD",
        "Apache-2.0",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "CC0-1.0",
        "ISC",
        "MIT",
        "MIT-0",
        "MPL-2.0",
        "PSF-2.0",
        "Python-2.0",
        "Python-2.0.1",
        "Unlicense",
        "Zlib",
    }
)

# Not on the list in AGENTS.md. They come with the tools that build and package the desktop app. Aryan was asked on
# 2026-12-25 (issue #24, `needs-aryan`). Until the answer they are used for building, and never in what ships.
WAITING_FOR_ARYAN = {
    "BlueOak-1.0.0": frozenset(),  # any package
    "CC-BY-4.0": frozenset({"caniuse-lite"}),  # a list of browsers, build only
    "WTFPL": frozenset({"truncate-utf8-bytes"}),  # build only
}

# Packages whose own data does not say it in a way a program can read. Each one was read by a person.
READ_BY_HAND = {
    "pypdfium2": "Apache-2.0 AND BSD-3-Clause",  # docs/decisions/E08.1.md
    # The driver, SQLCipher, and OpenSSL inside it: docs/decisions/E20.2.md
    "sqlcipher3": "Zlib AND BSD-3-Clause AND Apache-2.0",
}

# How older packages write the same licences.
_OLD_NAMES = {
    "apache 2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "bsd license": "BSD-3-Clause",
    "bsd 3-clause license": "BSD-3-Clause",
    "isc license (iscl)": "ISC",
    "mit license": "MIT",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "python software foundation license": "PSF-2.0",
    "the unlicense (unlicense)": "Unlicense",
}


def check() -> str:
    """Return one line for each package whose licence is not allowed, or not known."""
    return "\n".join([*_python(), *_typescript()])


def allowed(expression: str) -> bool:
    """Decide on an SPDX expression. With OR one allowed part is enough, with AND every part has to be."""
    text = expression.strip()
    while text.startswith("(") and _closes_at_end(text):
        text = text[1:-1].strip()
    for word, combine in ((" OR ", any), (" AND ", all)):
        parts = _split(text, word)
        if len(parts) > 1:
            return combine(allowed(part) for part in parts)
    return _OLD_NAMES.get(text.lower(), text) in ALLOWED


def _closes_at_end(text: str) -> bool:
    depth = 0
    for place, letter in enumerate(text):
        depth += (letter == "(") - (letter == ")")
        if depth == 0:
            return place == len(text) - 1
    return False


def _split(text: str, word: str) -> list[str]:
    parts, depth, start = [], 0, 0
    for match in re.finditer(rf"[()]|{word}", text):
        if match[0] == "(":
            depth += 1
        elif match[0] == ")":
            depth -= 1
        elif depth == 0:
            parts.append(text[start : match.start()])
            start = match.end()
    return [*parts, text[start:]]


def _python() -> Iterator[str]:
    for package in sorted(distributions(), key=lambda it: it.name.lower()):
        if package.name.startswith("nx-"):
            continue
        licence = READ_BY_HAND.get(package.name.lower()) or licence_of(package)
        if not licence or not allowed(licence):
            yield _message("Python", package.name, package.version, licence)


def licence_of(package: Distribution) -> str:
    """Return the licence that a Python package names, or an empty text."""
    data = package.metadata
    if expression := data.get("License-Expression"):
        return expression
    marks = [mark for mark in data.get_all("Classifier") or [] if mark.startswith("License :: OSI")]
    if marks:
        return " AND ".join(mark.rpartition(" :: ")[2] for mark in marks)
    text = data.get("License") or ""
    return text if len(text) < 60 else ""


def _packages(*more: str) -> dict[str, list[dict[str, Any]]]:
    """All TypeScript packages by the name of their licence."""
    result = run([*pnpm(), "--recursive", "licenses", "list", *more, "--json"])
    try:
        found: dict[str, list[dict[str, Any]]] = json.loads(result.stdout)
    except ValueError:
        raise TaskError(f"pnpm could not list the licences:\n{result.stdout.strip()}") from None
    return found


def _typescript() -> Iterator[str]:
    shipped = {it["name"] for packages in _packages("--prod").values() for it in packages}
    for licence, packages in sorted(_packages().items()):
        for package in packages:
            known = READ_BY_HAND.get(package["name"]) or licence
            waiting = WAITING_FOR_ARYAN.get(licence)
            may_wait = waiting is not None and (not waiting or package["name"] in waiting)
            if may_wait and package["name"] not in shipped:
                continue
            if not allowed(known):
                yield _message(
                    "TypeScript", package["name"], ", ".join(package["versions"]), licence
                )


def _message(kind: str, name: str, version: str, licence: str) -> str:
    return (
        f"{kind} package {name} {version} is under “{licence or 'an unknown licence'}”, which AGENTS.md does not "
        "allow. Use another package, or add the label `needs-aryan` to your issue and explain why you need it. "
        "If its licence is allowed but written in an unusual way, add it to READ_BY_HAND in "
        "tools/nx_tasks/licences.py with a link to your source."
    )
