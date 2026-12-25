"""A glossary as CSV: one row for each term.

The app writes the columns `id, term, language, synonyms, translations, hidden_names, definition, is_a,
part_of, broader, related, state`, and reads many other names for them. A person can also choose the columns.
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, fields

from ..terms import OWN, FileLink, FileMap, FileTerm, LinkKind, Name, NameRole
from .errors import MapFileError

_NAMES: Mapping[str, tuple[str, ...]] = {
    "id": ("id", "identifier", "code", "uri", "iri", "key", "nr", "nummer", "no", "número", "numéro"),
    "term": (
        "term", "label", "name", "preflabel", "preferred term", "preferred label", "concept", "word",
        "begriff", "bezeichnung", "benennung", "terme", "término", "termino",
    ),
    "language": ("language", "lang", "sprache", "langue", "idioma"),
    "synonyms": (
        "synonyms", "synonym", "altlabel", "alternative", "alternatives", "alternative names",
        "also known as", "other names", "abbreviation", "abbreviations", "abkürzung", "synonyme",
        "synonymes", "sinónimos", "sinonimos",
    ),
    "translations": ("translations", "translation", "übersetzung", "traduction", "traducción"),
    "hidden_names": ("hidden names", "hiddenlabel", "misspellings"),
    "definition": (
        "definition", "description", "meaning", "explanation", "beschreibung", "erklärung",
        "bedeutung", "définition", "definición", "descripción",
    ),
    "is_a": ("is a", "kind of", "type of", "subclass of", "ist ein"),
    "part_of": ("part of", "teil von", "partie de", "parte de"),
    "broader": ("broader", "parent", "broader term", "bt", "oberbegriff", "category"),
    "related": ("related", "related terms", "see also", "rt", "siehe auch", "verwandt", "voir aussi"),
}  # fmt: skip
_LINKS = {
    "is_a": LinkKind.IS_A,
    "part_of": LinkKind.PART_OF,
    "broader": LinkKind.BROADER,
    "related": LinkKind.RELATED,
}
_LANGUAGE = re.compile(r"(?<!\\)@([A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*)$")
#: A table program would run a cell that begins with one of these. The quote is taken off again when it is read.
_FORMULA = re.compile(r"^'?[=+\-@\t\r]")
_SEPARATORS = ("|", ";", "\n")
SHOWN_ROWS = 5


@dataclass(frozen=True, slots=True)
class Columns:
    """Which column of the file has what. The numbers begin at 0."""

    id: int | None = None
    term: int | None = None
    language: int | None = None
    synonyms: int | None = None
    translations: int | None = None
    """The main name in other languages."""
    hidden_names: int | None = None
    definition: int | None = None
    is_a: int | None = None
    part_of: int | None = None
    broader: int | None = None
    related: int | None = None


@dataclass(frozen=True, slots=True)
class Table:
    heads: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]

    def guess(self) -> Columns:
        """The columns whose heads the app knows."""
        found: dict[str, int] = {}
        for place, head in enumerate(self.heads):
            plain = " ".join(re.sub(r"[_\-.:]+", " ", head).casefold().split())
            for field, names in _NAMES.items():
                if field not in found and (plain in names or plain.replace(" ", "") in names):
                    found[field] = place
                    break
        return Columns(**found)


def read_table(data: bytes) -> Table:
    text = _decode(data)
    sample = text[:20_000]
    first = sample.split("\n", 1)[0]
    delimiter = max(",;\t", key=first.count)
    try:
        rows = [
            tuple(cell.strip() for cell in row)
            for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=False)
            if any(cell.strip() for cell in row)
        ]
    except csv.Error as error:
        raise MapFileError(
            f"The table cannot be read: {error}.",
            next_step="Save it again as CSV with UTF-8, and choose that file.",
        ) from error
    if len(rows) < 2:
        raise MapFileError(
            "The table has no rows below its first line.",
            next_step="The first line has to hold the names of the columns, and each other line one term.",
        )
    return Table(rows[0], tuple(rows[1:]))


def _decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        # What Excel writes on a Windows computer in Western Europe and America.
        return data.decode("cp1252", errors="replace")


def use_columns(table: Table, columns: Columns) -> FileMap:
    left_out: Counter[str] = Counter()

    def cell(row: Sequence[str], place: int | None) -> str:
        return _without_quote(row[place]) if place is not None and place < len(row) else ""

    separators = {
        field.name: _separator(cell(row, getattr(columns, field.name)) for row in table.rows)
        for field in fields(Columns)
    }

    def cells(row: Sequence[str], name: str) -> list[str]:
        value = cell(row, getattr(columns, name))
        return [part for part in _split(value, separators[name]) if part]

    terms: list[FileTerm] = []
    used: list[tuple[str, ...]] = []
    for row in table.rows:
        label = cell(row, columns.term)
        if not label:
            left_out["Rows without a term"] += 1
            continue
        own = cell(row, columns.language) or None
        names = [_name(text, own, NameRole.SYNONYM) for text in cells(row, "synonyms")]
        names += [_name(text, own, NameRole.LABEL) for text in cells(row, "translations")]
        names += [_name(text, own, NameRole.HIDDEN) for text in cells(row, "hidden_names")]
        used.append(row)
        terms.append(
            FileTerm(
                label=label,
                identifier=cell(row, columns.id) or None,
                language=own,
                definition=cell(row, columns.definition),
                names=tuple(name for name in dict.fromkeys(names) if name.text != label),
            )
        )
    by_id: defaultdict[str, list[int]] = defaultdict(list)
    by_label: defaultdict[str, list[int]] = defaultdict(list)
    for number, term in enumerate(terms):
        if term.identifier:
            by_id[term.identifier].append(number)
        by_label[term.label.casefold()].append(number)
    links: dict[FileLink, None] = {}
    for number, line in enumerate(used):
        for name, kind in _LINKS.items():
            for value in cells(line, name):
                found = by_id.get(value) or by_label.get(value.casefold()) or []
                if len(found) == 1 and found[0] != number:
                    links[FileLink(number, kind, found[0])] = None
                elif len(found) > 1:
                    left_out["Links to a word that more than one term has"] += 1
                elif not found:
                    left_out["Links to terms that are not in the file"] += 1
    unused = set(range(len(table.heads))) - {getattr(columns, it.name) for it in fields(Columns)}
    for place in sorted(unused):
        if table.heads[place].casefold() != "state":
            left_out[f"Column “{table.heads[place] or place + 1}”"] += sum(
                bool(cell(row, place)) for row in table.rows
            )
    return FileMap(tuple(terms), tuple(links), {key: n for key, n in left_out.items() if n})


def _separator(cells: Iterable[str]) -> str | None:
    """The first of these signs that the column uses at all. A comma can be part of a name."""
    seen = [cell for cell in cells if cell]
    return next((sign for sign in _SEPARATORS if any(sign in cell for cell in seen)), None)


def _split(value: str, separator: str | None) -> list[str]:
    if separator is None:
        return [value.strip()]
    parts = re.split(rf"(?<!\\){re.escape(separator)}", value)
    return [part.replace(f"\\{separator}", separator).strip() for part in parts]


def _name(text: str, language: str | None, role: NameRole) -> Name:
    found = _LANGUAGE.search(text)
    if found and " " not in text[found.start() :] and found.start() > 0:
        return Name(text[: found.start()].strip(), found.group(1), role)
    return Name(text.replace("\\@", "@"), language, role)


def write_table(content: FileMap, states: Mapping[int, str]) -> bytes:
    """The table with all that the app uses. `states` has the state of each term, by its place."""
    links: defaultdict[tuple[int, LinkKind], list[str]] = defaultdict(list)
    ids = [term.identifier or f"{OWN}{number}" for number, term in enumerate(content.terms)]
    for link in content.links:
        links[link.source, link.kind].append(ids[link.target])
    out = io.StringIO(newline="")
    # Always in quotes, so that a line break or a comma in a definition does no harm.
    writer = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writerow([*(it.name for it in fields(Columns)), "state"])
    for number, term in enumerate(content.terms):

        def names(role: NameRole, term: FileTerm = term) -> str:
            return _join(
                _with_language(name, term.language) for name in term.names if name.role is role
            )

        writer.writerow(
            _with_quote(value)
            for value in (
                ids[number],
                term.label,
                term.language or "",
                names(NameRole.SYNONYM),
                names(NameRole.LABEL),
                names(NameRole.HIDDEN),
                term.definition,
                *(_join(links[number, kind]) for kind in _LINKS.values()),
                states.get(number, ""),
            )
        )
    return "\ufeff".encode() + out.getvalue().encode()


def _join(values: Iterable[str]) -> str:
    return "|".join(value.replace("|", "\\|") for value in values)


def _with_language(name: Name, usual: str | None) -> str:
    if name.language and name.language != usual:
        return f"{name.text}@{name.language}"
    found = _LANGUAGE.search(name.text)
    return (
        name.text
        if found is None
        else f"{name.text[: found.start()]}\\{name.text[found.start() :]}"
    )


def _with_quote(value: str) -> str:
    return f"'{value}" if _FORMULA.match(value) else value


def _without_quote(value: str) -> str:
    return value[1:] if value.startswith("'") and _FORMULA.match(value) else value
