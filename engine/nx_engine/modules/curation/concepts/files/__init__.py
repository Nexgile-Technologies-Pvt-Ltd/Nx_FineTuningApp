"""Reads and writes concept maps as CSV, and as RDF and OWL."""

from __future__ import annotations

from enum import StrEnum

from ..terms import FileMap
from .errors import MapFileError
from .rdf import read_rdf, write_rdf
from .table import Columns, Table, read_table, use_columns, write_table

LARGEST = 20_000_000
"""(proposed) A file of this size has about 200,000 statements and takes some seconds to read."""


class MapFormat(StrEnum):
    CSV = "csv"
    SKOS_TURTLE = "skos_turtle"
    SKOS_XML = "skos_xml"
    OWL_XML = "owl_xml"


#: The end of the name of a file, and what it is for a program that opens it.
ENDINGS = {
    MapFormat.CSV: (".csv", "text/csv; charset=utf-8"),
    MapFormat.SKOS_TURTLE: (".ttl", "text/turtle; charset=utf-8"),
    MapFormat.SKOS_XML: (".rdf", "application/rdf+xml"),
    MapFormat.OWL_XML: (".owl", "application/rdf+xml"),
}


def read_file(
    data: bytes, name: str, *, language: str | None, columns: Columns | None = None
) -> tuple[FileMap | None, Table | None]:
    """Read a file. A table without a known column for the terms gives no map, until a person chooses one."""
    if not data.strip():
        raise MapFileError("The file is empty.", next_step="Choose another file.")
    if len(data) > LARGEST:
        raise MapFileError(
            f"The file is larger than {LARGEST // 1_000_000} MB.",
            next_step="Split it, or export only the terms that you need.",
        )
    if not _is_table(data, name):
        return read_rdf(data, name, language=language), None
    table = read_table(data)
    chosen = columns or table.guess()
    return (None if chosen.term is None else use_columns(table, chosen)), table


def write_file(content: FileMap, to: MapFormat, *, notes: dict[int, str] | None = None) -> bytes:
    if to is MapFormat.CSV:
        return write_table(content, notes or {})
    return write_rdf(content, to is MapFormat.OWL_XML, xml=to is not MapFormat.SKOS_TURTLE)


def _is_table(data: bytes, name: str) -> bool:
    ending = name.casefold().rpartition(".")[2]
    if ending in ("csv", "tsv", "txt"):
        return True
    return ending not in (
        "rdf",
        "owl",
        "ttl",
        "nt",
        "xml",
        "n3",
        "jsonld",
        "json",
        "owx",
        "ofn",
        "omn",
    )


__all__ = [
    "ENDINGS",
    "LARGEST",
    "Columns",
    "MapFileError",
    "MapFormat",
    "Table",
    "read_file",
    "write_file",
]
