"""Keeps approval documents in the file store of the app."""

from __future__ import annotations

from typing import BinaryIO

from nx_engine.core import artifacts


class ArtifactDocuments:
    """The store of the core (E01.5). `Approvals` says who uses a document."""

    def put(self, stream: BinaryIO, kind: str) -> str:
        return artifacts.put(stream, kind)

    def keep(self, digest: str, approval_id: str, label: str, file_name: str) -> None:
        artifacts.use(digest, "catalogue.approval", approval_id, label=label, file_name=file_name)
