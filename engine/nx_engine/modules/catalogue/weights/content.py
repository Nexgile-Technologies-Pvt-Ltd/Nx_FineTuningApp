"""Says what a file is by its content, never by its name."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from nx_engine.modules.catalogue.weights.problems import ModelFilesError, NotSafeError
from nx_engine.modules.catalogue.weights.safetensors import Header, HeaderError, read_header

MOST_TEXT = 100 * 1024 * 1024
"""The largest tokenizer in the catalogue has 32 MB. More than this is not read (proposed)."""

_BEGINNINGS: tuple[tuple[bytes, str], ...] = (
    (b"PK\x03\x04", "a ZIP archive, as PyTorch writes its pickle files"),
    (b"GGUF", "a GGUF file"),
    (b"\x89HDF\r\n\x1a\n", "an HDF5 file"),
    (b"\x1f\x8b", "a compressed file"),
    (b"\x7fELF", "a program"),
    (b"MZ", "a program"),
    (b"version https://git-lfs", "only a Git LFS pointer, and not the file itself"),
)


def kind_of(start: bytes) -> str | None:
    """Name a well-known kind of file by its first bytes."""
    if len(start) > 1 and start[0] == 0x80 and start[1] in range(2, 6):
        return "a Python pickle file, which can run code when it is opened"
    text = start.lstrip()[:15].lower()
    if text.startswith((b"<!doctype html", b"<html")):
        return "a web page, perhaps the sign-in page of a proxy"
    return next((words for begin, words in _BEGINNINGS if start.startswith(begin)), None)


def check_file(path: Path, name: str) -> Header | None:
    """Raise when the content does not fit the name. Returns the header of a weight file."""
    with path.open("rb") as file:
        start = file.read(64)
    known = kind_of(start)
    if known:
        raise _not_what_it_says(name, f"It is {known}.", known)
    if name.endswith(".safetensors"):
        with path.open("rb") as file:
            try:
                return read_header(file, path.stat().st_size)
            except HeaderError as error:
                raise _not_what_it_says(name, f"The app found that {error}.") from error
    if name.endswith(".model"):
        # A SentencePiece model is a protobuf message. Its first field is the list of pieces.
        if start[:1] != b"\x0a":
            raise _not_what_it_says(name, "It is not a SentencePiece tokenizer.")
        return None
    text = read_text(path, name)
    if name.endswith(".json"):
        read_json(text, name)
    return None


def read_text(path: Path, name: str) -> str:
    if path.stat().st_size > MOST_TEXT:
        raise ModelFilesError(f"“{name}” is larger than {MOST_TEXT // 1024**2} MB.")
    return as_text(path.read_bytes(), name)


def as_text(data: bytes, name: str) -> str:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _not_what_it_says(name, "It is not a text file.") from None
    if "\0" in text:
        raise _not_what_it_says(name, "It is not a text file.")
    return text


def read_json(text: str, name: str) -> dict[str, Any]:
    try:
        found = json.loads(text)
    except (ValueError, RecursionError):
        raise ModelFilesError(f"“{name}” is damaged: it is not valid JSON.") from None
    if not isinstance(found, dict | list):
        raise ModelFilesError(f"“{name}” does not hold what it should.")
    return found if isinstance(found, dict) else {}


def _not_what_it_says(name: str, reason: str, known: str = "") -> NotSafeError:
    next_step = None
    if "Git LFS" in known:
        next_step = (
            "Run “git lfs pull” in the copy of the repository, then choose the folder again."
        )
    elif "web page" in known:
        next_step = "Open the address in a browser, sign in if it asks you to, then try again."
    return NotSafeError(f"“{name}” is not what its name says. {reason}", next_step=next_step)
