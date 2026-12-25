"""PDF files with their own text: lines, paragraphs, headings and simple tables, by their places."""

from __future__ import annotations

import re
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from ctypes import byref, c_double
from dataclasses import dataclass, field, replace
from typing import Any, BinaryIO

import pypdfium2.raw as pdfium  # type: ignore[import-untyped]

from nx_engine.modules.sources.parsers import ReadSettings
from nx_engine.modules.sources.parsing.found import GridTable, Item, Place, a_page, an_item
from nx_engine.modules.sources.parsing.reader.direction import RIGHT_TO_LEFT, as_read
from nx_engine.modules.sources.parsing.reader.forms import fields_of, to_device
from nx_engine.modules.sources.parsing.simple import text_confidence
from nx_engine.modules.sources.pdfium import FEWEST_LETTERS, open_pdf

HOLD_SECONDS = 1.0
"""PDFium does one thing at a time, and the screen draws its pages with it as well. So others get
their turn after this time (proposed)."""
HEADING = 1.15
"""Letters that are this much larger than those of the text belong to a heading (proposed)."""
GAP = 1.2
"""A space this wide, as a share of the height of the letters, separates two columns (proposed)."""
LINE_GAP = 1.25
"""Lines this much further apart than usual belong to two paragraphs (proposed)."""
SENTENCE = 6
"""A line with this many words tells more about the usual letters than the cells of a table."""
SHORT = 0.85
"""A line that ends before this share of the width of the text can be the last one of a paragraph."""
LARGE_PICTURE = 0.3
"""A picture on this share of the page can hold text that matters (proposed)."""

_UNPAINTED = {pdfium.FPDF_TEXTRENDERMODE_INVISIBLE, pdfium.FPDF_TEXTRENDERMODE_CLIP}
_FINE = 100
"""PDFium gives whole numbers, so a point is this many of its steps."""
_FAR = 1000
_RIGHT = re.compile(f"[{RIGHT_TO_LEFT}]")
_NO_SPACES = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]")
_POINT = re.compile(r"(?:[•◦▪‣·●○■□]|\(?(?:\d{1,3}|[a-zA-Z])[.)])\s+\S")
_DASH = re.compile(r"[–—-]\s+\S")
"""The mark of a list, or just a dash in a sentence that goes on."""
_BROKEN_WORD = "\u0002"
"""What PDFium gives for the hyphen at the end of a line. It says nothing of the end itself."""
_PRIVATE = re.compile("[\ue000-\uf8ff]")
_BULLETS = str.maketrans(dict.fromkeys("\uf0b7\uf0a7\uf0d8\uf076\uf0a8", "•"))
"""The marks of lists in the fonts Symbol and Wingdings have no letters of their own."""
_END = re.compile(r"[.!?:;。！？؟]['\"”’)\]]*$")


@dataclass(slots=True)
class _Letter:
    text: str
    left: float
    right: float


@dataclass(slots=True)
class _Line:
    """Places are in points from the left and from the top of the page as a person sees it."""

    letters: list[_Letter]
    left: float
    top: float
    right: float
    bottom: float
    base: float
    size: float
    weight: int
    is_turned: bool
    """It runs up or down the page, such as a stamp in the margin."""
    text: str = ""

    @property
    def pieces(self) -> list[tuple[float, float, str]]:
        """What stands apart in the line, from left to right, such as the cells of a table."""
        found: list[list[_Letter]] = []
        for letter in sorted(self.letters, key=lambda one: one.left):
            if letter.text.isspace():
                if found:
                    found[-1].append(letter)
                continue
            seen = [one for one in found[-1] if not one.text.isspace()] if found else []
            if seen and letter.left - max(one.right for one in seen[-3:]) <= GAP * self.size:
                found[-1].append(letter)
            else:
                found.append([letter])
        return [(one[0].left, max(x.right for x in one), _text_of(one)) for one in found]


