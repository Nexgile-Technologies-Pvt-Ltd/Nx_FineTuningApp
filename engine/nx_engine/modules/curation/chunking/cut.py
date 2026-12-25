"""The two ways to cut: by section heading, and by a window of fixed size."""

from __future__ import annotations

import hashlib
import json
import re
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from nx_engine.contracts.curation import ChunkKind

from .sentences import split_sentences
from .tokens import ESTIMATE, TokenCounter, estimate_tokens

MIN_SIZE = 50
MAX_SIZE = 8000

#: Raise this when the cutting changes, so that new chunks get new IDs.
CUTTER_VERSION = "1"


class CutMethod(StrEnum):
    #: One chunk for each section. Longer sections are cut at a sentence.
    HEADINGS = "headings"
    #: Chunks of about the same size, cut at a sentence.
    WINDOW = "window"


class ChunkSettingsError(ValueError):
    """The settings cannot work. ``next_step`` says what would."""

    def __init__(self, detail: str, next_step: str) -> None:
        super().__init__(detail)
        self.detail = detail
        self.next_step = next_step


@dataclass(frozen=True, slots=True)
class ChunkSettings:
    method: CutMethod = CutMethod.HEADINGS
    #: Largest size of a chunk in tokens (800, proposed).
    size: int = 800
    #: Tokens that a chunk repeats from the end of the one before (80, proposed).
    overlap: int = 80
    #: A smaller rest joins its neighbour, which may then pass ``size`` by this much.
    #: ``None`` means a tenth of the size (proposed).
    smallest: int | None = None
    tokenizer: str = ESTIMATE

    def __post_init__(self) -> None:
        if not MIN_SIZE <= self.size <= MAX_SIZE:
            raise ChunkSettingsError(
                f"A chunk of {self.size:,} tokens is not possible.",
                f"Choose a size from {MIN_SIZE} to {MAX_SIZE:,} tokens.",
            )
        if self.overlap < 0:
            raise ChunkSettingsError("The overlap is less than zero.", "Choose 0 or more tokens.")
        if self.overlap >= self.size:
            raise ChunkSettingsError(
                f"The overlap of {self.overlap:,} tokens is as large as the chunk of "
                f"{self.size:,} tokens, so no chunk would hold anything new.",
                f"Choose an overlap of at most {self.size // 2:,} tokens.",
            )
        if self.overlap > self.size // 2:
            raise ChunkSettingsError(
                f"With an overlap of {self.overlap:,} of {self.size:,} tokens, more than half of "
                "each chunk would be a repeat.",
                f"Choose an overlap of at most {self.size // 2:,} tokens.",
            )
        if self.smallest is not None and not 0 <= self.smallest <= self.size // 2:
            raise ChunkSettingsError(
                f"The smallest chunk cannot have {self.smallest:,} tokens.",
                f"Choose from 0 to {self.size // 2:,} tokens.",
            )
        if self.tokenizer != ESTIMATE:
            raise ChunkSettingsError(
                f"The token counter “{self.tokenizer}” is not known.", f"Use “{ESTIMATE}”."
            )

    @property
    def smallest_size(self) -> int:
        return self.size // 10 if self.smallest is None else self.smallest

    def as_dict(self) -> dict[str, str | int]:
        return {
            "method": str(self.method),
            "size": self.size,
            "overlap": self.overlap,
            "smallest": self.smallest_size,
            "tokenizer": self.tokenizer,
        }

    @property
    def version(self) -> str:
        """Equal settings give an equal version."""
        content = json.dumps({"cutter": CUTTER_VERSION, **self.as_dict()}, sort_keys=True)
        return hashlib.sha256(content.encode()).hexdigest()[:16]


class BlockKind(StrEnum):
    HEADING = "heading"
    TEXT = "text"
    LIST_ITEM = "list_item"
    TABLE = "table"
    #: A page header or footer that repeats. It is left out.
    REPEATED = "repeated"


@dataclass(frozen=True, slots=True)
class Block:
    """A passage of the redacted text, in reading order."""

    kind: BlockKind
    start: int
    end: int
    #: Headings above this block. A heading does not count itself.
    heading_path: tuple[str, ...] = ()
    #: Lines at the top of a table that hold the headers.
    header_lines: int = 0


@dataclass(frozen=True, slots=True)
class CutDocument:
    text: str
    blocks: tuple[Block, ...]
    #: Ranges that must stay in one piece, such as the labels of redacted values.
    whole: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True, slots=True)
class Cut:
    """One chunk, as ranges of the redacted text."""

    #: The new text of this chunk, in order. A left-out page footer makes a gap.
    ranges: tuple[tuple[int, int], ...]
    text: str
    #: Characters at the start of ``text`` that stand in an earlier chunk as well.
    repeated_chars: int
    tokens: int
    heading_path: tuple[str, ...]
    kind: ChunkKind

    @property
    def start(self) -> int:
        return self.ranges[0][0]

    @property
    def end(self) -> int:
        return self.ranges[-1][1]


