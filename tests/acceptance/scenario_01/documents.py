"""The 100 files of a company that does not exist, and what the app should make of each.

"Sample Mutual", its rules, amounts and people are made up. The files are made anew for each
run, and always the same. Nothing here needs a package that the engine does not have.
"""

from __future__ import annotations

import html
import io
import json
import sys
import textwrap
import zipfile
import zlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path

import pypdfium2  # type: ignore[import-untyped]
from nx_engine.modules.sources.tests import samples

COMPANY = "Sample Mutual"

DEPARTMENTS: dict[str, tuple[str, ...]] = {
    "Claims handling": ("hail", "burst pipe", "windscreen", "fire", "theft", "flood", "storm"),
    "Underwriting": ("boat", "bakery", "orchard", "greenhouse", "workshop", "museum", "vineyard"),
    "Travel expenses": ("hotel", "railway", "taxi", "flight", "conference", "parking", "meal"),
    "Data protection": ("archive", "backup", "visitor", "camera", "mailbox", "laptop", "badge"),
    "Complaints": ("ombudsman", "hotline", "refund", "apology", "escalation", "survey", "letter"),
}
MATTERS = ("procedure", "approval", "checklist")
UNITS = ("euros", "working days", "percent", "copies", "hours", "kilometres")


class Fate(StrEnum):
    """What should happen to a file."""

    READ = "read"
    SAME_FILE = "same_file"
    """The same bytes under another path. The app keeps one document with two places."""
    SAME_TEXT = "same_text"
    """Another file with the same words. Suggested for removal."""
    NEAR_COPY = "near_copy"
    """One harmless word differs. Suggested for removal."""
    OTHER_NUMBER = "other_number"
    """A copy in which an amount differs. Only shown, because the number may matter."""
    SAME_MEANING = "same_meaning"
    """The same rules in another order. Only shown."""
    DAMAGED = "damaged"
    """Cannot be read. Listed with a reason."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Section:
    heading: str
    facts: tuple[str, ...]
    """The sentences that a question can be made of."""
    advice: str = ""
    """Makes the page as long as a real one, so that it becomes a passage of its own."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Guide:
    """One made-up document, before it becomes a file. Each section is one page."""

    title: str
    department: str
    sections: tuple[Section, ...]
    other_department: str | None = None
    """Set when the document belongs to two departments, so that nobody can tell for sure."""

    def lines(self) -> Iterator[tuple[int, str]]:
        """(1 for a title, 2 for a heading, 0 for text), and the words."""
        yield 1, self.title
        both = f" and {self.other_department}" if self.other_department else ""
        yield 0, f"{COMPANY}, department of {self.department}{both}."
        for section in self.sections:
            yield 2, section.heading
            yield 0, " ".join((*section.facts, section.advice)).strip()


@dataclass(frozen=True, slots=True, kw_only=True)
class File:
    path: str
    content: bytes
    fate: Fate
    guide: Guide | None = None
    original: str | None = None
    """The path of the file that this one is a copy of."""
    has_pages: bool = False
    """Whether a section can be found on a page of its own."""
    needs_reader: bool = False
    """Everything but plain text needs the add-on that reads documents."""
    is_scan: bool = False


# --- The rules of the company ---


