"""The fields of PDF forms, and places on a page. Both readers use this module: the document reader
in its own program, and the built-in one in the engine. So it needs PDFium only."""

# mypy: disable-error-code="import-untyped,no-any-return"

from __future__ import annotations

import re
from ctypes import POINTER, byref, c_int, c_ushort, cast, create_string_buffer
from typing import Any

import pypdfium2
import pypdfium2.raw as pdfium

Field = dict[str, Any]


def a_field(name: str, value: str, kind: str, page: int = 1, box: Any = None) -> Field:
    return {"name": name.strip(), "value": value.strip(), "kind": kind, "page": page, "box": box}


def to_device(
    page: pypdfium2.PdfPage, size: tuple[int, int], x: float, y: float
) -> tuple[int, int]:
    px, py = c_int(), c_int()
    pdfium.FPDF_PageToDevice(page.raw, 0, 0, size[0], size[1], 0, x, y, byref(px), byref(py))
    return px.value, py.value


PDF_KINDS = {
    pdfium.FPDF_FORMFIELD_CHECKBOX: "checkbox",
    pdfium.FPDF_FORMFIELD_RADIOBUTTON: "checkbox",
    pdfium.FPDF_FORMFIELD_COMBOBOX: "choice",
    pdfium.FPDF_FORMFIELD_LISTBOX: "choice",
    pdfium.FPDF_FORMFIELD_TEXTFIELD: "text",
    pdfium.FPDF_FORMFIELD_SIGNATURE: "signature",
}


def fields_of(document: pypdfium2.PdfDocument, limit: int) -> list[Field]:
    """The fields of an interactive form, with the names that its author gave them."""
    fields: list[Field] = []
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
    return a_field(re.sub(r"\s+", " ", name), value, kind, number, box)


def _wide(call: Any, form: Any, annotation: Any) -> str:
    """PDFium writes text as UTF-16 with a zero at the end."""
    size = call(form, annotation, None, 0)
    if size <= 2:
        return ""
    buffer = create_string_buffer(size)
    call(form, annotation, cast(buffer, POINTER(c_ushort)), size)
    return buffer.raw[: size - 2].decode("utf-16-le", "replace").strip()
