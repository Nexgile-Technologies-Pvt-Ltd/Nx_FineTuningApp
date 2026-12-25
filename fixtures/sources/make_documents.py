"""Makes the 50 test documents and `expected.json`, which says what a reader sees in each.

All content is made up. Run it only to change the documents, in an environment that has Docling, because
python-docx, python-pptx, openpyxl, Pillow and pypdfium2 come with it:

    CHROMIUM=/path/to/chrome python fixtures/sources/make_documents.py

Chromium prints the PDF files, so that they have real fonts, kerning and right-to-left text.
"""

from __future__ import annotations

import html
import io
import json
import os
import subprocess
import tempfile
import zlib
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import content as c
import docx
import openpyxl
import pptx
import pypdfium2
from content import Block, Grid, Heading, Item, PageBreak, Text
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from PIL import Image, ImageFilter
from pptx.util import Inches, Pt

HERE = Path(__file__).parent
OUT = HERE / "documents"
CHROMIUM = os.environ.get("CHROMIUM", "chromium")
EXPECTED: list[dict[str, Any]] = []


def expect(name: str, group: str, blocks: Sequence[Block], pages: int | None, **more: Any) -> None:
    EXPECTED.append(
        {
            "file": name,
            "group": group,
            "pages": pages,
            "text": [b.text for b in blocks if isinstance(b, Heading | Text | Item)],
            "headings": [b.text for b in blocks if isinstance(b, Heading)],
            "tables": [
                {"rows": b.rows, "header_rows": b.header_rows, "spans": b.spans}
                for b in blocks
                if isinstance(b, Grid)
            ],
            **more,
        }
    )


# PDF through Chromium

STYLE = """
@page { size: A4; margin: 24mm 20mm; }
body { font: 11pt/1.45 'Liberation Sans', 'DejaVu Sans', 'Noto Sans SC', sans-serif; margin: 0; }
h1 { font-size: 20pt } h2 { font-size: 14pt }
table { border-collapse: collapse; width: 100%; margin: 12pt 0 }
td, th { border: 0.6pt solid #333; padding: 4pt 7pt; text-align: left }
th { background: #e8e8e8 }
tr { break-inside: avoid }
"""


def as_html(blocks: Sequence[Block]) -> str:
    parts = []
    in_list = False
    for block in blocks:
        if isinstance(block, Item) != in_list:
            parts.append("<ul>" if not in_list else "</ul>")
            in_list = not in_list
        if isinstance(block, Heading):
            parts.append(f"<h{block.level}>{html.escape(block.text)}</h{block.level}>")
        elif isinstance(block, Text):
            parts.append(f"<p>{html.escape(block.text)}</p>")
        elif isinstance(block, Item):
            parts.append(f"<li>{html.escape(block.text)}</li>")
        elif isinstance(block, Grid):
            parts.append(table_html(block))
        else:
            parts.append('<div style="break-after: page"></div>')
    return "\n".join([*parts, "</ul>" if in_list else ""])


def table_html(grid: Grid) -> str:
    spans = {(r, k): (rs, cs) for r, k, rs, cs in grid.spans}
    covered = {
        (r + i, k + j)
        for r, k, rs, cs in grid.spans
        for i in range(rs)
        for j in range(cs)
        if i or j
    }
    lines = []
    for r, row in enumerate(grid.rows):
        tag = "th" if r < grid.header_rows else "td"
        cells = []
        for k, value in enumerate(row):
            if (r, k) in covered:
                continue
            rs, cs = spans.get((r, k), (1, 1))
            size = (f' rowspan="{rs}"' if rs > 1 else "") + (f' colspan="{cs}"' if cs > 1 else "")
            cells.append(f"<{tag}{size}>{html.escape(value)}</{tag}>")
        lines.append(f"<tr>{''.join(cells)}</tr>")
    head, body = lines[: grid.header_rows], lines[grid.header_rows :]
    top = f"<thead>{''.join(head)}</thead>" if head else ""
    return f"<table>{top}<tbody>{''.join(body)}</tbody></table>"


