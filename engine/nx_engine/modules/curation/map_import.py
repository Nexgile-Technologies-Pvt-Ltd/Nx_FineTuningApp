"""Takes a concept map from a file into the map of a project (CUR-12).

The identifier of the file is what counts. A second import of the same file changes nothing, and a newer one
brings its changes. Everything that is new or different is a draft until a person confirms it.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field

import sqlalchemy as sa

from nx_engine.contracts.security import Security
from nx_engine.core import db, registry

from .concept_map import BackToDraft, EntryOrigin, EntryState, folded, link_key, new_entry
from .concepts.files import Columns, MapFileError, Table, read_file
from .concepts.terms import OWN, EntryKind, FileMap, FileTerm
from .models import MapEntryRow

LONGEST_FILE_NAME = 120
SHOWN = 5


@dataclass(frozen=True, slots=True)
class ImportPreview:
    """What a file has, before anything is saved."""

    #: Only for a table: its columns with some values, and which one is taken for what.
    table: Table | None
    columns: Columns | None
    terms: int = 0
    names: int = 0
    links: int = 0
    already_there: int = 0
    """Terms that the map has already, by their identifier or their name."""
    examples: tuple[FileTerm, ...] = ()
    left_out: Mapping[str, int] = field(default_factory=dict)
    refers_to: tuple[str, ...] = ()


class MapImport:
    def preview(
        self, project_id: str, name: str, data: bytes, columns: Columns | None = None
    ) -> ImportPreview:
        content, table = read_file(data, name, language=None, columns=columns)
        chosen = (columns or table.guess()) if table is not None else None
        if content is None:
            return ImportPreview(table, chosen)
        known = _Known(project_id)
        return ImportPreview(
            table,
            chosen,
            terms=len(content.terms),
            names=sum(len(term.names) for term in content.terms),
            links=len(content.links),
            already_there=sum(known.term(term) is not None for term in content.terms),
            examples=content.terms[:SHOWN],
            left_out=content.left_out,
            refers_to=content.refers_to,
        )

    def save(
        self, project_id: str, name: str, data: bytes, columns: Columns | None = None
    ) -> Counter[str]:
        """Returns how many entries are new, changed and as they were."""
        content, _ = read_file(data, name, language=None, columns=columns)
        if content is None or not content.terms:
            raise MapFileError(
                "The file has no terms that the app can read.",
                next_step="Choose the column with the terms, or another file.",
            )
        source = " ".join(name.split())[-LONGEST_FILE_NAME:]
        counts, rows, changes = _Known(project_id).take(content, source)
        with db.session() as session:
            for row_id, values in changes.items():
                session.execute(
                    sa.update(MapEntryRow).where(MapEntryRow.id == row_id).values(**values)
                )
            session.add_all(rows)
            registry.get(Security).audit.record(
                "curation.map_imported",
                "concept_map",
                project_id,
                {"digest": hashlib.sha256(data).hexdigest(), **counts},
                project_id=project_id,
                session=session,
            )
        return counts


class _Known:
    """What the map has, and how the entries of a file fit to it."""

    def __init__(self, project_id: str) -> None:
        self._project_id = project_id
        self._by_identifier: dict[str, MapEntryRow] = {}
        self._by_id: dict[str, MapEntryRow] = {}
        self._by_name: defaultdict[str, list[MapEntryRow]] = defaultdict(list)
        self._names: dict[tuple[str | None, str, str | None], MapEntryRow] = {}
        self._links: set[tuple[str | None, ...]] = set()
        row = MapEntryRow
        with db.read_session() as session:
            rows = session.scalars(sa.select(row).where(row.project_id == project_id)).all()
        for it in rows:
            if it.kind == EntryKind.LINK:
                self._links.add(link_key(it))
            elif it.kind == EntryKind.SYNONYM:
                self._names[it.term_id, it.text, it.language] = it
            else:
                self._by_id[it.id] = it
                if it.identifier is not None:
                    self._by_identifier[it.identifier] = it
                elif it.state != EntryState.REJECTED:
                    self._by_name[it.folded].append(it)

    def term(self, term: FileTerm) -> MapEntryRow | None:
        """The same term in the map, or None when it is new."""
        key = term.identifier
        if key is not None:
            if key.startswith(OWN):  # this app gave it, when it wrote the file
                return self._by_id.get(key.removeprefix(OWN))
            if key in self._by_identifier:
                return self._by_identifier[key]
        same = self._by_name.get(folded(term.label), [])
        # With two terms of this name, nobody can say which one is meant.
        return same[0] if len(same) == 1 else None

    def take(
        self, content: FileMap, source: str
    ) -> tuple[Counter[str], list[MapEntryRow], dict[str, dict[str, object]]]:
        counts: Counter[str] = Counter(new=0, changed=0, as_before=0)
        rows: list[MapEntryRow] = []
        changes: dict[str, dict[str, object]] = {}
        ids: list[str] = []
        used: set[str] = set()
        for term in content.terms:
            known = self.term(term)
            if known is not None and known.id in used:
                known = None
            if known is None:
                row = new_entry(self._project_id, EntryKind.TERM, EntryOrigin.FILE, source)
                row.text, row.folded, row.language = term.label, folded(term.label), term.language
                row.definition, row.identifier = term.definition, _outside(term.identifier)
                row.file_digest = _digest(term)
                rows.append(row)
                ids.append(row.id)
                counts["new"] += 1
                continue
            used.add(known.id)
            ids.append(known.id)
            values = _changes(known, term, source)
            counts["changed" if values else "as_before"] += 1
            if values:
                changes[known.id] = values
        for term_id, term in zip(ids, content.terms, strict=True):
            for name in term.names:
                key = (term_id, name.text, name.language)
                if key in self._names:
                    counts["as_before"] += 1
                    continue
                row = new_entry(self._project_id, EntryKind.SYNONYM, EntryOrigin.FILE, source)
                row.term_id, row.text, row.folded = term_id, name.text, folded(name.text)
                row.language, row.role = name.language, name.role
                self._names[key] = row
                rows.append(row)
                counts["new"] += 1
        for link in content.links:
            row = new_entry(self._project_id, EntryKind.LINK, EntryOrigin.FILE, source)
            row.term_id, row.link_kind, row.target_id = (
                ids[link.source],
                link.kind,
                ids[link.target],
            )
            if row.term_id == row.target_id or link_key(row) in self._links:
                counts["as_before"] += 1
                continue
            self._links.add(link_key(row))
            rows.append(row)
            counts["new"] += 1
        return counts, rows, changes


def _changes(known: MapEntryRow, term: FileTerm, source: str) -> dict[str, object]:
    """What a file changes in a term that is there."""
    digest = _digest(term)
    if known.file_digest == digest:
        return {}  # A correction by a person stays, because the file says the same as last time.
    if (term.identifier or "").startswith(OWN) and (
        known.text == term.label and known.definition == term.definition
    ):
        return {}
    values: dict[str, object] = {"file_digest": digest}
    if known.identifier is None and (outside := _outside(term.identifier)) is not None:
        values["identifier"] = outside
    new_name = known.text != term.label
    if new_name and folded(term.label) != known.folded:
        values |= {"text": term.label, "folded": folded(term.label), "places": None}
    if term.definition and known.definition != term.definition:
        values["definition"] = term.definition
    if term.language is not None and known.language != term.language:
        values["language"] = term.language
    if {"text", "definition"} & values.keys():
        values["source_name"] = source
        if known.state == EntryState.CONFIRMED:
            values |= {"state": EntryState.DRAFT, "reason": BackToDraft.FILE_CHANGED}
    return values


def _outside(identifier: str | None) -> str | None:
    return None if identifier is None or identifier.startswith(OWN) else identifier


def _digest(term: FileTerm) -> str:
    said = json.dumps([term.label, term.language, term.definition])
    return hashlib.sha256(said.encode()).hexdigest()[:24]
