"""What a file really is. This check needs no other program, so it always takes place.

It does not look for known malware. It lets only files through that cannot run: numbers in the
safetensors format, JSON, and text. Everything else that belongs to a model is known by name.
"""

from __future__ import annotations

import codecs
import json
import struct
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from nx_engine.contracts.security import UnsafeFileError

MAX_HEADER = 100_000_000
"""The limit that the safetensors format sets: https://github.com/huggingface/safetensors#format"""
MAX_TEXT = 100_000_000
"""Also what an antivirus program gets to see. Tokenizers of today's models stay far below."""

_TEXT = frozenset({".txt", ".md", ".jinja", ".model_card", ".cff", ".yaml", ".yml", ".csv", ""})
_SENTENCEPIECE = frozenset({"tokenizer.model", "spiece.model", "sentencepiece.bpe.model"})
_STARTS = {
    b"MZ\x90\x00": "a program for Windows",
    b"\x7fELF": "a program for Linux",
    b"\xcf\xfa\xed\xfe": "a program for macOS",
    b"\xce\xfa\xed\xfe": "a program for macOS",
    b"\xca\xfe\xba\xbe": "a program for macOS or Java",
    b"#!": "a script",
    b"PK\x03\x04": "an archive, such as weights saved with pickle",
    b"\x80\x02": "pickle, which can run code",
    b"\x80\x03": "pickle, which can run code",
    b"\x80\x04": "pickle, which can run code",
    b"\x80\x05": "pickle, which can run code",
    b"\x1f\x8b": "an archive",
    b"7z\xbc\xaf": "an archive",
    b"Rar!": "an archive",
    b"\xd0\xcf\x11\xe0": "an old Office file, which can hold macros",
    b"L\x00\x00\x00": "a shortcut for Windows",
    b"GGUF": "a GGUF file. The app makes those itself from safetensors",
    b"\x89HDF": "an HDF5 file, which can hold code",
}


def look_at(name: str, path: Path) -> None:
    """Raises UnsafeFileError when the file is not plainly one of the kinds that cannot run."""
    size = path.stat().st_size
    ending = PurePosixPath(name.lower()).suffix
    with path.open("rb") as stream:
        start = stream.read(8)
        stream.seek(0)
        kind = next((kind for mark, kind in _STARTS.items() if start.startswith(mark)), None)
        if ending == ".safetensors":
            _safetensors(name, stream, size)
        elif kind:
            raise UnsafeFileError(f"“{name}” is {kind}.")
        elif ending == ".json":
            _json(name, stream, size)
        elif PurePosixPath(name).name in _SENTENCEPIECE:
            _small(name, size)
            if not start.startswith(b"\n"):  # field 1 of its message, a list of pieces
                raise UnsafeFileError(f"“{name}” is not a tokenizer of SentencePiece.")
        elif ending in _TEXT:
            _text(name, stream, size)
        else:
            raise UnsafeFileError(f"“{name}” is not a kind of file that the app takes in.")


def _safetensors(name: str, stream: BinaryIO, size: int) -> None:
    """Every byte belongs to the header or to exactly one tensor, so nothing can hide."""
    start = stream.read(8)
    length = struct.unpack("<Q", start)[0] if len(start) == 8 else 0
    if not 2 <= length <= min(MAX_HEADER, size - 8):
        raise UnsafeFileError(f"“{name}” is not a safetensors file, or it was cut off.")
    try:
        header = json.loads(stream.read(length))
        places = sorted(
            (int(tensor["data_offsets"][0]), int(tensor["data_offsets"][1]))
            for key, tensor in header.items()
            if key != "__metadata__"
        )
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError) as error:
        raise UnsafeFileError(f"The header of “{name}” cannot be read.") from error
    end = 0
    for first, last in places:
        if first != end or last < first:
            raise UnsafeFileError(f"“{name}” has bytes that belong to no tensor, or to two.")
        end = last
    if not places or end != size - 8 - length:
        raise UnsafeFileError(f"The header of “{name}” does not fit its content.")


def _json(name: str, stream: BinaryIO, size: int) -> None:
    _small(name, size)
    try:
        json.loads(stream.read())
    except (ValueError, RecursionError) as error:
        raise UnsafeFileError(f"“{name}” is not valid JSON.") from error


def _text(name: str, stream: BinaryIO, size: int) -> None:
    _small(name, size)
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        while block := stream.read(1 << 20):
            if "\0" in decoder.decode(block):
                raise UnsafeFileError(f"“{name}” is not a text.")
        decoder.decode(b"", final=True)
    except UnicodeDecodeError as error:
        raise UnsafeFileError(f"“{name}” is not a text in UTF-8.") from error


def _small(name: str, size: int) -> None:
    if size > MAX_TEXT:
        raise UnsafeFileError(f"“{name}” is far too large for a file of this kind.")
