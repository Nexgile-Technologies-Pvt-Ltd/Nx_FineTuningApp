"""Keeps approval documents in the file store of the app."""

from __future__ import annotations

import importlib
from typing import Any, BinaryIO

from nx_engine.core.errors import NotAvailableError


class ArtifactDocuments:
    """Uses ``core.artifacts`` (E01.5). Until that part exists, attaching a document says so."""

    def put(self, stream: BinaryIO, kind: str) -> str:
        try:
            artifacts: Any = importlib.import_module("nx_engine.core.artifacts")
        except ModuleNotFoundError:
            raise NotAvailableError(
                "The app cannot store documents yet, so nothing was approved.",
                next_step="Use an open teacher, or wait for the version with the file store.",
                code="catalogue.documents_not_available",
            ) from None
        stored = artifacts.put(stream, kind)
        return str(getattr(stored, "digest", stored))
