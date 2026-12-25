"""Looks at each page of a PDF before Docling reads it.

A page can lie. It can be scanned on its side or crooked, or hold text that is not what a reader sees: a
wrong text behind a scan, or a font that names the wrong letters. Such a page is replaced by an
upright picture of itself, and Docling then reads it with OCR.
"""

# mypy: disable-error-code="import-not-found,import-untyped,misc,no-any-return"

from __future__ import annotations

import io
import math
from collections.abc import Callable, Sequence
from ctypes import byref, c_int
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pypdfium2
import pypdfium2.raw as pdfium
from ocr import Line, Reader
from PIL import Image, ImageOps, ImageSequence

MIN_LETTERS = 20
"""A page with less text than this is treated as a page without text (proposed)."""
CHECKED_LINES = 5
SURE = 0.9
"""Only lines that OCR reads with this confidence can prove that the text is wrong (proposed)."""
SAME = 0.6
"""Below this share of equal letters, two lines are different texts (proposed)."""
PICTURE_SCALE = 3.0
"""216 dots per inch, the same as Docling uses for OCR."""
MAX_SIDE = 4500
CROOKED = 0.4
"""Lines that lean less than this, in degrees, are level enough (proposed)."""


@dataclass
class PageCheck:
    number: int
    width: float
    height: float
    """In points, as a reader sees the page."""
    has_text: bool = False
    as_picture: bool = False
    turn: float = 0.0
    """Degrees against the clock that make the lines of the page level."""
    agreement: float | None = None
    """How much of the text on the checked lines is also in the picture. None when nobody can say."""
    note: str | None = None


def check_pages(
    path: Path, reader: Reader, limit: int, *, force: bool, finished: Callable[[], None]
) -> tuple[list[PageCheck], int]:
    """Returns one check for each page up to the limit, and how many pages the file has."""
    checks = []
    with pypdfium2.PdfDocument(path) as document:
        document.init_forms()
        count = len(document)
        for index in range(min(count, limit)):
            page = document[index]
            checks.append(_check(page, index + 1, reader, force=force))
            page.close()
            finished()
    return checks, count


def _check(page: pypdfium2.PdfPage, number: int, reader: Reader, *, force: bool) -> PageCheck:
    width, height = page.get_size()
    check = PageCheck(number, width, height)
    lines = [] if force else _visible_lines(page)
    letters = sum(len(text) for text, _ in lines)
    if letters >= MIN_LETTERS:
        check.has_text = True
        check.agreement = _compare(page, lines, reader)
        if check.agreement is None or check.agreement >= SAME:
            return check
        check.as_picture = True
        check.has_text = False
        check.note = (
            "The text inside the file is not what the page shows, so the page was read with OCR."
        )
    elif force:
        check.as_picture = True
    if check.as_picture or _has_picture(page):
        check.turn = _find_turn(render(page, 1.5), reader)
        check.as_picture = check.as_picture or check.turn != 0
    return check


def render(page: pypdfium2.PdfPage, scale: float) -> Image.Image:
    scale = min(scale, MAX_SIDE / max(page.get_size()))
    return page.render(scale=scale, may_draw_forms=True).to_pil().convert("RGB")


def _visible_lines(page: pypdfium2.PdfPage) -> list[tuple[str, tuple[float, ...]]]:
    """Text and place of each line that is painted. Text behind a scan is not painted."""
    modes = {
        pdfium.FPDFTextObj_GetTextRenderMode(item.raw)
        for item in page.get_objects(filter=[pdfium.FPDF_PAGEOBJ_TEXT], max_depth=8)
    }
    unpainted = {pdfium.FPDF_TEXTRENDERMODE_INVISIBLE, pdfium.FPDF_TEXTRENDERMODE_CLIP}
    if modes and modes <= unpainted:
        return []
    text = page.get_textpage()
    try:
        places = [text.get_rect(index) for index in range(text.count_rects())]
        found = [(text.get_text_bounded(*place).strip(), place) for place in places]
    finally:
        text.close()
    return [(line, place) for line, place in found if line]


def _has_picture(page: pypdfium2.PdfPage) -> bool:
    return any(page.get_objects(filter=[pdfium.FPDF_PAGEOBJ_IMAGE], max_depth=8))


