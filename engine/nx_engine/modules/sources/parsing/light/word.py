"""Word files: headings, lists, tables and the fields of forms, in the order of the text."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import Any
from xml.etree.ElementTree import Element

from nx_engine.modules.sources.parsing.found import GridTable, Item, a_field, an_item
from nx_engine.modules.sources.parsing.light.package import Package

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
W14 = "{http://schemas.microsoft.com/office/word/2010/wordml}"
MAIN = "word/document.xml"
_AS_TEXT = {"tab": " ", "br": " ", "cr": " ", "noBreakHyphen": "-", "softHyphen": ""}
_HOLDERS = {"sdt", "sdtContent", "smartTag", "customXml", "ins", "moveTo", "hyperlink", "fldSimple"}
"""They hold what they are around. What was deleted or moved away is in ``del`` and ``moveFrom``."""


@dataclass(frozen=True)
class _Mark:
    """What stands before a point of a list, for example ``%1.%2)``."""

    kind: str
    text: str
    start: int


@dataclass
class _Styles:
    levels: dict[str, int] = field(default_factory=dict)
    """The level of a heading, 0 for the title."""
    lists: dict[str, tuple[str, int]] = field(default_factory=dict)
    marks: dict[tuple[str, int], _Mark] = field(default_factory=dict)
    """By the number of the list and its depth."""


def read_word(package: Package) -> tuple[list[Item], list[dict[str, Any]], list[str]]:
    """The passages, the fields and the notes."""
    body = package.tree(MAIN).find(f"{W}body")
    if body is None:
        return [], [], []
    styles = _styles(package)
    counts: dict[tuple[str, int], int] = {}
    items = list(_blocks(body, styles, counts))
    for kind, part in package.relations(MAIN).values():
        if kind in {"header", "footer"} and package.has(part):
            words = " ".join(" ".join(_words(p) for p in package.tree(part).iter(f"{W}p")).split())
            if words:
                items.append(an_item(f"page_{kind}", words, is_furniture=True))
        elif kind == "footnotes" and package.has(part):
            notes = (" ".join(_words(n).split()) for n in package.tree(part).iter(f"{W}footnote"))
            items += [an_item("footnote", words) for words in notes if words]
    pictures = sum(1 for _ in body.iter(f"{W}drawing")) + sum(1 for _ in body.iter(f"{W}pict"))
    return items, list(_fields(body)), about_pictures(pictures)


def about_pictures(count: int) -> list[str]:
    if not count:
        return []
    number = "One picture was" if count == 1 else f"{count:,} pictures were"
    return [f"{number} not read. Only the text of this file was."]


def _name(element: Element) -> str:
    return element.tag.rpartition("}")[2] if isinstance(element.tag, str) else ""


_ROMAN = (
    *((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l")),
    *((40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")),
)


def _value(element: Element | None, name: str = "val") -> str | None:
    return element.get(f"{W}{name}") if element is not None else None


def _styles(package: Package) -> _Styles:
    found = _Styles()
    if package.has("word/styles.xml"):
        parents: dict[str, str] = {}
        for style in package.tree("word/styles.xml").iter(f"{W}style"):
            key = style.get(f"{W}styleId", "")
            name = (_value(style.find(f"{W}name")) or "").lower()
            outline = _value(style.find(f"{W}pPr/{W}outlineLvl"))
            if name == "title":
                found.levels[key] = 0
            elif name.startswith("heading ") and name[8:].isdecimal():
                found.levels[key] = int(name[8:])
            elif outline is not None and outline.isdecimal() and int(outline) < 9:
                found.levels[key] = int(outline) + 1
            numbers = style.find(f"{W}pPr/{W}numPr")
            if numbers is not None:
                found.lists[key] = _list_of(numbers)
            if parent := _value(style.find(f"{W}basedOn")):
                parents[key] = parent
        for key in parents:
            above, seen = parents.get(key), {key}
            while above and above not in seen:
                seen.add(above)
                if above in found.levels:
                    found.levels.setdefault(key, found.levels[above])
                if above in found.lists:
                    found.lists.setdefault(key, found.lists[above])
                above = parents.get(above)
    if package.has("word/numbering.xml"):
        found.marks = _marks(package.tree("word/numbering.xml"))
    return found


def _list_of(numbers: Element) -> tuple[str, int]:
    depth = _value(numbers.find(f"{W}ilvl")) or "0"
    return _value(numbers.find(f"{W}numId")) or "0", int(depth) if depth.isdecimal() else 0


def _marks(root: Element) -> dict[tuple[str, int], _Mark]:
    shapes: dict[str, dict[int, _Mark]] = {}
    for shape in root.iter(f"{W}abstractNum"):
        levels = shapes.setdefault(shape.get(f"{W}abstractNumId", ""), {})
        for level in shape.iter(f"{W}lvl"):
            depth = _count(level.get(f"{W}ilvl"), 0)
            levels[depth] = _Mark(
                _value(level.find(f"{W}numFmt")) or "decimal",
                _value(level.find(f"{W}lvlText")) or f"%{depth + 1}.",
                _count(_value(level.find(f"{W}start")), 1),
            )
    found = {}
    for used in root.iter(f"{W}num"):
        key = used.get(f"{W}numId", "")
        for depth, mark in shapes.get(_value(used.find(f"{W}abstractNumId")) or "", {}).items():
            found[key, depth] = mark
        for change in used.iter(f"{W}lvlOverride"):
            depth = _count(change.get(f"{W}ilvl"), 0)
            start = _value(change.find(f"{W}startOverride"))
            if (key, depth) in found:
                known = found[key, depth]
                found[key, depth] = replace(known, start=_count(start, known.start))
    return found


def _count(given: str | None, otherwise: int) -> int:
    return int(given) if given and given.isdecimal() else otherwise


def _as_shown(number: int, kind: str) -> str:
    if kind in {"lowerLetter", "upperLetter"}:
        letters = chr(97 + (number - 1) % 26) * ((number - 1) // 26 + 1) if number > 0 else "0"
        return letters if kind == "lowerLetter" else letters.upper()
    if kind in {"lowerRoman", "upperRoman"} and 0 < number < 4000:
        text = ""
        for value, sign in _ROMAN:
            text += sign * (number // value)
            number %= value
        return text if kind == "lowerRoman" else text.upper()
    return str(number)


def _next_mark(styles: _Styles, place: tuple[str, int], counts: dict[tuple[str, int], int]) -> str:
    """The number that Word shows. It is not in the file as text."""
    key, depth = place
    for deeper in [one for one in counts if one[0] == key and one[1] > depth]:
        del counts[deeper]
    mark = styles.marks.get(place)
    counts[place] = counts.get(place, (mark.start if mark else 1) - 1) + 1
    if mark is None or mark.kind in {"bullet", "none"}:
        return ""
    text = mark.text
    for level in range(depth + 1):
        above = styles.marks.get((key, level), mark)
        number = counts.get((key, level), above.start)
        text = text.replace(f"%{level + 1}", _as_shown(number, above.kind))
    return f"{text} "


def _blocks(holder: Element, styles: _Styles, counts: dict[tuple[str, int], int]) -> Iterator[Item]:
    for child in holder:
        name = _name(child)
        if name == "p":
            item = _paragraph(child, styles, counts)
            if item is not None:
                yield item
            for box in _text_boxes(child):
                yield from _blocks(box, styles, counts)
        elif name == "tbl":
            yield from _table(child)
        elif name in _HOLDERS:
            yield from _blocks(child, styles, counts)


def _text_boxes(element: Element) -> Iterator[Element]:
    """A text box is stored twice, once for old programs."""
    for child in element:
        if _name(child) == "txbxContent":
            yield child
        elif _name(child) != "Fallback":
            yield from _text_boxes(child)


def _paragraph(
    paragraph: Element, styles: _Styles, counts: dict[tuple[str, int], int]
) -> Item | None:
    text = " ".join(_words(paragraph).split())
    if not text:
        return None
    settings = paragraph.find(f"{W}pPr")
    style = _value(settings.find(f"{W}pStyle")) if settings is not None else None
    outline = _value(settings.find(f"{W}outlineLvl")) if settings is not None else None
    level = styles.levels.get(style or "")
    if level is None and outline is not None and outline.isdecimal() and int(outline) < 9:
        level = int(outline) + 1
    numbers = settings.find(f"{W}numPr") if settings is not None else None
    place = _list_of(numbers) if numbers is not None else styles.lists.get(style or "")
    if place is not None and place[0] != "0":
        text = _next_mark(styles, place, counts) + text
    else:
        place = None
    if level is not None:
        return an_item("heading", text, level=level) if level else an_item("title", text, level=1)
    if place is None:
        return an_item("paragraph", text)
    return an_item("list_item", text)


def _words(element: Element) -> str:
    """The text that a reader sees, without what was deleted with “track changes”."""
    pieces = []
    for child in element:
        name = _name(child)
        if name == "t":
            pieces.append(child.text or "")
        elif name in _AS_TEXT:
            pieces.append(_AS_TEXT[name])
        elif name == "r":
            settings = child.find(f"{W}rPr")
            hidden = settings.find(f"{W}vanish") if settings is not None else None
            if hidden is None or hidden.get(f"{W}val") in {"0", "false"}:
                pieces.append(_words(child))
        elif name in _HOLDERS or name == "p":
            pieces.append(_words(child) + (" " if name == "p" else ""))
    return "".join(pieces)


def _table(raw: Element) -> list[Item]:
    grid = GridTable()
    above: dict[int, dict[str, Any]] = {}  # the cell that a joined column belongs to
    has_header = False
    for row in _rows(raw):
        grid.start_row()
        settings = row.find(f"{W}trPr")
        marked = settings is not None and settings.find(f"{W}tblHeader") is not None
        has_header = has_header or marked
        before = _value(settings.find(f"{W}gridBefore")) if settings is not None else None
        column = int(before) if before and before.isdecimal() else 0
        grid.skip(column)
        for cell in _cells(row):
            about = cell.find(f"{W}tcPr")
            span = _value(about.find(f"{W}gridSpan")) if about is not None else None
            width = int(span) if span and span.isdecimal() else 1
            joined = about.find(f"{W}vMerge") if about is not None else None
            if joined is not None and _value(joined) != "restart" and column in above:
                above[column]["row_span"] += 1
                grid.skip(width)
            else:
                text = " ".join(_words(p) for p in cell.iter(f"{W}p"))
                kept = grid.add(text, columns=width, is_header=marked)
                above.pop(column, None)
                if joined is not None:
                    above[column] = kept
            column += width
    table = grid.finish(first_row_is_header=not has_header)
    texts = [cell["text"] for cell in table["cells"] if cell["text"]]
    if len(table["cells"]) == 1:
        return [an_item("paragraph", text) for text in texts]  # A frame around a text.
    return [an_item("table", table=table)] if texts else []


def _rows(holder: Element) -> Iterator[Element]:
    for child in holder:
        if _name(child) == "tr":
            yield child
        elif _name(child) in _HOLDERS:
            yield from _rows(child)


def _cells(holder: Element) -> Iterator[Element]:
    for child in holder:
        if _name(child) == "tc":
            yield child
        elif _name(child) in _HOLDERS:
            yield from _cells(child)


def _fields(body: Element) -> Iterator[dict[str, Any]]:
    """Content controls that have a name, as in ``reader/office.py``."""
    for control in body.iter(f"{W}sdt"):
        settings, content = control.find(f"{W}sdtPr"), control.find(f"{W}sdtContent")
        if settings is None or content is None or settings.find(f"{W}docPartObj") is not None:
            continue
        name = _value(settings.find(f"{W}alias")) or _value(settings.find(f"{W}tag"))
        if not name:
            continue
        value = "".join(text.text or "" for text in content.iter(f"{W}t"))
        if settings.find(f"{W14}checkbox") is not None:
            yield a_field(name, "yes" if "☒" in value or "☑" in value else "no", "checkbox")
            continue
        is_choice = any(
            settings.find(f"{W}{kind}") is not None for kind in ("dropDownList", "comboBox")
        )
        shown = settings.find(f"{W}showingPlcHdr") is None
        yield a_field(name, value if shown else "", "choice" if is_choice else "text")


__all__ = ["about_pictures", "read_word"]