@dataclass(slots=True)
class PdfPage:
    number: int
    width: float
    height: float
    lines: list[_Line] = field(default_factory=list)
    note: str | None = None
    is_picture: bool = False
    """Also when there is text behind the picture, which the page does not show."""
    hidden: int = 0
    """Letters that the page does not show."""

    def box(self, lines: Sequence[_Line]) -> Place | None:
        if not self.width or not self.height:
            return None
        left, right = min(one.left for one in lines), max(one.right for one in lines)
        top, bottom = min(one.top for one in lines), max(one.bottom for one in lines)
        values = (left / self.width, top / self.height, right / self.width, bottom / self.height)
        x0, y0, x1, y1 = (min(1.0, max(0.0, value)) for value in values)
        return x0, y0, x1, y1


class _View:
    """From the coordinates of the file to the page as a person sees it, also when it is turned."""

    def __init__(self, page: Any) -> None:
        width, height = page.get_size()
        size = (max(1, round(width * _FINE)), max(1, round(height * _FINE)))
        self._x, self._y = to_device(page, size, 0, 0)
        right, up = to_device(page, size, _FAR, 0), to_device(page, size, 0, _FAR)
        self._steps = tuple(
            (end - start) / _FAR
            for end, start in zip((*right, *up), (self._x, self._y) * 2, strict=True)
        )

    def point(self, x: float, y: float) -> tuple[float, float]:
        ax, ay, bx, by = self._steps
        return (self._x + ax * x + bx * y) / _FINE, (self._y + ay * x + by * y) / _FINE

    def box(self, left: float, bottom: float, right: float, top: float) -> Place:
        (x0, y0), (x1, y1) = self.point(left, top), self.point(right, bottom)
        return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def read_pdf(
    file: BinaryIO, settings: ReadSettings, check: Callable[[int], None]
) -> dict[str, Any]:
    """``check`` is asked after each page, and raises an error to stop."""
    pages: list[PdfPage] = []
    with open_pdf(file) as document:
        count = len(document)
        fields = fields_of(document, settings.max_pages)
    wanted = min(count, settings.max_pages)
    while len(pages) < wanted:
        with open_pdf(file) as document:
            began = time.monotonic()
            while True:
                pages.append(read_page(document[len(pages)], len(pages) + 1))
                check(len(pages))
                if len(pages) >= wanted or time.monotonic() - began >= HOLD_SECONDS:
                    break
    notes = []
    if count > wanted:
        notes.append(
            f"The file has {count:,} pages. The first {wanted:,} were read, which is the limit."
        )
    shape = _Shape.of(pages)
    items = [item for page in pages for item in _items(page, shape)]
    return {
        "items": items,
        "pages": [_about(page) for page in pages],
        "fields": fields,
        "notes": notes,
    }


# From letters to lines


def read_page(page: Any, number: int) -> PdfPage:
    found = PdfPage(number, *page.get_size())
    view = _View(page)
    text = page.get_textpage()
    try:
        word: _Line | None = None  # What is added to now. It ends at each space.
        words: list[_Line] = []
        letters: list[_Letter] = []
        painted = True
        for index in range(text.count_chars()):
            letter = _letter(pdfium.FPDFText_GetUnicode(text.raw, index))
            if letter in "\r\n" or letter == _BROKEN_WORD:
                if letter == _BROKEN_WORD and letters:
                    letters.append(_Letter(letter, letters[-1].left, letters[-1].right))
                _end_line(found, letters, words)
                word, words, letters = None, [], []
                continue
            made_up = pdfium.FPDFText_IsGenerated(text.raw, index) == 1
            if letter.isspace() or made_up:
                if word is not None:
                    # Where the word ends: on its left when it is read from right to left.
                    end = word.left if _RIGHT.match(letters[-1].text) else word.right
                    if not made_up:
                        end = view.box(*text.get_charbox(index))[0]
                    letters.append(_Letter(" ", end, end))
                word = None
                continue
            if word is None:
                piece = pdfium.FPDFText_GetTextObject(text.raw, index)
                painted = pdfium.FPDFTextObj_GetTextRenderMode(piece) not in _UNPAINTED
            if not painted:
                found.hidden += 1
                continue
            left, top, right, bottom = view.box(*text.get_charbox(index))
            letters.append(_Letter(letter, left, right))
            if word is None:
                word = _Line([], left, top, right, bottom, *_font(text.raw, index, view))
                words.append(word)
            else:
                word.left, word.top = min(word.left, left), min(word.top, top)
                word.right, word.bottom = max(word.right, right), max(word.bottom, bottom)
        _end_line(found, letters, words)
    finally:
        text.close()
    seen = sum(letter.text.isalnum() for line in found.lines for letter in line.letters)
    picture = _picture_share(page)
    if seen < FEWEST_LETTERS and (found.hidden or picture > LARGE_PICTURE):
        found.is_picture = True
        found.note = (
            "This page is a picture, and this reader has no OCR. "
            "Read it again with the document reader."
        )
    elif picture > LARGE_PICTURE:
        found.note = "There is a large picture on this page. What it shows was not read."
    page.close()
    return found