def print_pdf(body: str, *, style: str = "", lang: str = "en", rtl: bool = False) -> bytes:
    page = (
        f'<!doctype html><html lang="{lang}" dir="{"rtl" if rtl else "ltr"}"><meta charset="utf-8">'
        f"<style>{STYLE}{style}</style><body>{body}</body></html>"
    )
    with tempfile.TemporaryDirectory() as folder:
        source, target = Path(folder, "page.html"), Path(folder, "page.pdf")
        source.write_text(page, encoding="utf-8")
        subprocess.run(
            [
                CHROMIUM,
                "--headless",
                "--no-sandbox",
                "--disable-gpu",
                "--no-pdf-header-footer",
                f"--print-to-pdf={target}",
                source.as_uri(),
            ],
            check=True,
            capture_output=True,
        )
        return target.read_bytes()


def pdf(name: str, blocks: Sequence[Block], *, pages: int = 1, **options: Any) -> bytes:
    more = options.pop("expect", {})
    data = print_pdf(options.pop("body", None) or as_html(blocks), **options)
    save(name, data)
    expect(name, "PDF with text", blocks, pages, methods=["text_layer"] * pages, **more)
    return data


def save(name: str, data: bytes) -> None:
    (OUT / name).write_bytes(data)


# Scans and hand-made PDF files


def pictures(data: bytes, dpi: int = 200) -> list[Image.Image]:
    with pypdfium2.PdfDocument(data) as document:
        return [page.render(scale=dpi / 72).to_pil().convert("L") for page in document]


def noisy(image: Image.Image, strength: int) -> Image.Image:
    noise = Image.effect_noise(image.size, strength)
    return Image.blend(image, noise, 0.12).filter(ImageFilter.GaussianBlur(0.6))


class RawPdf:
    """Writes a PDF object by object, for things that no printer makes."""

    def __init__(self) -> None:
        self.objects: list[bytes] = [b"", b""]  # the catalogue and the list of pages
        self.pages: list[int] = []
        self.catalog = ""

    def add(self, data: bytes) -> int:
        self.objects.append(data)
        return len(self.objects)

    def stream(self, head: str, data: bytes) -> int:
        start = f"<< {head} /Length {len(data)} >>\nstream\n".encode()
        return self.add(start + data + b"\nendstream")

    def page(
        self,
        width: float,
        height: float,
        drawing: str,
        resources: str,
        *,
        rotate: int = 0,
        annotations: str = "",
    ) -> int:
        body = self.stream("/Filter /FlateDecode", zlib.compress(drawing.encode("latin-1")))
        number = self.add(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width:.2f} {height:.2f}] /Rotate {rotate} "
            f"/Resources << {resources} >> /Contents {body} 0 R {annotations} >>".encode()
        )
        self.pages.append(number)
        return number

    def picture(self, image: Image.Image, dpi: int, *, rotate: int = 0, over: str = "") -> int:
        buffer = io.BytesIO()
        image.convert("L").save(buffer, "JPEG", quality=60)
        width, height = image.width * 72 / dpi, image.height * 72 / dpi
        head = (
            f"/Type /XObject /Subtype /Image /Width {image.width} /Height {image.height} "
            "/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /DCTDecode"
        )
        number = self.stream(head, buffer.getvalue())
        drawing = f"q {width:.2f} 0 0 {height:.2f} 0 0 cm /Im Do Q {over}"
        resources = f"/XObject << /Im {number} 0 R >> /Font << /F {HELVETICA} >>"
        return self.page(width, height, drawing, resources, rotate=rotate)

    def finish(self) -> bytes:
        kids = " ".join(f"{n} 0 R" for n in self.pages)
        self.objects[0] = f"<< /Type /Catalog /Pages 2 0 R {self.catalog} >>".encode()
        self.objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(self.pages)} >>".encode()
        out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
        places = []
        for number, data in enumerate(self.objects, 1):
            places.append(len(out))
            out += f"{number} 0 obj\n".encode() + data + b"\nendobj\n"
        table = "".join(f"{place:010d} 00000 n \n" for place in places)
        size = len(self.objects) + 1
        out += (
            f"xref\n0 {size}\n0000000000 65535 f \n{table}trailer\n<< /Size {size} /Root 1 0 R >>\n"
            f"startxref\n{len(out)}\n%%EOF\n"
        ).encode()
        return bytes(out)


