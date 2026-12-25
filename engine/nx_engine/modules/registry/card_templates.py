"""The customer's own template for a card or for the list of all models.

A template is a document with places such as ``{{ Purpose }}``: Word, Markdown, web page or
plain text. For the list it is a CSV file, and the places are the names in its first line. A
person says which field goes into which place.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from html import escape, unescape
from pathlib import PurePath

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.registry import RegistryError
from nx_engine.contracts.security import LOCAL_USER, Actor, Audit
from nx_engine.core.ids import new_id
from nx_engine.modules.registry.card_pages import COLUMNS, csv_text
from nx_engine.modules.registry.cards import CardKind, InventoryRow
from nx_engine.modules.registry.models import CardTemplateRow
from nx_engine.modules.registry.ports import Clock, FileStore, OpenSession

MAX_TEMPLATE = 5 * 1024 * 1024
MAX_UNPACKED = 50 * 1024 * 1024
MAX_PLACES = 200
MAX_COLUMN = 200
_PLACE = re.compile(r"\{\{\s*([^{}\n]{1,100}?)\s*\}\}")
_WORD_TEXT = re.compile(r"(<w:t(?:\s[^>]*)?>)([^<]*)(</w:t>)|<w:p[\s>]|</w:p>|<w:tab/>|<w:br/>")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\ud800-\udfff\ufffe\uffff]")
_WORD_PARTS = re.compile(r"word/(?:document|header\d*|footer\d*|footnotes|endnotes)\.xml")


class TemplateFormat(StrEnum):
    WORD = "docx"
    MARKDOWN = "md"
    HTML = "html"
    TEXT = "txt"
    CSV = "csv"


MEDIA_TYPES: Mapping[TemplateFormat, str] = {
    TemplateFormat.WORD: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    TemplateFormat.MARKDOWN: "text/markdown; charset=utf-8",
    TemplateFormat.HTML: "text/html; charset=utf-8",
    TemplateFormat.TEXT: "text/plain; charset=utf-8",
    TemplateFormat.CSV: "text/csv; charset=utf-8",
}
_ENDINGS = {
    ".docx": TemplateFormat.WORD,
    ".md": TemplateFormat.MARKDOWN,
    ".markdown": TemplateFormat.MARKDOWN,
    ".html": TemplateFormat.HTML,
    ".htm": TemplateFormat.HTML,
    ".txt": TemplateFormat.TEXT,
    ".csv": TemplateFormat.CSV,
}


class TemplateNotFoundError(RegistryError):
    code = "registry.template_not_found"
    status = 404
    next_step = "Choose another template, or add yours again."


class TemplateNotUsableError(RegistryError):
    code = "registry.template_not_usable"
    status = 422
    next_step = "Write places such as {{ Purpose }} into your document, and add it again."


@dataclass(frozen=True, slots=True, kw_only=True)
class CardTemplate:
    id: str
    kind: CardKind
    name: str
    file_name: str
    format: TemplateFormat
    matches: Mapping[str, str | None]
    """Each place, and the key of its field. None when nobody matched it: the place then stays
    in the document, so that a person can fill it in."""
    changed_by: str
    changed_at: datetime


# Read and fill a document


def find_places(kind: CardKind, file_name: str, data: bytes) -> tuple[TemplateFormat, list[str]]:
    """The format, and the places in the order of the document, each once."""
    if len(data) > MAX_TEMPLATE:
        raise TemplateNotUsableError(
            "The template is larger than 5 MB.", next_step="Take the pictures out of it."
        )
    found = _ENDINGS.get(PurePath(file_name).suffix.lower())
    is_list = kind is CardKind.INVENTORY
    if found is None or (found is TemplateFormat.CSV) is not is_list:
        wanted = "a CSV file" if is_list else "a Word (.docx), Markdown, HTML or text file"
        raise TemplateNotUsableError(
            f"A template of this kind has to be {wanted}.",
            next_step="Save your template in that format, and add it again.",
        )
    if found is TemplateFormat.CSV:
        try:
            head = next(csv.reader(io.StringIO(_decode(data)), _dialect(_decode(data))), [])
        except csv.Error:  # A field that is too long, such as a quote that nobody closed.
            head = []
        places = [it.strip() for it in head if it.strip()]
        if any(len(it) > MAX_COLUMN for it in places):
            places = []
    elif found is TemplateFormat.WORD:
        texts = _word_parts(data).values()
        places = [it for text in texts for it in _PLACE.findall(_joined(text)[0])]
    else:
        places = _PLACE.findall(_decode(data))
        if found is TemplateFormat.HTML:
            places = [unescape(it) for it in places]
    places = list(dict.fromkeys(places))
    if not places:
        raise TemplateNotUsableError(
            "The first line has no names of columns."
            if is_list
            else "The app found no place such as {{ Purpose }} in this document.",
            next_step="Write the names of your columns into the first line, and add it again."
            if is_list
            else TemplateNotUsableError.next_step,
        )
    if len(places) > MAX_PLACES:
        raise TemplateNotUsableError(
            f"The template has {len(places)} places. The app takes at most {MAX_PLACES}."
        )
    return found, places


def fill(
    format: TemplateFormat,
    data: bytes,
    matches: Mapping[str, str | None],
    values: Mapping[str, str],
) -> bytes:
    """Puts each value into its place. A place without a field stays as it is."""

    def value_of(place: str) -> str | None:
        key = matches.get(place)
        return None if key is None else values.get(key)

    if format is TemplateFormat.WORD:
        return _fill_word(data, value_of)
    text = _decode(data)
    is_page = format is TemplateFormat.HTML

    def put(found: re.Match[str]) -> str:
        value = value_of(unescape(found[1]) if is_page else found[1])
        if value is None:
            return found[0]
        return escape(value).replace("\n", "<br>") if is_page else value

    return _PLACE.sub(put, text).encode()


def fill_list(
    data: bytes, matches: Mapping[str, str | None], rows: Iterable[InventoryRow]
) -> bytes:
    """The customer's columns in their order. A column without a field stays empty."""
    text = _decode(data)
    dialect = _dialect(text)
    head = next(csv.reader(io.StringIO(text), dialect), [])
    by_key = {it.key: it for it in COLUMNS}
    columns = [by_key.get(matches.get(name.strip()) or "") for name in head]
    lines = ([it.text(row) if it else "" for it in columns] for row in rows)
    return csv_text(head, lines, delimiter=dialect.delimiter).encode()


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _dialect(text: str) -> type[csv.Dialect]:
    """Excel writes ``;`` between the columns in countries that write 1,5."""
    first = text.partition("\n")[0]

    class Found(csv.excel):
        delimiter = max(",;\t", key=first.count)

    return Found


