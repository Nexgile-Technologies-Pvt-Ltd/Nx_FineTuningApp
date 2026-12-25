"""Finds passwords and keys that somebody is about to push. A key in git counts as stolen.

It knows the usual forms, whose makers gave them a mark for this purpose. A password in plain
words it cannot know. A made-up one in a test needs "not a secret" on its line.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

LARGEST = 5_000_000
ALLOWED = "not a secret"

_FORMS = {
    "a private key": r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY(?: BLOCK)?-----(?:\s|\\r|\\n)+[\w+/=]{40}",
    # AWS uses keys that end in EXAMPLE in its documentation, and so do tests.
    "a key of AWS": r"\b(?:AKIA|ASIA)[0-9A-Z]{9}(?!EXAMPLE\b)[0-9A-Z]{7}\b",
    "a token of GitHub": r"\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{60})",
    "a token of Hugging Face": r"\bhf_[A-Za-z0-9]{30}",
    "a key of a model provider": r"\bsk-(?:[a-z]+[0-9]*-)*[A-Za-z0-9_]{32}",
    "a token of Slack": r"\bxox[abeoprs]-[A-Za-z0-9-]{20}",
    "a key of Google": r"\bAIza[A-Za-z0-9_-]{35}",
    "a key of Azure Storage": r"\bAccountKey=[A-Za-z0-9+/]{60}",
    "a signed address of Azure": r"[?&]sig=[A-Za-z0-9%]{43}",
    "a sign-in token": r"\beyJ[A-Za-z0-9_-]{16,}\.eyJ[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{20}",
}
_ANY = re.compile("|".join(f"({form})" for form in _FORMS.values()))
_NAMES = tuple(_FORMS)


def find(text: str) -> Iterator[tuple[int, str]]:
    """The line, and what it looks like. Never the value: this goes into logs."""
    for match in _ANY.finditer(text):
        start = text.rfind("\n", 0, match.start()) + 1
        end = text.find("\n", match.start())
        if ALLOWED not in text[start : end if end >= 0 else None]:
            yield text.count("\n", 0, match.start()) + 1, _NAMES[(match.lastindex or 1) - 1]


def in_repository(root: Path) -> list[str]:
    """All files that git knows, and those that it would take with the next `git add`."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        capture_output=True,
        check=True,
    )
    found = []
    for name in filter(None, listed.stdout.decode("utf-8").split("\0")):
        path = root / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > LARGEST:
            continue
        for line, what in find(path.read_bytes().decode("utf-8", "replace")):
            found.append(
                f"{name}:{line} looks like {what}. Do not push it. If it was real, make a new one, "
                f"because git keeps the old one. If it is made up, write “{ALLOWED}” on this line."
            )
    return found