HELVETICA = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"


def escape(text: str) -> str:
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def lines_of(text: str, width: int) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        if len(line) + len(word) + 1 > width:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    return [*lines, line]


def drawn(texts: Sequence[str], *, hidden: bool = False, top: float = 770) -> str:
    """Paragraphs in Helvetica, 11 points, one below the other."""
    parts = [f"BT /F 11 Tf {'3 Tr' if hidden else '0 Tr'}"]
    y = top
    for text in texts:
        for line in lines_of(text, 82):
            parts.append(f"1 0 0 1 57 {y:.1f} Tm ({escape(line)}) Tj")
            y -= 16
        y -= 10
    return " ".join([*parts, "ET"])


def scan(
    name: str,
    blocks: Sequence[Block],
    *,
    change: Callable[[Image.Image], Image.Image] = lambda image: image,
    dpi: int = 200,
    noise: int = 40,
    **options: Any,
) -> None:
    body = options.pop("body", None) or as_html(blocks)
    raw = RawPdf()
    for image in pictures(print_pdf(body, **options), dpi):
        raw.picture(change(noisy(image, noise)), dpi)
    save(name, raw.finish())
    expect(name, "Scanned PDF", blocks, len(raw.pages), methods=["ocr"] * len(raw.pages))


def make_pdfs() -> None:
    text = [Text(t) for t in c.ENGLISH]
    letter: list[Block] = [Heading("Your claim SM-1001"), *text[:5]]
    pdf("01-letter.pdf", letter)
    pdf("02-report-with-headings-and-lists.pdf", c.REPORT)
    columns: list[Block] = [Heading("News for claim handlers"), *text]
    pdf(
        "03-two-columns.pdf",
        columns,
        style="h1 { column-span: all } body { columns: 2; column-gap: 9mm }",
    )
    claims = Grid(c.CLAIMS)
    around: list[Block] = [Heading("Claims in March"), text[0], claims, text[4]]
    pdf("04-table.pdf", around)
    plain = "td, th { border: none } th { background: none; border-bottom: 0.8pt solid #333 }"
    pdf("05-table-without-lines.pdf", around, style=plain)
    merged = Grid(
        [
            ("Region", "Water", "Water", "Fire", "Fire"),
            ("Region", "Claims", "Amount", "Claims", "Amount"),
            ("North", "41", "52,100", "7", "38,400"),
            ("South", "36", "47,950", "9", "61,020"),
            ("West", "28", "30,775", "4", "12,310"),
        ],
        header_rows=2,
        spans=[(0, 0, 2, 1), (0, 1, 1, 2), (0, 3, 1, 2)],
    )
    pdf("06-table-with-merged-headers.pdf", [Heading("Claims by region"), text[5], merged])
    long = Grid(c.long_table(44))
    listed: list[Block] = [Heading("Open claims"), text[3], long, text[4]]
    pdf("07-table-over-two-pages-with-repeated-header.pdf", listed, pages=2)
    once = "thead { display: table-row-group }"
    pdf("08-table-over-two-pages-with-one-header.pdf", listed, pages=2, style=once)
    pages: list[Block] = []
    for number in range(4):
        pages += [Heading(f"Part {number + 1}", 1), *text[number * 2 : number * 2 + 2], PageBreak()]
    running = (
        '@page { @top-left { content: "Sample Mutual, claims manual"; font-size: 9pt } '
        '@bottom-left { content: "Internal. Do not copy."; font-size: 9pt } }'
    )
    pdf(
        "09-headers-and-footers.pdf",
        pages[:-1],
        pages=4,
        style=running,
        expect={"repeated": ["Sample Mutual, claims manual", "Internal. Do not copy."]},
    )
    make_form()
    arabic: list[Block] = [Heading("مطالبة أضرار المياه"), *map(Text, c.ARABIC)]
    hebrew: list[Block] = [Heading("תביעה על נזקי מים"), *map(Text, c.HEBREW)]
    chinese: list[Block] = [Heading("水损索赔"), *map(Text, c.CHINESE)]
    japanese: list[Block] = [Heading("水害の請求"), *map(Text, c.JAPANESE)]
    german: list[Block] = [Heading("Wasserschäden bearbeiten"), *map(Text, c.GERMAN)]
    pdf("11-arabic.pdf", arabic, lang="ar", rtl=True, expect={"language": "ar"})
    pdf("12-hebrew.pdf", hebrew, lang="he", rtl=True, expect={"language": "he"})
    pdf("13-chinese.pdf", chinese, lang="zh-Hans", expect={"language": "zh"})
    pdf("14-japanese.pdf", japanese, lang="ja", expect={"language": "ja"})
    pdf("15-german.pdf", german, lang="de", expect={"language": "de"})
    raw = RawPdf()
    turned = drawn(c.ENGLISH[:4])
    # The page is stored on its side, and the PDF says how to turn it.
    raw.page(842, 595, f"q 0 1 -1 0 842 0 cm {turned} Q", f"/Font << /F {HELVETICA} >>", rotate=90)
    save("16-page-that-is-turned.pdf", raw.finish())
    expect("16-page-that-is-turned.pdf", "PDF with text", text[:4], 1, methods=["text_layer"])
    orders: list[Block] = [Heading("Note to the file"), text[0], Text(c.ORDERS_FOR_AN_AI), text[4]]
    pdf("17-orders-for-an-ai.pdf", orders)

    scan("18-scan-letter.pdf", letter)
    scan("19-scan-german.pdf", german, lang="de")
    EXPECTED[-1]["language"] = "de"
    scan("20-scan-table.pdf", around)
    scan(
        "21-scan-two-columns.pdf",
        columns,
        style="h1 { column-span: all } body { columns: 2; column-gap: 9mm }",
    )
    scan("22-scan-sideways.pdf", letter, change=lambda image: image.rotate(90, expand=True))
    scan("23-scan-upside-down.pdf", letter, change=lambda image: image.rotate(180))
    scan("24-scan-crooked.pdf", letter, change=lambda image: image.rotate(1.6, fillcolor=250))
    scan("25-scan-poor.pdf", letter, dpi=110, noise=90)
    scan("26-scan-chinese.pdf", chinese, lang="zh-Hans")
    EXPECTED[-1]["language"] = "zh"
    scan("27-scan-arabic.pdf", arabic, lang="ar", rtl=True)
    EXPECTED[-1]["language"] = "ar"
    make_mixed(text)