def _compare(
    page: pypdfium2.PdfPage, lines: Sequence[tuple[str, tuple[float, ...]]], reader: Reader
) -> float | None:
    """Reads a few lines from the picture and compares them with the text in the file."""
    long = [line for line in lines if sum(map(str.isalnum, line[0])) >= 8 and reader.knows(line[0])]
    if not long:
        return None
    steps = np.linspace(0, len(long) - 1, min(CHECKED_LINES, len(long)))
    image = render(page, PICTURE_SCALE)
    same = total = 0.0
    for text, place in (long[round(step)] for step in steps):
        box = _pixels(page, place, image)
        seen = reader.read(image.crop(box)) if box else Line("", 0.0)
        if seen.confidence < SURE:
            continue
        share = similarity(text, seen.text)
        same += share * len(text)
        total += len(text)
    return same / total if total else None


def _pixels(
    page: pypdfium2.PdfPage, place: tuple[float, ...], image: Image.Image
) -> tuple[int, int, int, int] | None:
    """From the coordinates of the PDF to the picture, with a small margin around the line."""
    left, bottom, right, top = place
    corners = []
    for x, y in ((left, top), (right, bottom)):
        corners.append(to_device(page, image.size, x, y))
    (x0, y0), (x1, y1) = corners
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    if x1 - x0 < 8 or y1 - y0 < 6 or y1 - y0 > x1 - x0:
        return None
    margin = max(3, (y1 - y0) // 4)
    return (
        max(0, x0 - margin),
        max(0, y0 - margin),
        min(image.width, x1 + margin),
        min(image.height, y1 + margin),
    )


def to_device(
    page: pypdfium2.PdfPage, size: tuple[int, int], x: float, y: float
) -> tuple[int, int]:
    px, py = c_int(), c_int()
    pdfium.FPDF_PageToDevice(page.raw, 0, 0, size[0], size[1], 0, x, y, byref(px), byref(py))
    return px.value, py.value


def similarity(one: str, other: str) -> float:
    """Share of equal letters and digits, from 0 to 1. Case and spaces do not count."""
    a = [letter for letter in one.casefold() if letter.isalnum()]
    b = [letter for letter in other.casefold() if letter.isalnum()]
    if not a or not b:
        return float(a == b)
    row = list(range(len(b) + 1))
    for i, letter in enumerate(a, 1):
        before, row[0] = row[0], i
        for j, seen in enumerate(b, 1):
            before, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, before + (letter != seen))
    return 1 - row[-1] / max(len(a), len(b))


def _find_turn(image: Image.Image, reader: Reader) -> float:
    """How far the page has to be turned so that its lines can be read."""
    boxes = sorted(reader.find(image), key=lambda box: -np.ptp(box, axis=0).max())
    if not boxes:
        return 0.0
    sizes = [np.ptp(box, axis=0) for box in boxes]
    standing = sum(max(size) for size in sizes if size[1] > 1.5 * size[0])
    lying = sum(max(size) for size in sizes if size[0] > 1.5 * size[1])
    turns = (90, 270) if standing > lying else (0, 180)
    crops = [_cut(image, box) for box in boxes[:6]]
    scores = {
        turn: sum(_score(reader.read(crop.rotate(turn, expand=True))) for crop in crops)
        for turn in turns
    }
    # An upright page stays as it is unless the other way is clearly better.
    turn = turns[1] if scores[turns[1]] > 1.15 * scores[turns[0]] else turns[0]
    lean = _lean(boxes)
    return turn + lean if abs(lean) >= CROOKED else float(turn)


def _lean(boxes: Sequence[np.ndarray]) -> float:
    """By how many degrees the lines go down to the right. Half of the text leans less than this."""
    edges = []
    for box in boxes:
        along, down = box[1] - box[0], box[3] - box[0]
        x, y = max(along, down, key=lambda edge: float(np.hypot(*edge)))
        length = math.hypot(x, y)
        angle = (math.degrees(math.atan2(y, x)) + 45) % 90 - 45
        edges.append((angle, length))
    half = sum(length for _, length in edges) / 2
    for angle, length in sorted(edges):
        half -= length
        if half <= 0:
            return angle
    return 0.0


def _cut(image: Image.Image, box: np.ndarray) -> Image.Image:
    return image.crop((*box.min(axis=0).astype(int), *(box.max(axis=0).astype(int) + 1)))