def guide(number: int, *, sections: int = 2) -> Guide:
    """The document with this number. No two share a sentence."""
    departments = list(DEPARTMENTS)
    department = departments[number % len(departments)]
    subjects = DEPARTMENTS[department]
    turn = number // len(departments)
    subject = subjects[turn % len(subjects)]
    matter = MATTERS[turn // len(subjects) % len(MATTERS)]
    made = []
    for place in range(sections):
        code = f"{subject} {matter} {number:02}{'abc'[place]}"
        amounts = [100 + 37 * (number * 9 + place * 3 + one) for one in range(3)]
        words = _words(number * 7 + place)
        made.append(
            Section(
                heading=f"{['Limits', 'Deadlines', 'Exceptions'][place]} of the {subject} {matter}",
                facts=(
                    f"The {words[0]} limit in the {code} is {amounts[0]} {UNITS[number % 6]}.",
                    f"The {words[1]} period in the {code} is {amounts[1]} {UNITS[(number + 1) % 6]}.",
                    f"The {words[2]} share in the {code} is {amounts[2]} {UNITS[(number + 2) % 6]}.",
                    f"The person responsible for the {code} is the head of the {words[3]} team.",
                ),
                advice=f"Whoever applies this writes the date, the amount and the name of the "
                f"colleague into the {words[1]} list, and shows that list to the {words[2]} team "
                "before the end of each year.",
            )
        )
    return Guide(
        title=f"{subject.capitalize()} {matter} {number:02}",
        department=department,
        sections=tuple(made),
    )


_FIRST = ("amber", "birch", "cobalt", "delta", "ember", "fjord", "garnet", "harbor", "indigo")
_SECOND = ("anchor", "bridge", "candle", "dome", "engine", "falcon", "garden", "hammer", "island")


def _words(seed: int) -> list[str]:
    """Two made-up names in one, so that no two documents look alike."""
    return [
        f"{_FIRST[(seed + 2 * n) % 9]} {_SECOND[(seed * 4 + 3 * n + seed // 9) % 9]}"
        for n in range(4)
    ]


# --- Files ---


def as_text(it: Guide) -> bytes:
    return "\n\n".join(words for _, words in it.lines()).encode()


def as_old_text(it: Guide) -> bytes:
    """The same words, with the short lines and the line ends of an old program."""
    lines = (textwrap.wrap(words, 60) for _, words in it.lines())
    return "\r\n\r\n\r\n".join("\r\n".join(line) for line in lines).encode()


def as_html(it: Guide) -> bytes:
    tag = {0: "p", 1: "h1", 2: "h2"}
    body = "".join(f"<{tag[k]}>{html.escape(words)}</{tag[k]}>" for k, words in it.lines())
    page = f"<!doctype html><html><head><title>{it.title}</title></head><body>{body}</body></html>"
    return page.encode()


def as_word(it: Guide) -> bytes:
    main = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    kinds = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    links = "http://schemas.openxmlformats.org"
    paragraphs = "".join(
        f"<w:p>{f'<w:pPr><w:pStyle w:val={chr(34)}Heading{k}{chr(34)}/></w:pPr>' if k else ''}"
        f"<w:r><w:t>{html.escape(words)}</w:t></w:r></w:p>"
        for k, words in it.lines()
    )
    styles = "".join(
        f'<w:style w:type="paragraph" w:styleId="Heading{n}"><w:name w:val="heading {n}"/></w:style>'
        for n in (1, 2)
    )
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    return _zip(
        {
            "[Content_Types].xml": f'{head}<Types xmlns="{links}/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
            'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/word/document.xml" ContentType="{kinds}.document.main+xml"/>'
            f'<Override PartName="/word/styles.xml" ContentType="{kinds}.styles+xml"/></Types>',
            "_rels/.rels": f'{head}<Relationships xmlns="{links}/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{links}/officeDocument/2006/relationships/'
            'officeDocument" Target="word/document.xml"/></Relationships>',
            "word/_rels/document.xml.rels": f"{head}<Relationships "
            f'xmlns="{links}/package/2006/relationships"><Relationship Id="rId1" '
            f'Type="{links}/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            "</Relationships>",
            "word/styles.xml": f'{head}<w:styles xmlns:w="{main}">{styles}</w:styles>',
            "word/document.xml": f'{head}<w:document xmlns:w="{main}"><w:body>{paragraphs}'
            "</w:body></w:document>",
        }
    )


def as_pdf(it: Guide) -> bytes:
    """One page for each section. The title stands on the first one."""
    pages: list[str] = []
    top = 780
    drawn: list[str] = []
    for kind, words in it.lines():
        if kind == 2 and any("Tf" in part for part in drawn) and len(drawn) > 2 + bool(pages):
            pages.append("\n".join(drawn))
            drawn, top = [], 780
        size = {0: 11, 1: 20, 2: 15}[kind]
        for line in textwrap.wrap(words, {0: 82, 1: 40, 2: 56}[kind]):
            top -= round(size * 1.5)
            font = "F2" if kind else "F1"
            drawn.append(f"BT /{font} {size} Tf 72 {top} Td ({_escape(line)}) Tj ET")
        top -= size
    pages.append("\n".join(drawn))
    return _pdf([page.encode("latin-1") for page in pages])


def as_scan(content: bytes) -> bytes:
    """A PDF of pictures: what a scanner makes of the pages of another PDF."""
    source = pypdfium2.PdfDocument(content)
    pages: list[bytes] = []
    pictures: list[tuple[int, int, bytes]] = []
    try:
        for page in source:
            bitmap = page.render(scale=200 / 72, grayscale=True)
            rows = bytes(bitmap.buffer)
            grey = b"".join(
                rows[y * bitmap.stride : y * bitmap.stride + bitmap.width]
                for y in range(bitmap.height)
            )
            pictures.append((bitmap.width, bitmap.height, zlib.compress(grey)))
            pages.append(b"q 595 0 0 842 0 0 cm /Im Do Q")
    finally:
        source.close()
    return _pdf(pages, pictures)


def _pdf(pages: Sequence[bytes], pictures: Sequence[tuple[int, int, bytes]] = ()) -> bytes:
    first = 5
    each = 3 if pictures else 2
    kids = " ".join(f"{first + each * n} 0 R" for n in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
    ]
    for number, content in enumerate(pages):
        own = first + each * number
        image = f"/XObject << /Im {own + 2} 0 R >>" if pictures else ""
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {own + 1} 0 R "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> {image} >> >>".encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
        if pictures:
            wide, high, data = pictures[number]
            objects.append(
                f"<< /Type /XObject /Subtype /Image /Width {wide} /Height {high} /ColorSpace "
                f"/DeviceGray /BitsPerComponent 8 /Filter /FlateDecode /Length {len(data)} >>"
                "\nstream\n".encode()
                + data
                + b"\nendstream"
            )
    out = io.BytesIO(b"%PDF-1.4\n")
    out.seek(0, io.SEEK_END)
    places = []
    for number, body in enumerate(objects, start=1):
        places.append(out.tell())
        out.write(b"%d 0 obj\n%s\nendobj\n" % (number, body))
    start = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    out.writelines(b"%010d 00000 n \n" % place for place in places)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1))
    out.write(b"startxref\n%d\n%%%%EOF\n" % start)
    return out.getvalue()


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _zip(files: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            # A date of its own, so that the same document always gives the same bytes.
            archive.writestr(zipfile.ZipInfo(name, (2026, 1, 5, 8, 0, 0)), text)
    return out.getvalue()


# --- The 100 files ---

PLACES = ("2024/North office", "2025/Größe & Maß", "2025/South office/Rules", "2026")
SECRET_ADDRESS = "maria.sample@sample-mutual.example"
"""Stands in some documents. It may not reach a dataset."""

DOUBTFUL = (3, 19, 34)
WITH_ADDRESS = (0, 44, 57)
CHANGES_LATER = 1
"""This document gets a new version between two syncs."""

SHORT_PAGE = 61
"""The second page of this PDF is so short that both pages become one passage."""

TEXTS, WORDS, PAGES, PDFS, SCANS = 40, 12, 4, 12, 8


def guides() -> list[Guide]:
    """The documents that are not copies of others."""
    count = TEXTS + WORDS + PAGES + PDFS + SCANS
    # A text file has no headings, so it becomes one passage. It gets no third section, because
    # the app asks at most ten questions about a passage.
    found = [guide(n, sections=3 if n % 11 == 0 and n >= TEXTS else 2) for n in range(count)]
    departments = list(DEPARTMENTS)
    for n in DOUBTFUL:
        other = departments[(departments.index(found[n].department) + 2) % len(departments)]
        found[n] = replace(found[n], other_department=other)
    first, second = found[SHORT_PAGE].sections
    short = replace(second, facts=second.facts[:2], advice="")
    found[SHORT_PAGE] = replace(found[SHORT_PAGE], sections=(first, short))
    for n in WITH_ADDRESS:
        first, *rest = found[n].sections
        contact = f"The contact for the {found[n].title.lower()} is {SECRET_ADDRESS}."
        found[n] = replace(
            found[n], sections=(replace(first, facts=(*first.facts, contact)), *rest)
        )
    return found


def changed(it: Guide) -> Guide:
    """The next version: the last page is as before, and one amount on the first is new."""
    first, *rest = it.sections
    limit = first.facts[0].replace(" is ", " is now ")
    return replace(it, sections=(replace(first, facts=(limit, *first.facts[1:])), *rest))


def _with_another_amount(it: Guide) -> Guide:
    """The rule of last year: one amount is higher, and every other word is the same."""
    first, *rest = it.sections
    amount = next(word for word in first.facts[0].split() if word.isdigit())
    old = first.facts[0].replace(amount, str(int(amount) + 5000))
    return replace(it, sections=(replace(first, facts=(old, *first.facts[1:])), *rest))


def _in_other_words(it: Guide) -> Guide:
    def turn(fact: str) -> str:
        subject, _, value = fact.removesuffix(".").rpartition(" is ")
        return f"It is {value}: {subject[0].lower()}{subject[1:]}."

    return replace(
        it,
        sections=tuple(
            replace(one, facts=tuple(turn(fact) for fact in reversed(one.facts)))
            for one in it.sections
        ),
    )


def all_files() -> list[File]:
    every = guides()
    files: list[File] = []

    def add(name: str, content: bytes, fate: Fate = Fate.READ, **more: object) -> File:
        place = PLACES[len(files) % len(PLACES)]
        made = File(path=f"{place}/{name}", content=content, fate=fate, **more)  # type: ignore[arg-type]
        files.append(made)
        return made

    for n, it in enumerate(every):
        if n < TEXTS:
            add(f"{it.title}.txt", as_text(it), guide=it)
        elif n < TEXTS + WORDS:
            add(f"{it.title}.docx", as_word(it), guide=it, needs_reader=True)
        elif n < TEXTS + WORDS + PAGES:
            add(f"{it.title}.html", as_html(it), guide=it, needs_reader=True)
        else:
            is_scan = n >= TEXTS + WORDS + PAGES + PDFS
            content = as_pdf(it)
            add(
                f"{it.title}{' scan' if is_scan else ''}.pdf",
                as_scan(content) if is_scan else content,
                guide=it,
                needs_reader=True,
                has_pages=True,
                is_scan=is_scan,
            )

    def copy(n: int, name: str, content: bytes, fate: Fate, it: Guide | None = None) -> None:
        source = files[n]
        # Without a document reader the copy of a Word file cannot be read either.
        needs = {"needs_reader": source.needs_reader}
        add(name, content, fate, guide=it or source.guide, original=source.path, **needs)

    for n in (4, 9, 14, 41, 57, 70):
        name = files[n].path.rpartition("/")[2]
        copy(n, f"Copy of {name}", files[n].content, Fate.SAME_FILE)
    for n in (5, 10, 15, 20):
        text = as_old_text(every[n])
        copy(n, f"{every[n].title} from the old system.txt", text, Fate.SAME_TEXT)
    for n in (6, 11, 16, 21):
        text = files[n].content.replace(b"The person responsible", b"The colleague responsible", 1)
        copy(n, f"{every[n].title} draft.txt", text, Fate.NEAR_COPY)
    for n in (7, 12):
        it = _with_another_amount(every[n])
        copy(n, f"{every[n].title} old.txt", as_text(it), Fate.OTHER_NUMBER, it)
    for n in (8, 13):
        it = _in_other_words(every[n])
        copy(n, f"{every[n].title} short.txt", as_text(it), Fate.SAME_MEANING, it)

    for name, content in (
        ("Empty.txt", b""),
        ("Cut off.pdf", as_pdf(guide(90))[:700]),
        ("Not complete.docx", as_word(guide(91))[:600]),
        ("Locked.pdf", samples.pdf(["Made-up text."], password="made-up")),
        ("Film.mp4", b"\0\0\0\x18ftypmp42" + bytes(64)),
        ("Harmful.docx", as_word(guide(92))),
    ):
        add(name, content, Fate.DAMAGED)
    return files


def main(folder: Path) -> None:
    """Writes the files for a run by hand, and what the app should make of each."""
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise SystemExit(f"{folder} is not empty. Name an empty folder.")
    files = all_files()
    for file in files:
        target = folder / file.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(file.content)
    plan = [{"path": it.path, "fate": it.fate, "original": it.original} for it in files]
    written = json.dumps(plan, indent=2, ensure_ascii=False)
    (folder / "files.json").write_text(written, encoding="utf-8")
    print(f"{len(files)} files in {folder}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Name an empty folder for the files.")
    main(Path(sys.argv[1]))
