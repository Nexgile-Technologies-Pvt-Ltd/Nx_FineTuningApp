"""Reads one file from a connector: into a buffer, checked, and then into the store."""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import BinaryIO, cast

from nx_engine.modules.sources import problems
from nx_engine.modules.sources.connectors.base import (
    Connector,
    ItemChangedError,
    ItemProblemError,
    ReadStream,
    SourceItem,
)
from nx_engine.modules.sources.filetypes import Detected, detect

BLOCK_BYTES = 1024 * 1024
#: Up to this size a file stays in memory. Larger ones use a temporary file that the
#: operating system removes as soon as it is closed, also after a crash.
MEMORY_BYTES = 64 * 1024 * 1024
#: How often a file is read again when it changes in between (proposed).
TRIES = 3


@dataclass(frozen=True, slots=True)
class Content:
    """A complete, unchanged copy of one file."""

    item: SourceItem
    """As it was when this copy was made."""
    file: BinaryIO
    size: int
    digest: str
    detected: Detected


@contextmanager
def read_content(stream: ReadStream, item: SourceItem, *, max_bytes: int) -> Iterator[Content]:
    """Copies ``stream`` and finds its digest and real type on the way."""
    with tempfile.SpooledTemporaryFile(max_size=MEMORY_BYTES) as spool:
        yield _copy(stream, item, cast(BinaryIO, spool), max_bytes)


@contextmanager
def fetch(connector: Connector, item: SourceItem, *, max_bytes: int) -> Iterator[Content]:
    """Reads a file at its source, again if it changes meanwhile.

    Raises ``ItemProblemError`` when this file cannot be read now.
    """
    if item.size is not None and item.size > max_bytes:
        raise ItemProblemError(problems.too_large(item.size, max_bytes))
    current = item
    for _ in range(TRIES):
        spool = tempfile.SpooledTemporaryFile(max_size=MEMORY_BYTES)  # noqa: SIM115
        with spool:
            try:
                with connector.open_item(current) as stream:
                    content = _copy(stream, current, cast(BinaryIO, spool), max_bytes)
            except ItemChangedError:
                latest = connector.refresh_item(current)
                if latest is None:
                    raise ItemProblemError(problems.gone()) from None
                if latest.problem is not None:
                    raise ItemProblemError(latest.problem) from None
                current = latest
                continue
            yield content
            return
    raise ItemProblemError(problems.changing(TRIES))


def _copy(stream: ReadStream, item: SourceItem, spool: BinaryIO, max_bytes: int) -> Content:
    digest = hashlib.sha256()
    size = 0
    while block := stream.read(BLOCK_BYTES):
        size += len(block)
        if size > max_bytes:
            raise ItemProblemError(problems.too_large(max(size, item.size or 0), max_bytes))
        digest.update(block)
        spool.write(block)
    detected = detect(spool, item.name)
    spool.seek(0)
    return Content(item, spool, size, digest.hexdigest(), detected)