def _score(line: Line) -> float:
    return line.confidence * min(len(line.text), 40)


def turned(size: tuple[float, float], turn: float) -> tuple[float, float]:
    """The size of a page that holds the whole old page after the turn."""
    sin, cos = abs(math.sin(math.radians(turn))), abs(math.cos(math.radians(turn)))
    return size[0] * cos + size[1] * sin, size[0] * sin + size[1] * cos


Box = tuple[float, float, float, float]


def back(box: Box, check: PageCheck) -> Box:
    """From the level page to the page as it is stored. Fractions, from the top left corner."""
    if not check.turn:
        return box
    width, height = turned((check.width, check.height), check.turn)
    sin, cos = math.sin(math.radians(check.turn)), math.cos(math.radians(check.turn))
    points = []
    for across, down in ((0, 1), (2, 1), (0, 3), (2, 3)):
        x, y = (box[across] - 0.5) * width, (box[down] - 0.5) * height
        points.append(
            (
                min(1.0, max(0.0, (x * cos - y * sin) / check.width + 0.5)),
                min(1.0, max(0.0, (x * sin + y * cos) / check.height + 0.5)),
            )
        )
    across_all, down_all = zip(*points, strict=True)
    return min(across_all), min(down_all), max(across_all), max(down_all)


def replace_pages(source: Path, checks: Sequence[PageCheck], target: Path) -> None:
    """Writes the PDF again, with a picture in place of each page whose text cannot be used."""
    with pypdfium2.PdfDocument(source) as old, pypdfium2.PdfDocument.new() as new:
        old.init_forms()
        for check in checks:
            if not check.as_picture:
                new.import_pages(old, [check.number - 1])
                continue
            page = old[check.number - 1]
            image = render(page, PICTURE_SCALE).rotate(
                check.turn, Image.Resampling.BICUBIC, expand=True, fillcolor="white"
            )
            page.close()
            _add_picture(new, image, turned((check.width, check.height), check.turn))
        new.save(target)


def _add_picture(
    document: pypdfium2.PdfDocument, image: Image.Image, size: tuple[float, float]
) -> None:
    data = io.BytesIO()
    image.convert("RGB").save(data, "JPEG", quality=92)
    data.seek(0)
    page = document.new_page(*size)
    picture = pypdfium2.PdfImage.new(document)
    picture.load_jpeg(data, inline=True)
    picture.set_matrix(pypdfium2.PdfMatrix().scale(*size))
    page.insert_obj(picture)
    page.gen_content()
    page.close()


def pictures_to_pdf(source: Path, target: Path, limit: int, *, save: bool) -> tuple[int, list[str]]:
    """Makes a PDF with one page for each picture in the file, and says how many there are.

    `save` also writes each picture as a PNG, for types that a browser cannot show.
    """
    saved = []
    with Image.open(source) as image, pypdfium2.PdfDocument.new() as document:
        count = getattr(image, "n_frames", 1)
        for index, frame in enumerate(ImageSequence.Iterator(image)):
            if index >= limit:
                break
            dpi = float(frame.info.get("dpi", (0, 0))[0])
            dpi = dpi if 60 <= dpi <= 1200 else 150.0
            upright = _by_exif(frame).convert("RGB")
            if save:
                saved.append(str(target.with_suffix(f".{index + 1}.png")))
                upright.save(saved[-1])
            size = (upright.width * 72 / dpi, upright.height * 72 / dpi)
            upright.thumbnail((MAX_SIDE, MAX_SIDE))
            _add_picture(document, upright, size)
        document.save(target)
    return count, saved


def _by_exif(image: Image.Image) -> Image.Image:
    return ImageOps.exif_transpose(image) or image


def best_language(path: Path, readers: Sequence[Reader]) -> str:
    """Tries the models on the first page that has no text of its own, and takes the surest."""
    with pypdfium2.PdfDocument(path) as document:
        for page in document:
            if _visible_lines(page):
                continue
            image = render(page, 2)
            boxes = sorted(readers[0].find(image), key=lambda box: -np.ptp(box[:, 0]))[:6]
            if not boxes:
                continue
            crops = [_cut(image, box) for box in boxes]
            return max(readers, key=lambda r: sum(_score(r.read(crop)) for crop in crops)).language
    return readers[0].language