def _letter(code: int) -> str:
    return chr(code) if 0 < code < 0x110000 and not 0xD800 <= code < 0xE000 else "\ufffd"


def _font(raw: Any, index: int, view: _View) -> tuple[float, float, int, bool]:
    """The line on which the letter stands, its size on the page, how thick it is, and whether it
    is turned."""
    x, y = c_double(), c_double()
    pdfium.FPDFText_GetCharOrigin(raw, index, byref(x), byref(y))
    size = pdfium.FPDFText_GetFontSize(raw, index)
    matrix = pdfium.FS_MATRIX()
    is_turned = False
    if pdfium.FPDFText_GetMatrix(raw, index, byref(matrix)):
        size *= max((matrix.c**2 + matrix.d**2) ** 0.5, 0.01)
        (x0, y0), (x1, y1) = view.point(0, 0), view.point(matrix.a, matrix.b)
        is_turned = abs(y1 - y0) > abs(x1 - x0)
    base, weight = view.point(x.value, y.value)[1], pdfium.FPDFText_GetFontWeight(raw, index)
    return base, size, weight, is_turned


def _end_line(page: PdfPage, letters: list[_Letter], words: list[_Line]) -> None:
    while letters and letters[-1].text.isspace():
        letters.pop()
    text = _text_of(letters)
    if not words or not text:
        return
    page.lines.append(
        _Line(
            letters,
            left=min(word.left for word in words),
            top=min(word.top for word in words),
            right=max(word.right for word in words),
            bottom=max(word.bottom for word in words),
            base=words[0].base,
            size=Counter(round(word.size, 1) for word in words).most_common(1)[0][0],
            weight=min(word.weight for word in words),  # One bold word makes no heading.
            is_turned=words[0].is_turned,
            text=text,
        )
    )


def _text_of(letters: Sequence[_Letter]) -> str:
    text = "".join(letter.text for letter in letters)
    if _RIGHT.search(text):
        # The order in the file is not reliable for these scripts. The places are.
        order = sorted(range(len(letters)), key=lambda at: (round(letters[at].left, 1), -at))
        text = as_read("".join(letters[at].text for at in order))
    text = _PRIVATE.sub("\ufffd", text.translate(_BULLETS))
    return " ".join(text.split())


def _picture_share(page: Any) -> float:
    width, height = page.get_size()
    largest = 0.0
    if not width or not height:
        return largest
    for picture in page.get_objects(filter=[pdfium.FPDF_PAGEOBJ_IMAGE], max_depth=4):
        left, bottom, right, top = picture.get_bounds()
        largest = max(largest, (right - left) * (top - bottom))
    return float(largest / (width * height))


def _about(page: PdfPage) -> dict[str, Any]:
    text = "".join(line.text for line in page.lines)
    if page.is_picture:
        method, confidence = "none", 0.0
    elif text:
        method, confidence = "text_layer", text_confidence(text)
    else:
        method, confidence = "none", 1.0
        page.note = page.note or "No text was found on this page."
    return a_page(
        page.number, page.width, page.height, method=method, confidence=confidence, note=page.note
    )


# From lines to passages


