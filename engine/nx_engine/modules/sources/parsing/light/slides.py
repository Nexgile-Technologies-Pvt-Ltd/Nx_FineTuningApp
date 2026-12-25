"""PowerPoint files: the texts of each slide with their places, and the tables."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from xml.etree.ElementTree import Element

from nx_engine.modules.sources.parsing.found import (
    GridTable,
    Item,
    Place,
    a_page,
    an_item,
)
from nx_engine.modules.sources.parsing.light.package import RELATION, Package
from nx_engine.modules.sources.parsing.light.word import about_pictures

A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
MAIN = "ppt/presentation.xml"
POINT = 12_700
"""PowerPoint counts in English Metric Units."""
TITLES = {"title", "ctrTitle"}
SMALL_PRINT = {"ftr", "hdr", "sldNum", "dt"}

type Move = tuple[float, float, float, float]
"""How the places in a group become places on the slide: x and y times a factor, plus a shift."""


def read_slides(package: Package, max_pages: int) -> dict[str, Any]:
    show = package.tree(MAIN)
    size = show.find(f"{P}sldSz")
    width, height = (float(size.get(k, 0)) if size is not None else 0.0 for k in ("cx", "cy"))
    parts = package.relations(MAIN)
    listed = [parts[key][1] for key in _slide_ids(show) if key in parts]
    items: list[Item] = []
    pages, pictures = [], 0
    for number, part in enumerate(listed[:max_pages], 1):
        slide = package.tree(part)
        note = "This slide is hidden in the file." if slide.get("show") == "0" else None
        found = list(_shapes(slide.find(f"{P}cSld/{P}spTree"), package, part, (1, 1, 0, 0)))
        # The file has the shapes in the order in which they were drawn.
        found.sort(key=lambda one: _reading_order(one[0], one[1], height))
        for item, place in found:
            item["parts"][0]["page"] = number
            item["parts"][0]["box"] = _share(place, width, height)
            items.append(item)
        for kind, target in package.relations(part).values():
            if kind == "notesSlide" and package.has(target):
                items += _speaker_notes(package.tree(target), number)
        pictures += sum(1 for _ in slide.iter(f"{P}pic"))
        method = (
            "text_layer" if any(item["parts"][0]["page"] == number for item in items) else "none"
        )
        pages.append(
            a_page(number, width / POINT, height / POINT, method=method, confidence=1.0, note=note)
        )
    notes = about_pictures(pictures)
    if len(listed) > max_pages:
        notes.append(
            f"The file has {len(listed):,} slides. "
            f"The first {max_pages:,} were read, which is the limit."
        )
    return {"items": items, "pages": pages, "notes": notes}


def _slide_ids(show: Element) -> Iterator[str]:
    for slide in show.iterfind(f"{P}sldIdLst/{P}sldId"):
        yield slide.get(f"{RELATION}id", "")


def _shapes(
    holder: Element | None, package: Package, part: str, move: Move
) -> Iterator[tuple[Item, Place | None]]:
    for shape in holder if holder is not None else ():
        name = shape.tag.rpartition("}")[2]
        if name == "grpSp":
            yield from _shapes(shape, package, part, _inside(shape, move))
        elif name == "sp":
            kind, order = _role(shape)
            place = _place(shape.find(f"{P}spPr/{A}xfrm"), move)
            if place is None and kind is not None:
                place = _place_in_layout(package, part, kind, order)
            for item in _texts(shape, kind):
                yield item, place
        elif name == "graphicFrame":
            table = shape.find(f"{A}graphic/{A}graphicData/{A}tbl")
            if table is not None and "".join(_words(table).split()):
                yield _table(table), _place(shape.find(f"{P}xfrm"), move)


def _role(shape: Element) -> tuple[str | None, str | None]:
    """What the layout of the slide uses this shape for."""
    holder = shape.find(f"{P}nvSpPr/{P}nvPr/{P}ph")
    return (holder.get("type", "obj"), holder.get("idx")) if holder is not None else (None, None)


def _texts(shape: Element, kind: str | None) -> list[Item]:
    body = shape.find(f"{P}txBody")
    if body is None:
        return []
    texts = [
        (" ".join(_words(paragraph).split()), _is_point(paragraph, kind))
        for paragraph in body.iterfind(f"{A}p")
    ]
    if kind in TITLES:
        title = " ".join(text for text, _ in texts if text)
        return [an_item("heading", title, level=1)] if title else []
    small = kind in SMALL_PRINT
    return [
        an_item("list_item" if point and not small else "paragraph", text, is_furniture=small)
        for text, point in texts
        if text
    ]


def _is_point(paragraph: Element, kind: str | None) -> bool:
    settings = paragraph.find(f"{A}pPr")
    if settings is not None:
        if settings.find(f"{A}buNone") is not None:
            return False
        if any(settings.find(f"{A}{name}") is not None for name in ("buChar", "buAutoNum")):
            return True
    return kind in {"body", "obj"}  # The layouts give these a mark for each paragraph.


def _words(element: Element) -> str:
    pieces = []
    for child in element.iter():
        if child.tag == f"{A}t":
            pieces.append(child.text or "")
        elif child.tag == f"{A}br":
            pieces.append(" ")
    return "".join(pieces)


def _table(raw: Element) -> Item:
    grid = GridTable()
    settings = raw.find(f"{A}tblPr")
    rows = raw.findall(f"{A}tr")
    first = settings is not None and settings.get("firstRow") in {"1", "true"} and len(rows) > 1
    for number, row in enumerate(rows):
        grid.start_row()
        for cell in row.iterfind(f"{A}tc"):
            if cell.get("hMerge") in {"1", "true"} or cell.get("vMerge") in {"1", "true"}:
                continue  # A part of the joined cell before it, which already has this place.
            text = " ".join(_words(p) for p in cell.iter(f"{A}p"))
            down, right = (int(cell.get(k, "1")) for k in ("rowSpan", "gridSpan"))
            grid.add(text, rows=down, columns=right, is_header=first and number == 0)
    return an_item("table", table=grid.finish())


def _speaker_notes(slide: Element, number: int) -> Iterator[Item]:
    """They are not on the slide, so they are marked as something around it."""
    for shape in slide.iter(f"{P}sp"):
        if _role(shape)[0] == "body":
            for item in _texts(shape, None):
                item["parts"][0]["page"] = number
                yield {**item, "kind": "other", "layer": "furniture"}


# Places


def _numbers(frame: Element, name: str, keys: tuple[str, str]) -> tuple[float, float] | None:
    found = frame.find(f"{A}{name}")
    return (
        (float(found.get(keys[0], 0)), float(found.get(keys[1], 0))) if found is not None else None
    )


def _place(frame: Element | None, move: Move) -> Place | None:
    if frame is None:
        return None
    start, size = _numbers(frame, "off", ("x", "y")), _numbers(frame, "ext", ("cx", "cy"))
    if start is None or size is None:
        return None
    fx, fy, dx, dy = move
    left, top = start[0] * fx + dx, start[1] * fy + dy
    return left, top, left + size[0] * fx, top + size[1] * fy


def _inside(group: Element, move: Move) -> Move:
    frame = group.find(f"{P}grpSpPr/{A}xfrm")
    whole = _place(frame, move)
    if frame is None or whole is None:
        return move
    start, size = _numbers(frame, "chOff", ("x", "y")), _numbers(frame, "chExt", ("cx", "cy"))
    if start is None or size is None or not size[0] or not size[1]:
        return move
    fx, fy = (whole[2] - whole[0]) / size[0], (whole[3] - whole[1]) / size[1]
    return fx, fy, whole[0] - start[0] * fx, whole[1] - start[1] * fy


def _reading_order(item: Item, place: Place | None, height: float) -> tuple[bool, float, float]:
    """The title first, then from top to bottom. What stands side by side goes from the left."""
    if place is None or not height:
        return item["kind"] != "heading", 1.0, 0.0
    return item["kind"] != "heading", round(place[1] / height * 20) / 20, place[0]


def _place_in_layout(package: Package, part: str, kind: str, order: str | None) -> Place | None:
    """A shape without a place of its own stands where the layout says, or the master."""
    seen = {part}
    while True:
        above = next(
            (
                target
                for relation, target in package.relations(part).values()
                if relation in {"slideLayout", "slideMaster"} and package.has(target)
            ),
            None,
        )
        if above is None or above in seen:
            return None
        seen.add(above)
        part = above
        for shape in package.tree(part).iter(f"{P}sp"):
            role, its_order = _role(shape)
            same = its_order == order if order is not None else role == kind
            if role is not None and (same or (role in TITLES and kind in TITLES)):
                place = _place(shape.find(f"{P}spPr/{A}xfrm"), (1, 1, 0, 0))
                if place is not None:
                    return place


def _share(place: Place | None, width: float, height: float) -> Place | None:
    if place is None or not width or not height:
        return None
    left, top, right, bottom = place
    values = (left / width, top / height, right / width, bottom / height)
    clean = [min(1.0, max(0.0, value)) for value in values]
    return clean[0], clean[1], max(clean[0], clean[2]), max(clean[1], clean[3])
