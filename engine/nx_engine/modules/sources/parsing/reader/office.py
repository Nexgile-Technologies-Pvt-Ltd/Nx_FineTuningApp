"""What Docling leaves out of Office files and web pages: form fields, and limits for large sheets."""

# mypy: disable-error-code="import-not-found,import-untyped,misc,no-any-return"

from __future__ import annotations

from pathlib import Path

import docx
import openpyxl
import pypdfium2
from bs4 import BeautifulSoup
from docx.oxml.ns import qn
from forms import Field, a_field, fields_of
from openpyxl.worksheet.formula import ArrayFormula

# Excel


def limit_sheets(
    source: Path, target: Path, max_rows: int, max_cells: int
) -> tuple[Path, list[str]]:
    """Cuts sheets that are too long, and says so. Returns the file that Docling has to read."""
    notes: list[str] = []
    book = openpyxl.load_workbook(source, read_only=True, data_only=True)
    copy = openpyxl.Workbook(write_only=True)
    cut = False
    try:
        for sheet in book.worksheets:
            if sheet.sheet_state != "visible":
                notes.append(
                    f"The sheet “{sheet.title}” is hidden in the file. It was read as well."
                )
            new = copy.create_sheet(sheet.title)
            new.sheet_state = sheet.sheet_state
            cells = 0
            for number, row in enumerate(sheet.iter_rows(values_only=True), 1):
                cells += sum(value is not None for value in row)
                if number > max_rows or cells > max_cells:
                    cut = True
                    notes.append(
                        f"The sheet “{sheet.title}” is longer than the limit. "
                        f"The first {number - 1:,} rows were read."
                    )
                    break
                new.append(row)
    finally:
        book.close()
    missing = _formulas_without_result(source, max_rows)
    if missing:
        notes.append(
            f"{missing:,} formulas have no stored result, so their cells are empty. "
            "Open the file in Excel and save it once."
        )
    if cut:
        copy.save(target)
        return target, notes
    return source, notes


def _formulas_without_result(source: Path, max_rows: int) -> int:
    formulas = openpyxl.load_workbook(source, read_only=True)
    values = openpyxl.load_workbook(source, read_only=True, data_only=True)
    missing = 0
    try:
        for sheet, results in zip(formulas.worksheets, values.worksheets, strict=True):
            rows = zip(
                sheet.iter_rows(max_row=max_rows, values_only=True),
                results.iter_rows(max_row=max_rows, values_only=True),
                strict=False,
            )
            for row, result in rows:
                for formula, value in zip(row, result, strict=False):
                    is_formula = isinstance(formula, ArrayFormula) or (
                        isinstance(formula, str) and formula.startswith("=")
                    )
                    missing += is_formula and value is None
    finally:
        formulas.close()
        values.close()
    return missing


# Form fields


def word_fields(path: Path) -> list[Field]:
    """Content controls that have a name."""
    fields = []
    for control in docx.Document(str(path)).element.body.iter(qn("w:sdt")):
        settings = control.find(qn("w:sdtPr"))
        content = control.find(qn("w:sdtContent"))
        if settings is None or content is None:
            continue
        names = [settings.find(qn(tag)) for tag in ("w:alias", "w:tag")]
        name = next((n.get(qn("w:val")) for n in names if n is not None), None)
        if not name or settings.find(qn("w:docPartObj")) is not None:
            continue
        value = "".join(text.text or "" for text in content.iter(qn("w:t")))
        box = settings.find("{http://schemas.microsoft.com/office/word/2010/wordml}checkbox")
        if box is not None:
            fields.append(
                a_field(name, "yes" if "☒" in value or "☑" in value else "no", "checkbox")
            )
            continue
        shown = settings.find(qn("w:showingPlcHdr")) is None
        lists = (settings.find(qn("w:dropDownList")), settings.find(qn("w:comboBox")))
        choice = any(found is not None for found in lists)
        fields.append(a_field(name, value if shown else "", "choice" if choice else "text"))
    return fields


def web_fields(path: Path) -> list[Field]:
    page = BeautifulSoup(path.read_bytes(), "html.parser")
    labels = {label.get("for"): label.get_text(" ") for label in page.find_all("label")}
    fields = []
    for tag in page.find_all(["input", "textarea", "select"]):
        kind = str(tag.get("type", "text")).lower()
        if kind in {"hidden", "submit", "button", "reset", "image", "password", "file"}:
            continue
        name = labels.get(tag.get("id")) or tag.get("aria-label") or tag.get("name")
        if not name:
            continue
        if kind in {"checkbox", "radio"}:
            fields.append(
                a_field(str(name), "yes" if tag.has_attr("checked") else "no", "checkbox")
            )
        elif tag.name == "select":
            chosen = [option.get_text(" ") for option in tag.find_all("option", selected=True)]
            fields.append(a_field(str(name), ", ".join(chosen), "choice"))
        else:
            value = tag.get_text() if tag.name == "textarea" else str(tag.get("value", ""))
            fields.append(a_field(str(name), value, "text"))
    return fields


def pdf_fields(path: Path, limit: int) -> list[Field]:
    with pypdfium2.PdfDocument(path) as document:
        return fields_of(document, limit)