@dataclass(frozen=True, slots=True)
class _Shape:
    """What is usual in the document, to see what is not."""

    size: float
    weight: int
    pitch: float
    """From one line to the next, as a share of the size of the letters."""
    levels: tuple[float, ...]
    """The sizes of the headings, the largest first."""

    @classmethod
    def of(cls, pages: Sequence[PdfPage]) -> _Shape:
        sizes: Counter[float] = Counter()
        weights: Counter[int] = Counter()
        pitches: Counter[float] = Counter()
        for lines in ([line for line in page.lines if not line.is_turned] for page in pages):
            for line in lines:
                amount = len(line.text) * (100 if line.text.count(" ") >= SENTENCE - 1 else 1)
                sizes[line.size] += amount
                weights[line.weight] += amount
            for one, other in zip(lines, lines[1:], strict=False):
                pitch = (other.base - one.base) / one.size if one.size else 0.0
                if one.size == other.size and 0.9 < pitch < 2.5 and _ends_wide(one, other):
                    pitches[round(pitch, 1)] += 1
        size = sizes.most_common(1)[0][0] if sizes else 0.0
        larger = sorted((one for one in sizes if one >= HEADING * size), reverse=True)
        return cls(
            size=size,
            weight=weights.most_common(1)[0][0] if weights else 0,
            pitch=pitches.most_common(1)[0][0] if pitches else 1.2,
            levels=tuple(larger[:5]),
        )

    def level(self, line: _Line) -> int | None:
        if line.is_turned or len(line.text) > 200 or not any(map(str.isalpha, line.text)):
            return None
        if line.size >= HEADING * self.size:
            return next((at for at, one in enumerate(self.levels, 1) if line.size >= one), 6)
        is_bold = self.weight > 0 and line.weight >= 1.4 * self.weight
        if is_bold and line.size >= 0.95 * self.size and len(line.text.split()) <= 12:
            return None if _END.search(line.text) else len(self.levels) + 1
        return None


def _ends_wide(one: _Line, other: _Line) -> bool:
    """Both start at the same place, and the first is full: they are in one paragraph."""
    return abs(one.left - other.left) < one.size and one.right >= other.right - one.size


def _items(page: PdfPage, shape: _Shape) -> Iterator[Item]:
    at = 0
    lines = page.lines
    while at < len(lines):
        rows = _table_from(lines, at)
        if rows is None:
            end = _paragraph_end(lines, at, shape, _usual_width(lines, at))
            yield _paragraph(page, lines[at:end], shape)
            at = end
            continue
        end, table, columns = rows
        if columns is None:
            box = page.box(lines[at:end])
            yield an_item("table", page=page.number, box=box, table=table)
        else:
            for column in columns:
                part = PdfPage(page.number, page.width, page.height, column)
                yield from _items(part, shape)
        at = end