def make_form() -> None:
    raw = RawPdf()
    fields = {
        "Name": "Ada Sample",
        "Policy number": "P-2026-0042",
        "Date of damage": "3 March 2026",
    }
    drawing = [drawn(["Report a damage", "Fill in every field."], top=780), "BT /F 11 Tf"]
    widgets = []
    y = 690.0
    for label, value in fields.items():
        drawing.append(f"1 0 0 1 57 {y + 6:.0f} Tm ({label}) Tj")
        look = f"/Tx BMC BT /F 11 Tf 3 6 Td ({value}) Tj ET EMC"
        form = f"/Type /XObject /Subtype /Form /BBox [0 0 250 20] /Resources << /Font << /F {HELVETICA} >> >>"
        picture = raw.stream(form, look.encode())
        widgets.append(
            raw.add(
                f"<< /Type /Annot /Subtype /Widget /FT /Tx /T ({label}) /V ({value}) /F 4 "
                f"/Rect [200 {y:.0f} 450 {y + 20:.0f}] /DA (/F 11 Tf 0 g) "
                f"/AP << /N {picture} 0 R >> >>".encode()
            )
        )
        y -= 36
    for label, on in (("Water was turned off", True), ("Photos are attached", False)):
        drawing.append(f"1 0 0 1 90 {y + 4:.0f} Tm ({label}) Tj")
        box = "/Type /XObject /Subtype /Form /BBox [0 0 16 16]"
        cross = raw.stream(box, b"0.5 w 1 1 14 14 re S 2 w 3 3 m 13 13 l 3 13 m 13 3 l S")
        empty = raw.stream(box, b"0.5 w 1 1 14 14 re S")
        state = "/Yes" if on else "/Off"
        widgets.append(
            raw.add(
                f"<< /Type /Annot /Subtype /Widget /FT /Btn /T ({label}) /V {state} /AS {state} /F 4 "
                f"/Rect [57 {y:.0f} 73 {y + 16:.0f}] "
                f"/AP << /N << /Yes {cross} 0 R /Off {empty} 0 R >> >> >>".encode()
            )
        )
        y -= 30
    drawing.append("ET")
    listed = " ".join(f"{n} 0 R" for n in widgets)
    raw.page(
        595,
        842,
        " ".join(drawing),
        f"/Font << /F {HELVETICA} >>",
        annotations=f"/Annots [{listed}]",
    )
    raw.catalog = f"/AcroForm << /Fields [{listed}] /DR << /Font << /F {HELVETICA} >> >> /DA (/F 11 Tf 0 g) >>"
    save("10-form.pdf", raw.finish())
    expect(
        "10-form.pdf",
        "PDF with text",
        [Text("Report a damage"), Text("Fill in every field.")],
        1,
        methods=["text_layer"],
        fields={**fields, "Water was turned off": "yes", "Photos are attached": "no"},
        ignore_text=True,
    )


