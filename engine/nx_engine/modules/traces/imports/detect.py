"""Finds out which tool wrote a file."""

from __future__ import annotations

import itertools
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from nx_engine.modules.traces.imports import braintrust, langfuse, opentelemetry
from nx_engine.modules.traces.imports.entries import Entry, Layout, Skipped
from nx_engine.modules.traces.imports.files import NotAnImportError, objects, unpack

_TOOLS = (opentelemetry, braintrust, langfuse)
_MOST_NAMES = 8


class UnknownLayoutError(NotAnImportError):
    code = "traces.file_layout_unknown"
    next_step = (
        "Choose a file with traces from Langfuse, Braintrust or OpenTelemetry. The guide says how"
        " to export it."
    )


@dataclass(frozen=True, slots=True)
class Opened:
    """A file that is known. It can be read as often as needed."""

    content: bytes
    layout: Layout

    def entries(self) -> Iterator[Entry | Skipped]:
        return self.layout.entries(_rows(objects(self.content)))


def open_file(data: bytes) -> Opened:
    """Raises NotAnImportError and what is made from it."""
    content = unpack(data)
    first = next(_rows(objects(content)), None)
    if first is None:
        raise NotAnImportError("There is no entry in this file.")
    for tool in _TOOLS:
        if (layout := tool.layout_of(first)) is not None:
            return Opened(content, layout)
    # The names of the fields, never what is in them.
    names = [str(name)[:40] for name in itertools.islice(first, _MOST_NAMES)]
    more = " and others" if len(first) > _MOST_NAMES else ""
    raise UnknownLayoutError(
        f"The app does not know this kind of file. Its first entry has the fields"
        f" {', '.join(names) or 'without a name'}{more}."
    )


def _rows(items: Iterator[Mapping[str, Any]]) -> Iterator[Mapping[str, Any]]:
    """The entries that the answer of an API holds, or the objects of the file themselves."""
    for item in items:
        inner = langfuse.rows_in(item)
        if inner is None:
            inner = braintrust.rows_in(item)
        if inner is None:
            yield item
        else:
            yield from (it for it in inner if isinstance(it, Mapping))
