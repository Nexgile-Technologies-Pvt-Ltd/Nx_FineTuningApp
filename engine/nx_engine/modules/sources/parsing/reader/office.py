"""What Docling leaves out of Office files and web pages: form fields, and limits for large sheets."""

# mypy: disable-error-code="import-not-found,import-untyped,misc,no-any-return"

from __future__ import annotations

import re
from ctypes import POINTER, c_ushort, cast, create_string_buffer
from pathlib import Path
from typing import Any

import docx
import openpyxl
import pypdfium2
import pypdfium2.raw as pdfium
from bs4 import BeautifulSoup
from docx.oxml.ns import qn
from openpyxl.worksheet.formula import ArrayFormula
from pages import to_device

Field = dict[str, Any]


def _field(name: str, value: str, kind: str, page: int = 1, box: Any = None) -> Field:
    return {"name": name.strip(), "value": value.strip(), "kind": kind, "page": page, "box": box}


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
            fields.append(_field(name, "yes" if "☒" in value or "☑" in value else "no", "checkbox"))
            continue
        shown = settings.find(qn("w:showingPlcHdr")) is None
        lists = (settings.find(qn("w:dropDownList")), settings.find(qn("w:comboBox")))
        choice = any(found is not None for found in lists)
        fields.append(_field(name, value if shown else "", "choice" if choice else "text"))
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
            fields.append(_field(str(name), "yes" if tag.has_attr("checked") else "no", "checkbox"))
        elif tag.name == "select":
            chosen = [option.get_text(" ") for option in tag.find_all("option", selected=True)]
            fields.append(_field(str(name), ", ".join(chosen), "choice"))
        else:
            value = tag.get_text() if tag.name == "textarea" else str(tag.get("value", ""))
            fields.append(_field(str(name), value, "text"))
    return fields


PDF_KINDS = {
    pdfium.FPDF_FORMFIELD_CHECKBOX: "checkbox",
    pdfium.FPDF_FORMFIELD_RADIOBUTTON: "checkbox",
    pdfium.FPDF_FORMFIELD_COMBOBOX: "choice",
    pdfium.FPDF_FORMFIELD_LISTBOX: "choice",
    pdfium.FPDF_FORMFIELD_TEXTFIELD: "text",
    pdfium.FPDF_FORMFIELD_SIGNATURE: "signature",
}


def pdf_fields(path: Path, limit: int) -> list[Field]:
    """The fields of an interactive form, with the names that its author gave them."""
    fields: list[Field] = []
    with pypdfium2.PdfDocument(path) as document:
        document.init_forms()
        if document.formenv is None:
            return fields
        for index in range(min(limit, len(document))):
            page = document[index]
            for number in range(pdfium.FPDFPage_GetAnnotCount(page.raw)):
                annotation = pdfium.FPDFPage_GetAnnot(page.raw, number)
                if not annotation:
                    continue
                try:
                    found = _pdf_field(document.formenv.raw, page, annotation, index + 1)
                finally:
                    pdfium.FPDFPage_CloseAnnot(annotation)
                if found is not None:
                    fields.append(found)
            page.close()
    return fields


def _pdf_field(form: Any, page: Any, annotation: Any, number: int) -> Field | None:
    kind = PDF_KINDS.get(pdfium.FPDFAnnot_GetFormFieldType(form, annotation))
    if kind is None:
        return None
    # The alternate name is the one that is read aloud, so it is made for people.
    name = _wide(pdfium.FPDFAnnot_GetFormFieldAlternateName, form, annotation)
    name = name or _wide(pdfium.FPDFAnnot_GetFormFieldName, form, annotation)
    if not name:
        return None
    if kind == "checkbox":
        value = "yes" if pdfium.FPDFAnnot_IsChecked(form, annotation) else "no"
    else:
        value = _wide(pdfium.FPDFAnnot_GetFormFieldValue, form, annotation)
    place = pdfium.FS_RECTF()
    box = None
    if pdfium.FPDFAnnot_GetRect(annotation, place):
        size = 10_000
        x0, y0 = to_device(page, (size, size), place.left, place.top)
        x1, y1 = to_device(page, (size, size), place.right, place.bottom)
        (left, right), (top, bottom) = sorted((x0, x1)), sorted((y0, y1))
        values = (left / size, top / size, right / size, bottom / size)
        box = tuple(min(1.0, max(0.0, value)) for value in values)
    return _field(re.sub(r"\s+", " ", name), value, kind, number, box)


def _wide(call: Any, form: Any, annotation: Any) -> str:
    """PDFium writes text as UTF-16 with a zero at the end."""
    size = call(form, annotation, None, 0)
    if size <= 2:
        return ""
    buffer = create_string_buffer(size)
    call(form, annotation, cast(buffer, POINTER(c_ushort)), size)
    return buffer.raw[: size - 2].decode("utf-16-le", "replace").strip()