def make_mixed(text: list[Text]) -> None:
    page = [pictures(print_pdf(as_html([t])))[0] for t in (text[2], text[3])]
    raw = RawPdf()
    raw.page(595, 842, drawn([c.ENGLISH[0], c.ENGLISH[1]]), f"/Font << /F {HELVETICA} >>")
    raw.picture(noisy(page[0], 40), 200)
    raw.page(595, 842, drawn([c.ENGLISH[4], c.ENGLISH[5]]), f"/Font << /F {HELVETICA} >>")
    raw.picture(noisy(page[1], 40), 200)
    save("28-text-pages-and-scanned-pages.pdf", raw.finish())
    order = [text[0], text[1], text[2], text[4], text[5], text[3]]
    expect(
        "28-text-pages-and-scanned-pages.pdf",
        "PDF with a doubtful text layer",
        order,
        4,
        methods=["text_layer", "ocr", "text_layer", "ocr"],
    )

    shown = c.ENGLISH[:4]
    base = RawPdf()
    base.page(595, 842, drawn(shown), f"/Font << /F {HELVETICA} >>")
    [image] = pictures(base.finish())
    for name, hidden, methods in (
        ("29-scan-with-right-hidden-text.pdf", shown, None),
        ("30-scan-with-wrong-hidden-text.pdf", c.ENGLISH[4:8], ["ocr"]),
    ):
        raw = RawPdf()
        raw.picture(noisy(image, 40), 200, over=drawn(hidden, hidden=True))
        save(name, raw.finish())
        expect(name, "PDF with a doubtful text layer", text[:4], 1, methods=methods)

    raw = RawPdf()
    # The letters look right, but the font says that each one is the next in the alphabet.
    wrong = "\n".join(f"<{n:02X}> <{n + 1:04X}>" for n in range(0x41, 0x7B))
    cmap = raw.stream(
        "",
        (
            "/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /Wrong def\n"
            "1 begincodespacerange <00> <FF> endcodespacerange\n"
            f"58 beginbfchar\n{wrong}\nendbfchar\nendcmap end end"
        ).encode(),
    )
    font = HELVETICA.replace(" >>", f" /ToUnicode {cmap} 0 R >>")
    raw.page(595, 842, drawn(shown), f"/Font << /F {font} >>")
    save("31-font-that-names-the-wrong-letters.pdf", raw.finish())
    name = "31-font-that-names-the-wrong-letters.pdf"
    expect(name, "PDF with a doubtful text layer", text[:4], 1, methods=["ocr"])