@dataclass(frozen=True, slots=True)
class CutResult:
    cuts: tuple[Cut, ...]
    #: Repeated page headers and footers.
    left_out: tuple[tuple[int, int], ...] = ()
    #: The user asked for headings, and the document has none.
    fell_back_to_window: bool = False


@dataclass(frozen=True, slots=True)
class _Unit:
    """The smallest piece that is not cut any further."""

    start: int
    end: int
    kind: BlockKind
    tokens: int
    path: tuple[str, ...]
    #: Nearest heading above, to repeat it on the next part of a long section.
    heading: str = ""
    #: Header lines of the table that this row belongs to, when it is not the first part.
    table_header: str = ""


@dataclass
class _Draft:
    units: list[_Unit]
    prefix: str = ""


def cut(
    document: CutDocument, settings: ChunkSettings, count: TokenCounter = estimate_tokens
) -> CutResult:
    """Cut one document."""
    blocks = tuple(_with_gaps(document))
    left_out = tuple((b.start, b.end) for b in blocks if b.kind is BlockKind.REPEATED)
    kept = [b for b in blocks if b.kind is not BlockKind.REPEATED]
    has_headings = any(b.kind is BlockKind.HEADING for b in kept)
    by_heading = settings.method is CutMethod.HEADINGS and has_headings
    cutter = _Cutter(document, settings, count)
    drafts: list[_Draft] = []
    for section in _sections(kept) if by_heading else [kept]:
        drafts += cutter.pack(section)
    if by_heading:
        drafts = cutter.join_small_sections(drafts)
    return CutResult(
        cuts=tuple(cutter.finish(draft) for draft in drafts),
        left_out=left_out,
        fell_back_to_window=settings.method is CutMethod.HEADINGS and not has_headings,
    )


def _with_gaps(document: CutDocument) -> Iterator[Block]:
    """The blocks, plus text that no block covers. Nothing may get lost."""
    position = 0
    path: tuple[str, ...] = ()
    for block in sorted(document.blocks, key=lambda b: (b.start, b.end)):
        yield from _gap(document.text, position, block.start, path)
        start = max(block.start, position)
        if document.text[start : block.end].strip():
            yield replace(block, start=start)
        position = max(position, block.end)
        path = block.heading_path
    yield from _gap(document.text, position, len(document.text), path)


def _gap(text: str, start: int, end: int, path: tuple[str, ...]) -> Iterator[Block]:
    if start < end and text[start:end].strip():
        yield Block(BlockKind.TEXT, start, end, path)


def _sections(blocks: Sequence[Block]) -> Iterator[list[Block]]:
    """A section is a heading, or several in a row, with everything up to the next one."""
    section: list[Block] = []
    for block in blocks:
        has_body = any(b.kind is not BlockKind.HEADING for b in section)
        if block.kind is BlockKind.HEADING and has_body:
            yield section
            section = []
        section.append(block)
    if section:
        yield section


