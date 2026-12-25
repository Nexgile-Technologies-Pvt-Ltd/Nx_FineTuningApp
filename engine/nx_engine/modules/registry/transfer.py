"""``Exports`` for the other modules: the same exports and imports as on the page."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from nx_engine.contracts.registry import (
    Export,
    ExportChoice,
    ExportWanted,
    Imported,
    ReceivedExport,
)
from nx_engine.modules.registry.exports import Exporter
from nx_engine.modules.registry.receive import Receiver


class Transfer:
    def __init__(self, exporter: Exporter, receiver: Receiver) -> None:
        self._exporter = exporter
        self._receiver = receiver

    def choice(self, version_id: str) -> ExportChoice:
        return self._exporter.choice(version_id)

    def prepare(self, version_id: str, wanted: ExportWanted) -> Export:
        return self._exporter.prepare(version_id, wanted)

    def get(self, export_id: str) -> Export:
        return self._exporter.get(export_id)

    def stream(self, export_id: str) -> Iterator[bytes]:
        return self._exporter.stream(export_id)

    def look(self, file: Path) -> ReceivedExport:
        return self._receiver.look(file)

    def take_in(
        self,
        file: Path,
        *,
        line_id: str,
        note: str,
        with_datasets: bool = True,
        with_tests: bool = True,
    ) -> Imported:
        return self._receiver.take_in(
            file, line_id=line_id, note=note, with_datasets=with_datasets, with_tests=with_tests
        )