# Office


def word(name: str, blocks: Sequence[Block], *, rtl: bool = False, **more: Any) -> Any:
    document = docx.Document()
    for block in blocks:
        if isinstance(block, Heading):
            document.add_heading(block.text, block.level)
        elif isinstance(block, Text):
            paragraph = document.add_paragraph(block.text)
            if rtl:
                paragraph.paragraph_format.element.get_or_add_pPr().append(
                    parse_xml(f"<w:bidi {nsdecls('w')}/>")
                )
        elif isinstance(block, Item):
            document.add_paragraph(block.text, style="List Bullet")
        elif isinstance(block, Grid):
            table = document.add_table(len(block.rows), len(block.rows[0]), style="Table Grid")
            for r, row in enumerate(block.rows):
                for k, value in enumerate(row):
                    table.cell(r, k).text = value
            for r, k, rs, cs in block.spans:
                target = table.cell(r, k).merge(table.cell(r + rs - 1, k + cs - 1))
                target.text = block.rows[r][k]
            for row in table.rows[: block.header_rows]:
                row._tr.get_or_add_trPr().append(parse_xml(f"<w:tblHeader {nsdecls('w')}/>"))
    expect(name, "Word", blocks, None, **more)
    document.core_properties.author = "Sample author"
    document.save(str(OUT / name))
    return document


def make_office() -> None:
    text = [Text(t) for t in c.ENGLISH]
    word("32-report.docx", c.REPORT)
    word("33-table.docx", [Heading("Claims in March"), text[0], Grid(c.CLAIMS), text[4]])
    merged = Grid(
        [("Region", "Water", "Water"), ("North", "41", "52,100"), ("South", "36", "47,950")],
        spans=[(0, 1, 1, 2)],
    )
    word("34-table-with-merged-cells.docx", [Heading("Claims by region"), merged, text[5]])
    document = word(
        "35-form.docx",
        [Heading("Report a damage"), Text("Fill in every field.")],
        fields={"Name": "Ada Sample", "Policy number": "P-2026-0042"},
        ignore_text=True,
    )
    for label, value in EXPECTED[-1]["fields"].items():
        paragraph = document.add_paragraph(f"{label}: ")
        paragraph._p.append(
            parse_xml(
                f'<w:sdt {nsdecls("w")}><w:sdtPr><w:alias w:val="{label}"/><w:text/></w:sdtPr>'
                f"<w:sdtContent><w:r><w:t>{value}</w:t></w:r></w:sdtContent></w:sdt>"
            )
        )
    document.save(str(OUT / "35-form.docx"))
    word(
        "36-arabic.docx",
        [Heading("مطالبة أضرار المياه"), *map(Text, c.ARABIC)],
        rtl=True,
        language="ar",
    )
    document = word("37-header-and-footer.docx", [Heading("Claims manual"), *text[:3]])
    document.sections[0].header.paragraphs[0].text = "Sample Mutual, claims manual"
    document.sections[0].footer.paragraphs[0].text = "Internal. Do not copy."
    document.save(str(OUT / "37-header-and-footer.docx"))
    make_slides(text)
    make_sheets()