class _Cutter:
    def __init__(self, document: CutDocument, settings: ChunkSettings, count: TokenCounter) -> None:
        self._text = document.text
        self._size = settings.size
        self._overlap = settings.overlap
        self._smallest = settings.smallest_size
        self._count = count
        self._whole = sorted(document.whole)
        self._whole_starts = [start for start, _ in self._whole]

    # ---- From blocks to units ----------------------------------------------------------

    def _units(self, blocks: Sequence[Block]) -> Iterator[_Unit]:
        heading = ""
        for block in blocks:
            if block.kind is BlockKind.HEADING:
                heading = self._text[block.start : block.end].strip()
            elif not heading and block.heading_path:
                heading = block.heading_path[-1]
            # A heading that fills the chunk by itself is not worth repeating.
            shown = heading if self._count(heading) <= self._size // 4 else ""
            path = block.heading_path
            if block.kind is BlockKind.HEADING:
                path = (*path, heading)
            whole = _Unit(
                block.start,
                block.end,
                block.kind,
                self._tokens(block.start, block.end),
                path,
                shown,
            )
            # Leave room for the heading, or it would end up in a chunk of its own.
            is_heading = block.kind is BlockKind.HEADING
            room = self._size - (0 if is_heading else self._count(shown))
            if whole.tokens <= room and block.kind is not BlockKind.TEXT:
                yield whole
            elif block.kind is BlockKind.TABLE:
                yield from self._rows(block, whole)
            else:
                yield from self._pieces(whole, room)

    def _rows(self, block: Block, whole: _Unit) -> Iterator[_Unit]:
        lines = _lines(self._text, block.start, block.end)
        header_end = lines[min(block.header_lines, len(lines) - 1)][0]
        header = self._text[block.start : header_end].strip()
        if self._count(header) > self._size // 2:
            header = ""  # it would leave no room for the rows
        room = self._size - self._count(header) - self._count(whole.heading)
        for start, end in lines:
            row = replace(
                whole,
                start=start,
                end=end,
                tokens=self._tokens(start, end),
                table_header=header if start >= header_end else "",
            )
            if row.tokens <= room:
                yield row
            else:
                yield from self._pieces(row, room)

    def _pieces(self, unit: _Unit, room: int) -> Iterator[_Unit]:
        """Cut at sentences, and a sentence that is too long at words."""
        text = self._text[unit.start : unit.end]
        for start, end in self._keep_whole(split_sentences(text), unit.start):
            sentence = replace(unit, start=start, end=end, tokens=self._tokens(start, end))
            if sentence.tokens <= room:
                yield sentence
            else:
                # Leave room for the overlap too, because nothing else can be repeated here.
                yield from self._word_pieces(sentence, max(room - self._overlap, room // 4))

    def _word_pieces(self, unit: _Unit, room: int) -> Iterator[_Unit]:
        words = [
            (match.start(), match.end())
            for match in re.finditer(r"\S+\s*|\s+", self._text[unit.start : unit.end])
        ]
        start = unit.start
        tokens = 0
        position = unit.start
        for begin, end in self._keep_whole(words, unit.start):
            for part_start, part_end in self._short_parts(begin, end, room):
                size = self._tokens(part_start, part_end)
                if tokens and tokens + size > room:
                    yield replace(unit, start=start, end=position, tokens=tokens)
                    start, tokens = position, 0
                tokens += size
                position = part_end
        if position > start:
            yield replace(unit, start=start, end=position, tokens=tokens)

    def _short_parts(self, start: int, end: int, room: int) -> Iterator[tuple[int, int]]:
        """A word can be longer than a chunk, for example encoded data or Japanese text."""
        if self._tokens(start, end) <= room or (start, end) in self._whole:
            yield start, end
            return
        middle = (start + end) // 2
        index = bisect_right(self._whole_starts, middle) - 1
        if index >= 0 and self._whole[index][0] < middle < self._whole[index][1]:
            left, right = self._whole[index]
            middle = left if left > start else right
        if not start < middle < end:
            yield start, end
            return
        yield from self._short_parts(start, middle, room)
        yield from self._short_parts(middle, end, room)

    def _keep_whole(
        self, ranges: Sequence[tuple[int, int]], shift: int
    ) -> Iterator[tuple[int, int]]:
        """Join ranges whose border lies inside a label such as ``[PERSON 7Q2MX4KD]``."""
        waiting: tuple[int, int] | None = None
        for start, end in ranges:
            begin = waiting[0] if waiting else start + shift
            stop = end + shift
            index = bisect_right(self._whole_starts, stop - 1) - 1
            if index >= 0 and self._whole[index][0] < stop < self._whole[index][1]:
                waiting = (begin, stop)
                continue
            waiting = None
            yield begin, stop
        if waiting:
            yield waiting

    # ---- From units to chunks ----------------------------------------------------------

    def pack(self, blocks: Sequence[Block]) -> list[_Draft]:
        """Fill chunks one after the other."""
        drafts: list[_Draft] = []
        current: list[_Unit] = []
        prefix = ""
        used = 0
        for unit in self._units(blocks):
            if not self._text[unit.start : unit.end].strip():
                continue
            if current and used + unit.tokens > self._size:
                carried = self._headings_at_end(current, self._size - unit.tokens)
                drafts.append(_Draft(current, prefix))
                prefix = self._prefix(current, carried[0] if carried else unit, unit)
                current = carried
                used = self._count(prefix) + sum(u.tokens for u in carried)
            current.append(unit)
            used += unit.tokens
        if current:
            drafts.append(_Draft(current, prefix))
        if len(drafts) > 1 and self._own(drafts[-1]) < self._smallest:
            last = drafts.pop()
            drafts[-1].units += last.units
        return drafts

    def join_small_sections(self, drafts: Sequence[_Draft]) -> list[_Draft]:
        """Join a tiny section with the next one, or else with the one before."""
        joined: list[_Draft] = []
        for draft in drafts:
            before = joined[-1] if joined else None
            if before and not draft.prefix:
                sum_of_both = self._own(before) + self._own(draft) + self._count(before.prefix)
                if self._own(before) < self._smallest and sum_of_both <= self._size:
                    before.units += draft.units
                    continue
                if (
                    self._own(draft) < self._smallest
                    and sum_of_both <= self._size + self._smallest
                    and _related(before, draft)
                ):
                    before.units += draft.units
                    continue
            joined.append(draft)
        return joined

    def finish(self, draft: _Draft) -> Cut:
        ranges: list[tuple[int, int]] = []
        for unit in draft.units:
            if ranges and not self._text[ranges[-1][1] : unit.start].strip():
                ranges[-1] = (ranges[-1][0], unit.end)
            else:
                ranges.append((unit.start, unit.end))
        ranges = [self._trim(start, end) for start, end in ranges]
        own = "\n\n".join(self._text[start:end] for start, end in ranges)
        text = draft.prefix + own
        body = [unit for unit in draft.units if unit.kind is not BlockKind.HEADING]
        return Cut(
            ranges=tuple(ranges),
            text=text,
            repeated_chars=len(draft.prefix),
            tokens=max(1, self._count(text)),
            heading_path=_common_path([unit.path for unit in body or draft.units]),
            kind=_kind_of(draft.units),
        )

    def _prefix(self, before: Sequence[_Unit], first: _Unit, unit: _Unit) -> str:
        """What the next chunk repeats: heading, then table header or overlap."""
        if first.kind is BlockKind.HEADING:
            return ""  # it starts with its own heading
        room = self._size - unit.tokens
        parts = []
        if first.heading and self._count(first.heading) <= room:
            parts.append(first.heading)
            room -= self._count(first.heading)
        prefix = "".join(f"{part}\n\n" for part in parts)
        if first.table_header:
            return f"{prefix}{first.table_header}\n"
        if first.kind is BlockKind.TABLE:
            return prefix
        repeated = self._tail(before, min(self._overlap, room))
        if not repeated:
            return prefix
        gap = self._text[before[-1].end - 1 : first.start]
        return f"{prefix}{repeated}{chr(10) * 2 if chr(10) in gap else ' '}"

    def _tail(self, units: Sequence[_Unit], most: int) -> str:
        """The last sentences, or at least the last words, that fit into the overlap."""
        if most <= 0 or units[-1].kind not in (BlockKind.TEXT, BlockKind.LIST_ITEM):
            return ""
        start = end = units[-1].end
        tokens = 0
        for unit in reversed(units):
            if unit.kind not in (BlockKind.TEXT, BlockKind.LIST_ITEM):
                break
            if tokens + unit.tokens > most or self._text[unit.end : start].strip():
                break
            tokens += unit.tokens
            start = unit.start
        if start == end:
            last = units[-1]
            for match in reversed(list(re.finditer(r"\S+", self._text[last.start : last.end]))):
                begin = last.start + match.start()
                if self._tokens(begin, end) > most:
                    break
                start = begin
            index = bisect_right(self._whole_starts, start) - 1
            if index >= 0 and self._whole[index][0] < start < self._whole[index][1]:
                start = self._whole[index][1]
        return self._text[start:end].strip()

    @staticmethod
    def _headings_at_end(units: list[_Unit], room: int) -> list[_Unit]:
        """Take headings off the end, because a heading belongs to the text below it."""
        first = len(units)
        while first > 1 and units[first - 1].kind is BlockKind.HEADING:
            room -= units[first - 1].tokens
            if room < 0:
                break  # many long headings in a row
            first -= 1
        carried = units[first:]
        del units[first:]
        return carried

    def _own(self, draft: _Draft) -> int:
        return sum(unit.tokens for unit in draft.units)

    def _tokens(self, start: int, end: int) -> int:
        return self._count(self._text[start:end])

    def _trim(self, start: int, end: int) -> tuple[int, int]:
        piece = self._text[start:end]
        return start + len(piece) - len(piece.lstrip()), start + len(piece.rstrip())


def _lines(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """The rows of a table with their line breaks."""
    lines = []
    for match in re.finditer(r"[^\n]*\n|[^\n]+", text[start:end]):
        lines.append((start + match.start(), start + match.end()))
    return lines


def _common_path(paths: Sequence[tuple[str, ...]]) -> tuple[str, ...]:
    common = paths[0]
    for path in paths[1:]:
        length = 0
        for left, right in zip(common, path, strict=False):
            if left != right:
                break
            length += 1
        common = common[:length]
    return common


def _related(left: _Draft, right: _Draft) -> bool:
    """Both stand below the same parent heading, or one stands below the other."""
    a, b = left.units[-1].path, right.units[0].path
    return a[:-1] == b[:-1] or a == b[: len(a)] or b == a[: len(b)]


def _kind_of(units: Sequence[_Unit]) -> ChunkKind:
    kinds = {unit.kind for unit in units if unit.kind is not BlockKind.HEADING}
    if kinds == {BlockKind.TABLE}:
        return ChunkKind.TABLE
    if kinds == {BlockKind.LIST_ITEM}:
        return ChunkKind.LIST
    return ChunkKind.TEXT
