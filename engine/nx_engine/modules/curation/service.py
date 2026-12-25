"""What `curation` does: the parts of this module, put together."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

from nx_engine.contracts.curation import (
    Chunk,
    ChunkFilter,
    ChunkPage,
    Curation,
    DatasetUse,
    StaleReason,
)
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Security
from nx_engine.core import registry

from .categories import Categories
from .chunks import Chunks
from .classification import Classification
from .duplicates import Duplicates
from .edits import ChunkEdits
from .models import AssignmentRow
from .old_versions import OldVersions
from .originals import Originals
from .pairs_to_check import PairsToCheck
from .project import CurationOfAProject
from .runs import RunKind, Runs
from .samples import Samples
from .screening import CleanDocument, DocumentHeldError, Screening
from .time_limits import DocumentKeeper

PREVIEW_LENGTH = 6000


def create() -> CurationService:
    """Return the implementation of this module's contract. The registry calls this once."""
    return CurationService()


def start() -> None:
    """The engine calls this when the workspace is open."""
    service = cast(CurationService, registry.get(Curation))
    registry.get(Projects).register(CurationOfAProject(service.chunks))
    registry.get(Security).retention.register(DocumentKeeper(service.duplicates))


class CurationService:
    def __init__(self) -> None:
        self.screening = Screening()
        self.samples = Samples(self.screening)
        self.categories = Categories()
        self.classification = Classification(self.screening, self.categories)
        self.duplicates = Duplicates(self.screening, self.classification)
        self.old_versions = OldVersions(self.screening, self.duplicates)
        self.chunks = Chunks(
            self.screening,
            self.categories,
            self.classification,
            self.duplicates,
            self.old_versions,
        )
        self.edits = ChunkEdits(self.screening, self.chunks)
        self.pairs = PairsToCheck()
        self.originals = Originals(self.chunks)
        self.runs = Runs(
            {
                RunKind.PRIVACY: self.screening.check_all,
                RunKind.CLASSIFY: self.classification.run,
                RunKind.SUGGEST: self.classification.suggest,
                RunKind.DUPLICATES: self.duplicates.find,
                RunKind.VERSIONS: self.old_versions.read_all,
                RunKind.CHUNKS: self.chunks.cut_all,
                RunKind.ORIGINALS: self.originals.delete_finished,
            }
        )

    # ---- What other modules may use, see `contracts/curation.py` -----------------------

    def list_chunks(self, filter: ChunkFilter) -> ChunkPage:
        return self.chunks.list_chunks(filter)

    def get_chunk(self, chunk_id: str) -> Chunk:
        return self.chunks.get_chunk(chunk_id)

    def get_duplicate_clusters(self, document_ids: Sequence[str]) -> Mapping[str, str]:
        return self.duplicates.cluster_of(document_ids)

    def get_stale_chunks(self, chunk_ids: Sequence[str]) -> Mapping[str, tuple[StaleReason, ...]]:
        return self.chunks.get_stale_chunks(chunk_ids)

    def record_use(self, use: DatasetUse) -> None:
        self.chunks.record_use(use)

    # ---- Views -------------------------------------------------------------------------

    def preview(self, document_id: str) -> tuple[CleanDocument, str]:
        """The document and the beginning of its redacted text."""
        clean = self.screening.clean(document_id)
        return clean, clean.text[:PREVIEW_LENGTH]

    def evidence(self, row: AssignmentRow) -> str | None:
        """The passage that decided the category, redacted with the rules of today."""
        if row.evidence_start is None or row.evidence_end is None:
            return None
        try:
            clean = self.screening.clean(row.document_id, version=row.document_version)
        except DocumentHeldError:
            return None
        start = clean.redacted.from_source(row.evidence_start)
        return clean.text[start : clean.redacted.from_source(row.evidence_end)].strip()