def make_slides(text: list[Text]) -> None:
    show = pptx.Presentation()
    slides: list[Block] = []
    for title, points in (
        ("Water damage", ["Close the main valve", "Take three photos", "Call an approved plumber"]),
        ("Invoices", ["Check the tax number", "Compare the days", "Pay within two weeks"]),
    ):
        slide = show.slides.add_slide(show.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = "\n".join(points)
        slides += [Heading(title), *map(Item, points)]
    show.save(str(OUT / "38-slides.pptx"))
    expect("38-slides.pptx", "PowerPoint", slides, 2)

    show = pptx.Presentation()
    slide = show.slides.add_slide(show.slide_layouts[5])
    slide.shapes.title.text = "Claims in March"
    size = (len(c.CLAIMS), len(c.CLAIMS[0]))
    table = slide.shapes.add_table(*size, Inches(1), Inches(2), Inches(8), Inches(3)).table
    for r, row in enumerate(c.CLAIMS):
        for k, value in enumerate(row):
            table.cell(r, k).text = value
    show.save(str(OUT / "39-slide-with-table.pptx"))
    expect(
        "39-slide-with-table.pptx", "PowerPoint", [Heading("Claims in March"), Grid(c.CLAIMS)], 1
    )

    show = pptx.Presentation()
    slide = show.slides.add_slide(show.slide_layouts[6])
    # The boxes are stored in another order than they stand on the slide.
    for top, value in ((4.5, c.ENGLISH[2]), (0.5, c.ENGLISH[0]), (2.5, c.ENGLISH[1])):
        box = slide.shapes.add_textbox(Inches(0.5), Inches(top), Inches(9), Inches(1.8)).text_frame
        box.word_wrap = True
        box.text = value
        box.paragraphs[0].font.size = Pt(16)
    show.save(str(OUT / "40-boxes-in-another-order.pptx"))
    expect("40-boxes-in-another-order.pptx", "PowerPoint", text[:3], 1)


def fill(sheet: Any, rows: Sequence[Sequence[Any]], top: int = 1, left: int = 1) -> None:
    for r, row in enumerate(rows):
        for k, value in enumerate(row):
            sheet.cell(top + r, left + k, value)


def make_sheets() -> None:
    book = openpyxl.Workbook()
    book.active.title = "March"
    fill(book.active, c.CLAIMS)
    book.save(OUT / "41-one-table.xlsx")
    expect("41-one-table.xlsx", "Excel", [Grid(c.CLAIMS)], 1)

    book = openpyxl.Workbook()
    book.active.title = "Shown"
    fill(book.active, c.CLAIMS[:3])
    hidden = book.create_sheet("Not shown")
    hidden.sheet_state = "hidden"
    fill(hidden, [c.CLAIMS[0], *c.CLAIMS[3:]])
    book.save(OUT / "42-hidden-sheet.xlsx")
    grids: list[Block] = [Heading("Shown"), Grid(c.CLAIMS[:3])]
    grids += [Heading("Not shown"), Grid([c.CLAIMS[0], *c.CLAIMS[3:]])]
    expect("42-hidden-sheet.xlsx", "Excel", grids, 2, notes=["hidden"])

    # openpyxl cannot calculate, so the stored results are written by hand, as Excel does it.
    book = openpyxl.Workbook()
    fill(book.active, [("Item", "Price", "Count", "Total"), ("Pipe", 12, 3, "=B2*C2")])
    fill(book.active, [("Valve", 40, 2, "=B3*C3"), ("Sum", None, None, "=SUM(D2:D3)")], top=3)
    buffer = io.BytesIO()
    book.save(buffer)
    save("43-formulas.xlsx", with_results(buffer.getvalue(), {"D2": "36", "D3": "80", "D4": "116"}))
    rows = [("Item", "Price", "Count", "Total"), ("Pipe", "12", "3", "36")]
    rows += [("Valve", "40", "2", "80"), ("Sum", "", "", "116")]
    expect("43-formulas.xlsx", "Excel", [Grid(rows)], 1)

    book = openpyxl.Workbook()
    fill(book.active, c.CLAIMS[:4])
    second = [("Handler", "Open"), ("A. Sample", "12"), ("B. Example", "9")]
    fill(book.active, second, top=8, left=2)
    book.save(OUT / "44-two-tables-on-one-sheet.xlsx")
    two: list[Block] = [Grid(c.CLAIMS[:4]), Grid(second)]
    expect("44-two-tables-on-one-sheet.xlsx", "Excel", two, 1)


def with_results(data: bytes, results: dict[str, str]) -> bytes:
    import re
    import zipfile

    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(out, "w", 8) as new:
        for entry in old.infolist():
            part = old.read(entry)
            if entry.filename.endswith("sheet1.xml"):
                for cell, value in results.items():
                    pattern = rf'(<c r="{cell}"[^>]*><f>[^<]*</f>)<v\s*/?>(</v>)?'.encode()
                    part, count = re.subn(pattern, rb"\1<v>" + value.encode() + b"</v>", part)
                    assert count == 1, cell
            new.writestr(entry, part)
    return out.getvalue()


# Web pages, text and pictures


def make_other() -> None:
    text = [Text(t) for t in c.ENGLISH]
    menu = '<nav><a href="/">Home</a> <a href="/claims">Claims</a></nav><script>track()</script>'
    save(
        "45-web-page.html",
        f'<!doctype html><html lang="en"><meta charset="utf-8"><title>Water damage</title>{menu}'
        f"<main>{as_html(c.REPORT)}</main></html>".encode(),
    )
    expect("45-web-page.html", "HTML", c.REPORT, None, ignore=["Home", "Claims"])
    merged = Grid(
        [
            ("Region", "Water", "Water"),
            ("Region", "Claims", "Amount"),
            ("North", "41", "52,100"),
            ("South", "36", "47,950"),
        ],
        header_rows=2,
        spans=[(0, 0, 2, 1), (0, 1, 1, 2)],
    )
    blocks: list[Block] = [Heading("Claims by region"), text[5], merged]
    page = f'<!doctype html><html lang="en"><meta charset="utf-8"><body>{as_html(blocks)}</body></html>'
    save("46-web-page-with-table.html", page.encode())
    expect("46-web-page-with-table.html", "HTML", blocks, None)

    lines = ["# Water damage", "", c.ENGLISH[0], "", "## First steps", ""]
    lines += ["- Close the main valve", "- Take three photos", ""]
    lines += [
        " | ".join(["", *row, ""]).strip() for row in (c.CLAIMS[0], ("---",) * 4, *c.CLAIMS[1:])
    ]
    save("47-notes.md", "\n".join([*lines, ""]).encode())
    listed: list[Block] = [Heading("Water damage"), text[0], Heading("First steps", 2)]
    listed += [Item("Close the main valve"), Item("Take three photos"), Grid(c.CLAIMS)]
    expect("47-notes.md", "Markdown and CSV", listed, None)
    rows = "\r\n".join(";".join(f'"{v}"' if "," in v else v for v in row) for row in c.CLAIMS)
    save("48-list.csv", b"\xef\xbb\xbf" + rows.encode())
    expect("48-list.csv", "Markdown and CSV", [Grid(c.CLAIMS)], None)

    letter: list[Block] = [Heading("Your claim SM-1001"), *text[:5]]
    [image] = pictures(print_pdf(as_html(letter)), 150)
    image.save(OUT / "49-picture.png")
    expect("49-picture.png", "Pictures", letter, 1, methods=["ocr"])
    two = pictures(print_pdf(as_html([*text[:3], PageBreak(), *text[3:6]])), 200)
    black = [noisy(image, 30).point(lambda v: 255 if v > 150 else 0).convert("1") for image in two]
    black[0].save(
        OUT / "50-fax-of-two-pages.tiff",
        save_all=True,
        append_images=black[1:],
        compression="group4",
        dpi=(200, 200),
    )
    expect("50-fax-of-two-pages.tiff", "Pictures", text[:6], 2, methods=["ocr", "ocr"])


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for old in OUT.iterdir():
        old.unlink()
    make_pdfs()
    make_office()
    make_other()
    EXPECTED.sort(key=lambda item: item["file"])
    assert len(EXPECTED) == 50, len(EXPECTED)
    note = "Made-up documents for tests. No real person, company or claim. See make_documents.py."
    text = json.dumps({"note": note, "documents": EXPECTED}, ensure_ascii=False, indent=1)
    (HERE / "expected.json").write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
