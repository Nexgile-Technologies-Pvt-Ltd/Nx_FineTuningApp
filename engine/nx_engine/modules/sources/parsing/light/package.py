"""Opens Office files: ZIP archives with XML inside."""

from __future__ import annotations

import posixpath
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from typing import BinaryIO
from xml.etree.ElementTree import Element, ParseError

from defusedxml import ElementTree  # type: ignore[import-untyped]
from defusedxml.common import DefusedXmlException  # type: ignore[import-untyped]

from nx_engine.modules.sources import problems
from nx_engine.modules.sources.parsers import ParseFailedError

MAX_PART = 200 * 1024**2
"""One XML part, unpacked. This reader runs inside the engine, so it takes less than the document
reader, which has a program of its own (proposed)."""

RELATION = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_UNREADABLE = (
    ParseError,
    DefusedXmlException,
    KeyError,
    zipfile.BadZipFile,
    NotImplementedError,
    RuntimeError,
    EOFError,
    ValueError,
)


class Package:
    def __init__(self, archive: zipfile.ZipFile) -> None:
        self._archive = archive
        self._names = set(archive.namelist())

    def has(self, name: str) -> bool:
        return name in self._names

    @contextmanager
    def open(self, name: str) -> Iterator[BinaryIO]:
        if self._archive.getinfo(name).file_size > MAX_PART:
            raise ParseFailedError(problems.too_much_inside())
        with self._archive.open(name) as part:
            yield part  # type: ignore[misc]

    def tree(self, name: str) -> Element:
        with self.open(name) as part:
            root: Element = ElementTree.parse(part, forbid_dtd=True).getroot()
            return root

    def walk(self, name: str, ends: tuple[str, ...]) -> Iterator[Element]:
        """Gives each of these elements when it is complete, and forgets it afterwards. A sheet
        with a million rows does not fit in memory as a tree."""
        with self.open(name) as part:
            above: list[Element] = []
            for event, element in ElementTree.iterparse(
                part, events=("start", "end"), forbid_dtd=True
            ):
                if event == "start":
                    above.append(element)
                    continue
                above.pop()
                if element.tag in ends:
                    yield element
                    if above:
                        above[-1].remove(element)

    def relations(self, name: str) -> dict[str, tuple[str, str]]:
        """What another part points to, by its ID: the kind of the relation, and the part."""
        folder, _, file = name.rpartition("/")
        listed = f"{folder}/_rels/{file}.rels"
        if not self.has(listed):
            return {}
        found = {}
        for relation in self.tree(listed):
            if relation.get("TargetMode") == "External":
                continue
            target = relation.get("Target", "")
            path = posixpath.normpath(posixpath.join("/" + folder, target)).lstrip("/")
            kind = relation.get("Type", "").rpartition("/")[2]
            found[relation.get("Id", "")] = (kind, path)
        return found


@contextmanager
def open_package(file: BinaryIO) -> Iterator[Package]:
    """Every error of a broken file becomes one that the user can understand."""
    file.seek(0)
    try:
        with zipfile.ZipFile(file) as archive:
            yield Package(archive)
    except _UNREADABLE as error:
        raise ParseFailedError(problems.not_parsed()) from error
