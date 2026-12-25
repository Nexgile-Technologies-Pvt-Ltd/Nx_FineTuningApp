"""What a source would bring in, before anything of it is stored (SRC-4).

A look lists the names and sizes of all files, and keeps that list. After that, every change of
the rules is counted from the list, without asking the source again. Only up to ``SAMPLE`` PDF
files are opened, because nothing else tells a scan from a PDF with text.
"""

from __future__ import annotations

import gzip
import hashlib
import heapq
import json
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import BinaryIO

from nx_engine.modules.sources import problems
from nx_engine.modules.sources.connectors.base import (
    ConnectionProblemError,
    Connector,
    ItemProblemError,
    SourceItem,
    StoppedError,
)
from nx_engine.modules.sources.filetypes import (
    ARCHIVES,
    IMAGES,
    PDF,
    UNKNOWN,
    guess_from_name,
    label,
)
from nx_engine.modules.sources.intake import fetch
from nx_engine.modules.sources.pdfium import looks_scanned
from nx_engine.modules.sources.problems import Problem
from nx_engine.modules.sources.rules import Rules

SAMPLE = 20
"""PDF files that are opened for the estimate (proposed)."""
SAMPLE_BYTES = 20 * 1000**2
"""Larger files are not opened for an estimate, because a source can be far away (proposed)."""
EXAMPLES = 5
_SHOW_EVERY_SECONDS = 0.5


@dataclass(frozen=True, slots=True)
class Listed:
    """One line of the kept list."""

    path: str
    size: int | None
    problem: str | None
    """The code of the reason why a sync would skip it, as far as the list tells."""


@dataclass(frozen=True, slots=True)
class Look:
    """What one look at a source found."""

    listing: BinaryIO
    found: int
    sample: Mapping[str, bool]
    """The PDF files that were opened, by path, and whether each is a scan."""
    reasons: Mapping[str, Problem]
    """The words for each code in the list."""


@dataclass(slots=True)
class OfType:
    media_type: str
    files: int = 0
    size_bytes: int = 0


@dataclass(slots=True)
class Scope:
    """What the rules let in. ``files`` is what the first sync reports as found."""

    files: int = 0
    size_bytes: int = 0
    without_size: int = 0
    left_out: int = 0
    left_out_examples: list[str] = field(default_factory=list)
    types: dict[str, OfType] = field(default_factory=dict)
    skipped: Counter[str] = field(default_factory=Counter)
    """Files that the app already knows it cannot read, by the code of the reason."""
    sampled: int = 0
    sampled_scans: int = 0

    @property
    def pictures(self) -> int:
        return sum(self.types[kind].files for kind in IMAGES if kind in self.types)

    @property
    def archives(self) -> int:
        return sum(self.types[kind].files for kind in ARCHIVES if kind in self.types)

    @property
    def scans(self) -> int | None:
        """About how many files need OCR. ``None`` when no PDF could be looked at."""
        pdfs = self.types[PDF].files if PDF in self.types else 0
        if pdfs and not self.sampled:
            return None
        share = self.sampled_scans / self.sampled if self.sampled else 0.0
        return self.pictures + round(pdfs * share)


def look(
    connector: Connector,
    rules: Rules,
    *,
    max_bytes: int,
    progress: Callable[[int], None],
    should_stop: Callable[[], bool],
    leaves_out: Callable[[SourceItem], bool] = lambda _: False,
) -> Look | None:
    """Lists the source and opens a few files. ``None`` when it was stopped.

    What ``leaves_out`` says yes to is not even named in the list.
    """
    try:
        return _look(connector, rules, max_bytes, progress, should_stop, leaves_out)
    except StoppedError:
        return None


def _look(
    connector: Connector,
    rules: Rules,
    max_bytes: int,
    progress: Callable[[int], None],
    should_stop: Callable[[], bool],
    leaves_out: Callable[[SourceItem], bool],
) -> Look | None:
    connector.check()
    chosen: list[tuple[int, str, SourceItem]] = []
    reasons: dict[str, Problem] = {}
    found = 0
    shown = 0.0
    listing = tempfile.TemporaryFile()  # noqa: SIM115
    with gzip.open(listing, "wt", encoding="utf-8", compresslevel=3) as lines:
        for item in connector.list_items():
            if should_stop():
                return None
            if leaves_out(item):
                continue
            found += 1
            problem = _known_problem(item, max_bytes)
            if problem is not None:
                reasons.setdefault(problem.code.value, problem)
            code = problem.code.value if problem else None
            lines.write(json.dumps([item.path, item.size, code]) + "\n")
            if problem is None and _is_for_sample(item) and rules.wants(item.path):
                _choose(chosen, item)
            if time.monotonic() - shown > _SHOW_EVERY_SECONDS:
                shown = time.monotonic()
                progress(found)
    progress(found)
    sample: dict[str, bool] = {}
    for _, _, item in sorted(chosen, key=lambda entry: entry[1]):
        if should_stop():
            return None
        is_scan = _is_scan(connector, item)
        if is_scan is not None:
            sample[item.path] = is_scan
    listing.seek(0)
    return Look(listing, found, sample, reasons)


def read_listing(file: BinaryIO) -> Iterator[Listed]:
    with gzip.open(file, "rt", encoding="utf-8") as lines:
        for line in lines:
            yield Listed(*json.loads(line))


def measure(listed: Iterable[Listed], sample: Mapping[str, bool], rules: Rules) -> Scope:
    """Counts what the rules let in."""
    scope = Scope()
    for entry in listed:
        if not rules.wants(entry.path):
            scope.left_out += 1
            if len(scope.left_out_examples) < EXAMPLES:
                scope.left_out_examples.append(entry.path)
            continue
        scope.files += 1
        scope.size_bytes += entry.size or 0
        scope.without_size += entry.size is None
        if entry.problem is not None:
            scope.skipped[entry.problem] += 1
            continue
        kind = guess_from_name(entry.path)
        of_type = scope.types.setdefault(kind, OfType(kind))
        of_type.files += 1
        of_type.size_bytes += entry.size or 0
    wanted = [is_scan for path, is_scan in sample.items() if rules.wants(path)]
    scope.sampled, scope.sampled_scans = len(wanted), sum(wanted)
    return scope


def type_label(media_type: str) -> str:
    return "Other types" if media_type == UNKNOWN else label(media_type)


def _known_problem(item: SourceItem, max_bytes: int) -> Problem | None:
    if item.problem is not None:
        return item.problem
    if item.size == 0:
        return problems.empty()
    if item.size is not None and item.size > max_bytes:
        return problems.too_large(item.size, max_bytes)
    return None


def _is_for_sample(item: SourceItem) -> bool:
    return (item.size or 0) <= SAMPLE_BYTES and guess_from_name(item.path) == PDF


def _choose(chosen: list[tuple[int, str, SourceItem]], item: SourceItem) -> None:
    """Keeps the files with the smallest digests of their names: an even choice from all folders
    that comes out the same each time."""
    order = -int.from_bytes(hashlib.sha256(item.path.encode()).digest()[:8])
    entry = (order, item.id, item)
    if len(chosen) < SAMPLE:
        heapq.heappush(chosen, entry)
    elif order > chosen[0][0]:
        heapq.heapreplace(chosen, entry)


def _is_scan(connector: Connector, item: SourceItem) -> bool | None:
    try:
        with fetch(connector, item, max_bytes=SAMPLE_BYTES) as content:
            if content.detected.media_type != PDF or content.detected.problem is not None:
                return None
            return looks_scanned(content.file)
    except (ItemProblemError, ConnectionProblemError):
        return None
