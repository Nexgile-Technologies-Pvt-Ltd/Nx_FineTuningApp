"""Runs Docling and writes down what it found, in the simple form that the engine reads."""

# mypy: disable-error-code="import-not-found,import-untyped,misc,no-any-return"

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from importlib.metadata import version
from pathlib import Path
from typing import Any, ClassVar

from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
from docling.datamodel.base_models import ConversionStatus, InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling.pipeline.standard_pdf_pipeline import StandardPdfPipeline
from docling_core.types.doc import (
    ContentLayer,
    CoordOrigin,
    DocItemLabel,
    GroupItem,
    InlineGroup,
    PictureItem,
    TableItem,
    TextItem,
)
from ocr import docling_options
from pages import Box, PageCheck, back
from paragraphs import Line, is_inside, split_all

NAME = f"docling {version('docling')}"

KINDS = {
    DocItemLabel.TITLE: "title",
    DocItemLabel.SECTION_HEADER: "heading",
    DocItemLabel.FIELD_HEADING: "heading",
    DocItemLabel.LIST_ITEM: "list_item",
    DocItemLabel.CAPTION: "caption",
    DocItemLabel.CODE: "code",
    DocItemLabel.FORMULA: "formula",
    DocItemLabel.FOOTNOTE: "footnote",
    DocItemLabel.PAGE_HEADER: "page_header",
    DocItemLabel.PAGE_FOOTER: "page_footer",
}
MARKS = {DocItemLabel.CHECKBOX_SELECTED: "[x] ", DocItemLabel.CHECKBOX_UNSELECTED: "[ ] "}


class Pipeline(StandardPdfPipeline):
    """Keeps the few facts we need of each line. Docling would keep every letter of every page."""

    lines: ClassVar[dict[int, list[Line]]] = {}
    finished: ClassVar[Callable[[], None]] = lambda: None

    def _release_parsed_page(self, page: Any) -> None:
        if page.page_no not in Pipeline.lines:
            Pipeline.lines[page.page_no] = _lines(page)
            Pipeline.finished()
        super()._release_parsed_page(page)


def pdf_converter(models: Path, language: str, threads: int) -> DocumentConverter:
    options = PdfPipelineOptions(artifacts_path=models)
    # The processor only: the same file gives the same text everywhere, and training keeps the GPU.
    options.accelerator_options = AcceleratorOptions(
        device=AcceleratorDevice.CPU, num_threads=threads
    )
    options.ocr_options = docling_options(models, language)
    options.heading_hierarchy_options.enabled = True
    return DocumentConverter(
        allowed_formats=[InputFormat.PDF],
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_cls=Pipeline, pipeline_options=options)
        },
    )


def other_converter() -> DocumentConverter:
    return DocumentConverter(
        allowed_formats=[
            InputFormat.DOCX,
            InputFormat.PPTX,
            InputFormat.XLSX,
            InputFormat.HTML,
            InputFormat.MD,
            InputFormat.CSV,
        ]
    )


class NotReadableError(Exception):
    pass


def convert_pdf(
    converter: DocumentConverter,
    path: Path,
    checks: Sequence[PageCheck],
    fields: Sequence[dict[str, Any]],
    finished: Callable[[], None],
) -> dict[str, Any]:
    Pipeline.lines, Pipeline.finished = {}, finished
    document = _document(converter, path)
    lines, Pipeline.lines = Pipeline.lines, {}
    # Docling reads the values in a form with OCR. They are known already, and exactly.
    for field in fields:
        page = field["page"]
        if field["box"] and page in lines:
            lines[page] = [
                line
                for line in lines[page]
                if line.confidence is None or not is_inside(line.box, field["box"])
            ]
    turned = {check.number: check for check in checks}
    items = []
    for item in split_all(_items(document), lines):
        confidences = []
        for part in item["parts"]:
            if part["box"] is None:
                continue
            for line in lines.get(part["page"], ()):
                if line.confidence is not None and is_inside(line.box, part["box"]):
                    confidences.append((line.text, line.confidence))
            if part["page"] in turned:
                part["box"] = back(part["box"], turned[part["page"]])
        items.append({**item, "confidence": _mean(confidences)})
    pages = [_page(check, lines.get(check.number, [])) for check in checks]
    return {"parser": NAME, "pages": pages, "items": items, "notes": []}