def _usual_width(lines: Sequence[_Line], at: int) -> float:
    """How wide a full line is in this column of the page."""
    here = lines[at]
    widths = sorted(
        line.right - line.left
        for line in lines
        if line.left < here.right and line.right > here.left and line.size == here.size
    )
    return widths[len(widths) * 3 // 4]


def _paragraph_end(lines: Sequence[_Line], start: int, shape: _Shape, width: float) -> int:
    end = start + 1
    level = shape.level(lines[start])
    while end < len(lines):
        before, line = lines[end - 1], lines[end]
        if shape.level(line) != level or abs(line.size - before.size) > 0.05 * before.size:
            break
        pitch = line.base - before.base
        near = 0.3 * line.size < pitch <= LINE_GAP * shape.pitch * line.size
        apart = line.left > before.right or line.right < before.left
        if not near or apart or (level is None and _POINT.match(line.text)):
            break
        is_short, ends = before.right - before.left < SHORT * width, _END.search(before.text)
        if level is None and (
            (ends and is_short) or (_DASH.match(line.text) and (ends or is_short))
        ):
            break
        end += 1
    return end


def _paragraph(page: PdfPage, lines: Sequence[_Line], shape: _Shape) -> Item:
    text = lines[0].text
    for line in lines[1:]:
        if text[-1] == _BROKEN_WORD:
            # "exam-ple" is one word. "MIT-licensed" and "2-way" keep the hyphen.
            is_one_word = text[-2:-1].islower() and line.text[0].islower()
            text = text[:-1] + ("" if is_one_word else "-") + line.text
        elif _NO_SPACES.match(text[-1]) and _NO_SPACES.match(line.text[0]):
            text += line.text
        else:
            text += f" {line.text}"
    text = text.replace(_BROKEN_WORD, "-")
    box, level = page.box(lines), shape.level(lines[0])
    if lines[0].is_turned:
        return an_item("other", text, page=page.number, box=box)
    is_long = len(text) > 200 or (len(text.split()) > 15 and _END.search(text))
    if level is not None and not is_long:
        return an_item("heading", text, page=page.number, box=box, level=level)
    kind = "list_item" if _POINT.match(text) or _DASH.match(text) else "paragraph"
    return an_item(kind, text, page=page.number, box=box)


type _Piece = tuple[float, float, str]


def _table_from(
    lines: Sequence[_Line], start: int
) -> tuple[int, dict[str, Any], list[list[_Line]] | None] | None:
    """Lines whose pieces stand under each other are the rows of a table.

    Text in two columns can look the same, when the file has it line by line. Then the third
    value has the lines of each column.
    """
    rows: list[list[_Piece]] = []
    columns: list[tuple[float, float]] = []
    end = start
    while end < len(lines):
        pieces = [] if lines[end].is_turned else lines[end].pieces
        joined = _columns([*columns, *((left, right) for left, right, _ in pieces)])
        if len(pieces) < 2 or (columns and not _fits(pieces, rows, joined)):
            break
        if rows and lines[end].base - lines[end - 1].base > 4 * lines[end].size:
            break
        rows.append(pieces)
        columns = joined
        end += 1
    if len(rows) < 2 or len(rows) * len(columns) < 6:
        return None
    words = [len(text.split()) for row in rows for _, _, text in row]
    if len(columns) <= 3 and len(rows) >= 6 and sum(words) / len(words) >= 5:
        return end, {}, _split(lines[start:end], columns)
    grid = GridTable()
    for number, row in enumerate(rows):
        grid.start_row()
        texts = {_column_of(piece, columns): piece[2].replace(_BROKEN_WORD, "-") for piece in row}
        for column in range(len(columns)):
            grid.add(texts.get(column, ""), is_header=number == 0)
    return end, grid.finish(), None


def _columns(spans: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    """Spans that touch each other are one column."""
    found: list[tuple[float, float]] = []
    for left, right in sorted(spans):
        if found and left < found[-1][1]:
            found[-1] = (found[-1][0], max(found[-1][1], right))
        else:
            found.append((left, right))
    return found


def _column_of(piece: _Piece, columns: Sequence[tuple[float, float]]) -> int:
    middle = (piece[0] + piece[1]) / 2
    return next(at for at, (left, right) in enumerate(columns) if left <= middle <= right)


def _fits(
    pieces: Sequence[_Piece],
    rows: Sequence[Sequence[_Piece]],
    columns: Sequence[tuple[float, float]],
) -> bool:
    """No column holds two pieces of one row."""
    return all(
        len({_column_of(piece, columns) for piece in row}) == len(row) for row in (*rows, pieces)
    )


def _split(lines: Sequence[_Line], columns: Sequence[tuple[float, float]]) -> list[list[_Line]]:
    found: list[list[_Line]] = [[] for _ in columns]
    for line in lines:
        for at, (left, right) in enumerate(columns):
            letters = [x for x in line.letters if left <= (x.left + x.right) / 2 <= right]
            text = _text_of(letters)
            if text:
                start, end = min(x.left for x in letters), max(x.right for x in letters)
                part = replace(line, letters=letters, left=start, right=end, text=text)
                found[at].append(part)
    if any(_RIGHT.search(line.text) for line in lines[:3]):
        found.reverse()
    return found
