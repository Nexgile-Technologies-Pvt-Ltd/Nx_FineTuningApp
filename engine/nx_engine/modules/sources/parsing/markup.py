"""Reads the text and the structure of HTML, with the parser of the Python library.

Web pages, Markdown and the answers of a Tika server all arrive as HTML. Nothing in a page is
loaded or run, and what the browser would not show is left out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

from nx_engine.modules.sources.parsing.found import GridTable, Item, a_field, an_item

HEADINGS = {f"h{level}": level for level in range(1, 7)}
SKIPPED = {"script", "style", "template", "noscript", "svg", "math", "iframe", "object", "title"}
AROUND = {"nav", "header", "footer", "aside"}
"""They stand around the content, unless they are inside an article."""
CONTENT = {"article", "main", "section"}
BLOCKS = {
    *("address", "blockquote", "body", "center", "dd", "details", "div", "dl", "dt", "fieldset"),
    *("figcaption", "figure", "form", "hr", "li", "legend", "ol", "option", "p", "pre", "select"),
    *("summary", "table", "tbody", "tfoot", "thead", "td", "textarea", "th", "tr", "ul"),
    *(HEADINGS | dict.fromkeys(AROUND | CONTENT)),
}
WITHOUT_END = {
    *("area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param"),
    *("source", "track", "wbr"),
}
UNNAMED = {"hidden", "submit", "button", "reset", "image", "password", "file"}
"""Kinds of ``input`` that hold nothing to read. A password never goes into a text."""
_UNSEEN = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.IGNORECASE)


@dataclass
class _Cell:
    rows: int
    columns: int
    is_header: bool
    text: list[str] = field(default_factory=list)


@dataclass
class _Table:
    grid: GridTable = field(default_factory=GridTable)
    in_head: bool = False
    cell: _Cell | None = None


@dataclass
class _List:
    is_numbered: bool
    number: int


@dataclass
class _Input:
    """A field of a form. Its label can stand before or after it."""

    names: tuple[str | None, str | None]
    label_for: str | None
    kind: str
    value: list[str]
    page: int


class Markup(HTMLParser):
    """``page_classes`` are the classes of a ``div`` that begins a new page."""

    def __init__(
        self,
        *,
        page_classes: frozenset[str] = frozenset(),
        first_row_is_header: bool = False,
        max_cells: int = 200_000,
    ) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[Item] = []
        self.page = 0 if page_classes else 1
        self.cut_tables = 0
        """Tables of which only the first cells were read."""
        self.pictures = 0
        self._page_classes = page_classes
        self._first_row_is_header = first_row_is_header
        self._max_cells = max_cells
        self._text: list[str] = []
        self._kind: tuple[str, int | None] = ("paragraph", None)
        self._mark = ""
        self._skipping: tuple[str, int] | None = None
        self._around = 0
        self._inside_content = 0
        self._tables: list[_Table] = []
        self._lists: list[_List] = []
        self._inputs: list[_Input] = []
        self._labels: dict[str, str] = {}
        self._label: tuple[str | None, list[str]] | None = None
        self._typing: _Input | None = None

    @property
    def fields(self) -> list[dict[str, Any]]:
        found = []
        for given in self._inputs:
            label = self._labels.get(given.label_for) if given.label_for else None
            name = label or given.names[0] or given.names[1]
            if name:
                value = " ".join("".join(given.value).split())
                found.append(a_field(name, value, given.kind, page=max(1, given.page)))
        return found

    def read(self, text: str) -> Markup:
        self.feed(text)
        self.close()
        while self._tables:
            self._end_table()
        self._flush()
        return self

    # What the parser of Python calls

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        if self._skipping == ("option", 1) and tag == "option":
            self._skipping = None  # The one before it had no end tag, which HTML allows.
        if self._skipping is not None:
            name, depth = self._skipping
            if tag == name:
                self._skipping = (name, depth + 1)
            return
        unseen = "hidden" in given or _UNSEEN.search(given.get("style") or "")
        if tag not in WITHOUT_END and (tag in SKIPPED or unseen):
            self._skipping = (tag, 1)
            return
        if tag in BLOCKS:
            self._flush()
        if tag == "img":
            self.pictures += 1
        elif tag == "br":
            self._add("\n" if self._kind[0] == "code" else " ")
        elif tag == "input":
            self._begin_input(given)
        elif tag == "label":
            self._label = (given.get("for"), [])
        else:
            self._begin(tag, given)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in WITHOUT_END:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self._skipping == ("option", 1) and tag == "select":
            self._skipping = None
        if self._skipping is not None:
            name, depth = self._skipping
            if tag == name:
                self._skipping = (name, depth - 1) if depth > 1 else None
            return
        if tag == "label" and self._label is not None:
            target, words = self._label
            if target:
                self._labels[target] = " ".join("".join(words).split())
            self._label = None
        elif tag in {"textarea", "select"}:
            self._typing = None
        elif tag in BLOCKS:
            self._flush()
            self._end(tag)

    def handle_data(self, data: str) -> None:
        if self._skipping is None:
            self._add(data)

    # Inside

    def _begin(self, tag: str, given: dict[str, str | None]) -> None:
        if tag in HEADINGS:
            self._kind = ("heading", HEADINGS[tag])
        elif tag == "pre":
            self._kind = ("code", None)
        elif tag == "figcaption":
            self._kind = ("caption", None)
        elif tag in {"ul", "ol"}:
            self._lists.append(_List(tag == "ol", _number(given.get("start"), 1)))
        elif tag == "li":
            self._begin_point(given)
        elif tag in AROUND and not self._inside_content:
            self._around += 1
        elif tag in CONTENT:
            self._inside_content += 1
        elif tag == "div" and self._page_classes.intersection((given.get("class") or "").split()):
            self.page += 1
        elif tag in {"textarea", "select"}:
            kind = "choice" if tag == "select" else "text"
            self._typing = self._keep_input(given, kind, [])
        elif tag == "option" and self._typing is not None and "selected" not in given:
            self._skipping = ("option", 1)
        else:
            self._begin_table(tag, given)

    def _end(self, tag: str) -> None:
        if tag in HEADINGS or tag in {"pre", "figcaption", "li"}:
            self._kind, self._mark = ("paragraph", None), ""
        elif tag in {"ul", "ol"} and self._lists:
            self._lists.pop()
        elif tag in AROUND and not self._inside_content:
            self._around = max(0, self._around - 1)
        elif tag in CONTENT:
            self._inside_content = max(0, self._inside_content - 1)
        elif self._tables:
            if tag in {"td", "th", "tr"}:
                self._end_cell()
            elif tag == "thead":
                self._tables[-1].in_head = False
            elif tag == "table":
                self._end_table()

    def _begin_point(self, given: dict[str, str | None]) -> None:
        self._kind = ("list_item", None)
        self._mark = ""
        if self._lists and self._lists[-1].is_numbered:
            here = self._lists[-1]
            here.number = _number(given.get("value"), here.number)
            self._mark = f"{here.number}. "
            here.number += 1

    def _begin_table(self, tag: str, given: dict[str, str | None]) -> None:
        if tag == "table":
            self._tables.append(_Table())
        elif not self._tables:
            return
        elif tag == "thead":
            self._tables[-1].in_head = True
        elif tag == "tbody":
            self._tables[-1].in_head = False
        elif tag == "tr":
            self._end_cell()
            self._tables[-1].grid.start_row()
        elif tag in {"td", "th"}:
            self._end_cell()
            here = self._tables[-1]
            here.cell = _Cell(
                _number(given.get("rowspan"), 1),
                _number(given.get("colspan"), 1),
                here.in_head or tag == "th",
            )

    def _end_cell(self) -> None:
        here = self._tables[-1]
        cell, here.cell = here.cell, None
        if cell is None or here.grid.size >= self._max_cells:
            return
        here.grid.add(
            " ".join(cell.text), rows=cell.rows, columns=cell.columns, is_header=cell.is_header
        )

    def _end_table(self) -> None:
        self._end_cell()
        grid = self._tables.pop().grid
        self.cut_tables += grid.size >= self._max_cells
        table = grid.finish(first_row_is_header=self._first_row_is_header)
        texts = [cell["text"] for cell in table["cells"] if cell["text"]]
        if self._tables and self._tables[-1].cell is not None:
            # A table in a cell of another one.
            self._tables[-1].cell.text += texts
        elif len(table["cells"]) == 1 and texts:
            self._put(an_item("paragraph", texts[0]))  # A frame around a text, not a table.
        elif texts:
            self._put(an_item("table", table=table))

    def _begin_input(self, given: dict[str, str | None]) -> None:
        kind = (given.get("type") or "text").lower()
        if kind in UNNAMED:
            return
        if kind in {"checkbox", "radio"}:
            self._keep_input(given, "checkbox", ["yes" if "checked" in given else "no"])
        else:
            self._keep_input(given, "text", [given.get("value") or ""])

    def _keep_input(self, given: dict[str, str | None], kind: str, value: list[str]) -> _Input:
        names = (given.get("aria-label"), given.get("name"))
        kept = _Input(names, given.get("id"), kind, value, self.page)
        self._inputs.append(kept)
        return kept

    def _add(self, text: str) -> None:
        if self._typing is not None:
            self._typing.value.append(text)
            return
        if self._label is not None:
            self._label[1].append(text)
        self._text.append(text)

    def _flush(self) -> None:
        raw, self._text = "".join(self._text), []
        kind, level = self._kind
        text = raw.strip("\n").rstrip() if kind == "code" else " ".join(raw.split())
        if not text.strip():
            return
        if self._tables and self._tables[-1].cell is not None:
            self._tables[-1].cell.text.append(text)
            return
        self._put(an_item(kind, self._mark + text, level=level))
        if kind == "list_item":
            self._kind, self._mark = ("paragraph", None), ""

    def _put(self, item: Item) -> None:
        item["parts"][0]["page"] = max(1, self.page)
        if self._around:
            item["layer"] = "furniture"
        self.items.append(item)


def _number(given: str | None, otherwise: int) -> int:
    clean = (given or "").strip()
    return int(clean) if clean.isdecimal() and len(clean) < 6 else otherwise


__all__ = ["Markup"]