# Word: the text of one place can lie in several pieces, because Word splits it where the
# spelling check or a change of the format begins. Only the text between <w:t> tags changes.


def _word_parts(data: bytes) -> dict[str, str]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(it.file_size for it in archive.infolist()) > MAX_UNPACKED:
                raise TemplateNotUsableError("The template is too large when it is unpacked.")
            if archive.testzip() is not None:
                raise zipfile.BadZipFile
            return {
                it: archive.read(it).decode("utf-8")
                for it in archive.namelist()
                if _WORD_PARTS.fullmatch(it)
            }
    except (zipfile.BadZipFile, UnicodeDecodeError, RuntimeError) as error:
        raise TemplateNotUsableError(
            "This is not a Word document that the app can read.",
            next_step="Open it in Word, save it as .docx, and add it again.",
        ) from error


def _joined(xml: str) -> tuple[str, list[tuple[int, re.Match[str]]]]:
    """The text of all pieces, and where each piece begins in it. A new paragraph is a new
    line, so no place goes across two of them."""
    text, pieces = "", []
    for found in _WORD_TEXT.finditer(xml):
        if found[1] is None:
            text += "\n"
        else:
            pieces.append((len(text), found))
            text += unescape(found[2])
    return text, pieces


def _fill_word(data: bytes, value_of: Callable[[str], str | None]) -> bytes:
    parts = _word_parts(data)
    target = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(data)) as source,
        zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as made,
    ):
        for info in source.infolist():
            if info.filename in parts:
                made.writestr(info, _fill_xml(parts[info.filename], value_of).encode())
            else:
                made.writestr(info, source.read(info))
    return target.getvalue()


def _fill_xml(xml: str, value_of: Callable[[str], str | None]) -> str:
    text, pieces = _joined(xml)
    # What stands at each character of the text now. A place becomes its value at its first
    # character, and nothing at the others.
    new: dict[int, str] = {}
    for found in _PLACE.finditer(text):
        value = value_of(found[1])
        if value is not None:
            new |= dict.fromkeys(range(found.start(), found.end()), "")
            new[found.start()] = _word(value)
    out, at = [], 0
    for start, piece in pieces:
        letters = unescape(piece[2])
        if not any(start + n in new for n in range(len(letters))):
            continue
        filled = "".join(
            new.get(start + n, escape(letter, quote=False)) for n, letter in enumerate(letters)
        )
        out += [xml[at : piece.start()], '<w:t xml:space="preserve">', filled, "</w:t>"]
        at = piece.end()
    return "".join([*out, xml[at:]])


