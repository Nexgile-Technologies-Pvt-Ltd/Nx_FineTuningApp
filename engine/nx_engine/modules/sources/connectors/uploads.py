"""Files that the user dropped into the app. They are already in the store."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import BinaryIO, ClassVar

from nx_engine.modules.sources import problems
from nx_engine.modules.sources.connectors.base import ReadStream, Scan, SourceItem


@dataclass(frozen=True, slots=True)
class Upload:
    path: str
    digest: str
    size: int
    modified_at: datetime | None = None


class UploadsConnector:
    """One batch of uploads, looked at as a source that only ever adds files."""

    kind: ClassVar[str] = "uploads"

    def __init__(
        self,
        uploads: Sequence[Upload],
        open_file: Callable[[str], AbstractContextManager[BinaryIO]],
    ) -> None:
        self._uploads = {upload.path: upload for upload in uploads}
        self._open_file = open_file

    def check(self) -> None:
        """The files are in the store, so there is no connection that can fail."""

    def list_items(self) -> Iterator[SourceItem]:
        for upload in self._uploads.values():
            yield SourceItem(
                id=upload.path,
                path=upload.path,
                size=upload.size,
                version=upload.digest,
                modified_at=upload.modified_at,
                problem=problems.empty() if upload.size == 0 else None,
            )

    def list_changes(self, marker: str | None) -> Scan:
        """A batch says nothing about earlier uploads, so nothing counts as deleted."""
        return Scan(self.list_items(), full=False)

    def refresh_item(self, item: SourceItem) -> SourceItem | None:
        return item if item.id in self._uploads else None

    def open_item(self, item: SourceItem) -> AbstractContextManager[ReadStream]:
        return self._open_file(self._uploads[item.id].digest)

    def close(self) -> None:
        """Nothing stays open between the calls."""