def convert_other(converter: DocumentConverter, path: Path) -> dict[str, Any]:
    document = _document(converter, path)
    items = _items(document)
    # Docling counts slides in EMU and sheets in cells. A sheet has no fixed size.
    points = 1 / 12_700 if path.suffix == ".pptx" else 0.0
    pages = [
        {"number": number, "width": page.size.width * points, "height": page.size.height * points}
        for number, page in sorted(document.pages.items())
    ]
    if path.suffix == ".xlsx" and len(document.pages) > 1:
        items = _with_sheet_names(document, items)
    notes = []
    pictures = sum(isinstance(item, PictureItem) for item, _ in document.iterate_items())
    if pictures:
        number = "One picture was" if pictures == 1 else f"{pictures:,} pictures were"
        notes.append(f"{number} not read. Only the text of this file was.")
    return {"parser": NAME, "pages": pages, "items": items, "notes": notes}


def _with_sheet_names(document: Any, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The name of a sheet says what its tables are about, so it stands above them."""
    named = []
    seen: set[int] = set()
    names = [group.name.removeprefix("sheet: ") for group in document.groups]
    for item in items:
        page = item["parts"][0]["page"]
        if page not in seen and len(names) == len(document.pages):
            seen.add(page)
            part = {"page": page, "box": None, "text": names[page - 1]}
            heading = {"kind": "heading", "level": 1, "parts": [part], "table": None}
            named.append({**item, **heading})
        named.append(item)
    return named


def _document(converter: DocumentConverter, path: Path) -> Any:
    result = converter.convert(path, raises_on_error=False)
    if result.status is not ConversionStatus.SUCCESS:
        raise NotReadableError("; ".join(error.error_message for error in result.errors))
    return result.document


def _items(document: Any) -> list[dict[str, Any]]:
    found = document.iterate_items(
        included_content_layers=set(ContentLayer), with_groups=True, traverse_pictures=True
    )
    items = []
    done: set[str] = set()
    for item, _ in found:
        parent = item.parent.resolve(document) if item.parent else None
        if parent is not None and parent.self_ref in done:
            done.add(item.self_ref)
        elif isinstance(item, InlineGroup):
            # Docling cuts a line at each bold word and each link. The spaces are in the pieces.
            done.add(item.self_ref)
            pieces = [piece.resolve(document) for piece in item.children]
            text = _plain(item, document)
            # A heading or a point of a list has no text of its own then, and only holds the line.
            holds = isinstance(parent, TextItem) and not parent.text
            items.append(_item(parent if holds else pieces[0], document, text, is_whole=holds))
        elif isinstance(item, GroupItem):
            if isinstance(parent, TableItem):
                done.add(item.self_ref)  # The text of a cell, which is in the table too.
        else:
            items.append(_item(item, document, getattr(item, "text", "") or ""))
    return [item for item in items if item is not None]


def _lines(page: Any) -> list[Line]:
    if page.parsed_page is None:
        return []
    width, height = page.size.width, page.size.height
    lines = []
    for cell in page.parsed_page.textline_cells:
        if not cell.text.strip():
            continue
        box = cell.rect.to_bounding_box().to_top_left_origin(height)
        place = (box.l / width, box.t / height, box.r / width, box.b / height)
        lines.append(Line(place, cell.text, float(cell.confidence) if cell.from_ocr else None))
    return lines


def _mean(pairs: Iterable[tuple[str, float]]) -> float | None:
    """The mean confidence, where a long line counts more than a short one."""
    found = list(pairs)
    total = sum(len(text) for text, _ in found)
    return round(sum(len(text) * value for text, value in found) / total, 4) if total else None


def _page(check: PageCheck, lines: Sequence[Line]) -> dict[str, Any]:
    by_ocr = sum(len(line.text) for line in lines if line.confidence is not None)
    letters = sum(len(line.text) for line in lines)
    note = check.note
    if letters == 0:
        method, confidence = "none", 1.0
        note = note or "No text was found on this page."
    else:
        share = by_ocr / letters
        method = "text_layer" if share == 0 else "ocr" if share > 0.95 else "mixed"
        # Text in the file that nobody could compare with the picture counts as right.
        in_file = 1.0 if check.agreement is None else check.agreement
        values = ((x.text, in_file if x.confidence is None else x.confidence) for x in lines)
        confidence = _mean(values) or 0.0
    quarter = round(check.turn / 90) % 4
    if quarter:
        way = "upside down" if quarter == 2 else "on its side"
        note = f"{note or ''} The page is stored {way}.".strip()
    return {
        "number": check.number,
        "width": check.width,
        "height": check.height,
        "method": method,
        "confidence": confidence,
        "note": note,
    }


def _plain(node: Any, document: Any) -> str:
    """The text in a node and in all that is in it."""
    if isinstance(node, TableItem):
        return " ".join(cell["text"] for cell in _table(node, document)["cells"])
    inside = [_plain(child.resolve(document), document) for child in node.children]
    between = "" if isinstance(node, InlineGroup) else " "
    return between.join(text for text in (getattr(node, "text", ""), *inside) if text)


def _item(item: Any, document: Any, text: str, *, is_whole: bool = True) -> dict[str, Any] | None:
    """``is_whole`` is false for a piece that stands for its paragraph."""
    level = table = None
    text = text.strip()
    if isinstance(item, TableItem):
        kind, table = "table", _table(item, document)
        text = ""
    elif not text:
        return None
    else:
        kind = KINDS.get(item.label, "paragraph") if is_whole else "paragraph"
        if kind == "heading":
            level = getattr(item, "level", 1)
        if kind == "list_item" and getattr(item, "enumerated", False) and item.marker:
            text = f"{item.marker} {text}"
        text = (MARKS.get(item.label, "") if is_whole else "") + text
    parts, joiner = _parts(item, text, document)
    return {
        "kind": kind,
        "level": level,
        "layer": item.content_layer.value,
        "parts": parts,
        "joiner": joiner,
        "confidence": None,
        "table": table,
    }


def _parts(item: Any, text: str, document: Any) -> tuple[list[dict[str, Any]], str]:
    """The pieces of a text that runs over columns or pages, each with its place."""
    places = [(place.page_no, _box(place, document), place.charspan) for place in item.prov]
    if not places:
        return [{"page": 1, "box": None, "text": text}], " "
    if len(places) == 1:
        page, box, _ = places[0]
        return [{"page": page, "box": box, "text": text}], " "
    spans = [span for _, _, span in places]
    gaps = {text[a[1] : b[0]] for a, b in zip(spans, spans[1:], strict=False)}
    fits = spans[0][0] == 0 and spans[-1][1] == len(text) and len(gaps) == 1
    if not fits or not gaps <= {"", " "}:
        page, box, _ = places[0]
        return [{"page": page, "box": box, "text": text}], " "
    parts = [{"page": p, "box": box, "text": text[a:b]} for p, box, (a, b) in places]
    return parts, gaps.pop()


def _box(place: Any, document: Any) -> Box | None:
    page = document.pages.get(place.page_no)
    if page is None or document.origin is None:
        return None
    if document.origin.mimetype.endswith("sheet"):
        return None  # Docling counts cells here, and a sheet has no fixed size.
    size = page.size
    box = place.bbox
    if box.coord_origin is not CoordOrigin.TOPLEFT:
        box = box.to_top_left_origin(size.height)
    values = (box.l / size.width, box.t / size.height, box.r / size.width, box.b / size.height)
    if not all(math.isfinite(value) for value in values):
        return None
    left, top, right, bottom = (min(1.0, max(0.0, value)) for value in values)
    return left, top, max(left, right), max(top, bottom)


def _table(item: TableItem, document: Any) -> dict[str, Any]:
    cells = []
    taken: set[tuple[int, int]] = set()
    for cell in item.data.table_cells:
        place = (cell.start_row_offset_idx, cell.start_col_offset_idx)
        if place in taken:
            continue
        taken.add(place)
        # Docling has the text of a cell with bold words or links as Markdown.
        inside = getattr(cell, "ref", None)
        text = _plain(inside.resolve(document), document) if inside else cell.text
        cells.append(
            {
                "row": place[0],
                "column": place[1],
                "text": " ".join(text.split()),
                "row_span": max(1, cell.end_row_offset_idx - place[0]),
                "column_span": max(1, cell.end_col_offset_idx - place[1]),
                "is_header": bool(cell.column_header),
            }
        )
    return {"rows": item.data.num_rows, "columns": item.data.num_cols, "cells": cells}