def _word(value: str) -> str:
    """Text for Word. A new line is a tag of its own, and XML allows no control characters."""
    line = '</w:t><w:br/><w:t xml:space="preserve">'
    return line.join(escape(_CONTROL.sub("", it), quote=False) for it in value.splitlines())


# Which field goes where


def guess(places: Sequence[str], fields: Mapping[str, str]) -> dict[str, str | None]:
    """A first match by name. ``fields`` has the key and the label of each field."""
    names = {_plain(it): key for key, label in fields.items() for it in (label, key)}
    return {place: names.get(_plain(place)) for place in places}


def _plain(name: str) -> str:
    return re.sub(r"[\W_]+", "", name.casefold())


class Templates:
    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        files: FileStore,
        audit: Audit,
        clock: Clock,
    ) -> None:
        self._session = session
        self._read = read_session
        self._files = files
        self._audit = audit
        self._clock = clock

    def list(self, kind: CardKind | None = None) -> tuple[CardTemplate, ...]:
        with self._read() as session:
            query = select(CardTemplateRow).order_by(CardTemplateRow.name, CardTemplateRow.id)
            if kind is not None:
                query = query.where(CardTemplateRow.kind == kind.value)
            return tuple(_template(row) for row in session.scalars(query))

    def get(self, template_id: str) -> CardTemplate:
        with self._read() as session:
            return _template(_load(session, template_id))

    def add(
        self,
        kind: CardKind,
        name: str,
        file_name: str,
        data: bytes,
        fields: Mapping[str, str],
        *,
        actor: Actor = LOCAL_USER,
    ) -> CardTemplate:
        """Stores the document, with a first guess which field goes into which place."""
        format, places = find_places(kind, file_name, data)
        row = CardTemplateRow(
            id=new_id(),
            kind=kind.value,
            name=name.strip() or PurePath(file_name).stem,
            file_name=PurePath(file_name).name,
            format=format.value,
            digest=self._files.put(io.BytesIO(data), "template", size=len(data)),
            matches=guess(places, fields),
            changed_by=actor.name,
            changed_at=self._clock(),
        )
        with self._session() as session:
            session.add(row)
            session.flush()
            self._files.use(
                row.digest,
                "registry.card_template",
                row.id,
                label=f"Template “{row.name}”",
                file_name=row.file_name,
            )
            self._record(session, "registry.card_template_added", row, actor)
            return _template(row)

    def match(
        self,
        template_id: str,
        matches: Mapping[str, str | None],
        fields: Mapping[str, str],
        *,
        actor: Actor = LOCAL_USER,
    ) -> CardTemplate:
        with self._session() as session:
            row = _load(session, template_id)
            if unknown := [it for it in matches if it not in row.matches]:
                raise TemplateNotUsableError(f"The template has no place “{unknown[0]}”.")
            if wrong := [it for it in matches.values() if it is not None and it not in fields]:
                raise TemplateNotUsableError(f"There is no field “{wrong[0]}”.")
            row.matches = {**row.matches, **matches}
            row.changed_by, row.changed_at = actor.name, self._clock()
            self._record(session, "registry.card_template_changed", row, actor)
            return _template(row)

    def remove(self, template_id: str, *, actor: Actor = LOCAL_USER) -> None:
        with self._session() as session:
            row = _load(session, template_id)
            self._record(session, "registry.card_template_removed", row, actor)
            session.delete(row)
        self._files.release("registry.card_template", template_id)

    def read(self, template_id: str) -> tuple[CardTemplate, bytes]:
        with self._read() as session:
            row = _load(session, template_id)
            found, digest = _template(row), row.digest
        with self._files.open(digest) as stream:
            return found, stream.read()

    def _record(self, session: Session, action: str, row: CardTemplateRow, actor: Actor) -> None:
        details = {"name": row.name, "card": row.kind}
        self._audit.record(
            action, "registry.card_template", row.id, details, actor=actor, session=session
        )


def _load(session: Session, template_id: str) -> CardTemplateRow:
    row = session.get(CardTemplateRow, template_id)
    if row is None:
        raise TemplateNotFoundError(f"There is no template with the ID {template_id}.")
    return row


def _template(row: CardTemplateRow) -> CardTemplate:
    return CardTemplate(
        id=row.id,
        kind=CardKind(row.kind),
        name=row.name,
        file_name=row.file_name,
        format=TemplateFormat(row.format),
        matches=dict(row.matches),
        changed_by=row.changed_by,
        changed_at=row.changed_at,
    )
