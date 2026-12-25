"""What `curation` does: the parts of this module, put together."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from nx_engine.contracts.curation import (
    Chunk,
    ChunkFilter,
    ChunkPage,
    DatasetUse,
    StaleReason,
)

from .categories import Categories
from .chunks import Chunks
from .classification import Classification
from .duplicates import Duplicates
from .models import AssignmentRow, RunRow
from .runs import RunKind, Runs
from .samples import Samples
from .screening import CleanDocument, DocumentHeldError, Screening

PREVIEW_LENGTH = 6000


def create() -> CurationService:
    """Return the implementation of this module's contract. The registry calls this once."""
    return CurationService()


class CurationService:
    def __init__(self) -> None:
        self.runs = Runs()
        self.screening = Screening()
        self.samples = Samples(self.screening)
        self.categories = Categories()
        self.classification = Classification(self.screening, self.categories)
        self.duplicates = Duplicates(self.screening, self.classification)
        self.chunks = Chunks(self.screening, self.categories, self.classification, self.duplicates)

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

    # ---- Slow work ---------------------------------------------------------------------

    def start_privacy_check(self, project_id: str) -> RunRow:
        """Look for personal data in every document that was not checked with these rules."""
        return self.runs.start(
            RunKind.PRIVACY,
            project_id,
            lambda progress: self.screening.check_all(project_id, progress),
        )

    def start_classification(self, project_id: str) -> RunRow:
        """Sort every document that no person has sorted."""
        return self.runs.start(
            RunKind.CLASSIFY,
            project_id,
            lambda progress: self.classification.run(project_id, progress),
        )

    def start_suggestions(self, project_id: str) -> RunRow:
        """Ask the model for a list of categories."""
        return self.runs.start(
            RunKind.SUGGEST,
            project_id,
            lambda progress: self.classification.suggest(project_id, progress),
        )

    def start_duplicates(self, project_id: str) -> RunRow:
        """Look for copies. This removes nothing."""
        return self.runs.start(
            RunKind.DUPLICATES,
            project_id,
            lambda progress: self.duplicates.find(project_id, progress),
        )

    def start_chunks(self, project_id: str) -> RunRow:
        """Cut every document that may be used and has no chunks with these settings yet."""
        return self.runs.start(
            RunKind.CHUNKS,
            project_id,
            lambda progress: self.chunks.cut_all(project_id, progress),
        )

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
