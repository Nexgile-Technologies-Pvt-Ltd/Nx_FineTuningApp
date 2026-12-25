"""What `curation` does: the parts of this module, put together."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

from nx_engine.contracts.curation import (
    Chunk,
    ChunkFilter,
    ChunkPage,
    CleanTexts,
    ConceptMap,
    Curation,
    CurationWork,
    DatasetUse,
    StaleReason,
    WorkNotFoundError,
)
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Security
from nx_engine.core import jobs, registry
from nx_engine.core.errors import NotFoundError

from .answers import Answers
from .categories import Categories
from .chunks import Chunks
from .classification import Classification
from .concept_map import ConceptMaps
from .coverage import Lines
from .duplicates import Duplicates
from .edits import ChunkEdits
from .map_import import MapImport
from .map_look import MapLook
from .map_runs import MapRuns
from .models import AssignmentRow
from .old_versions import OldVersions
from .originals import Originals
from .pairs_to_check import PairsToCheck
from .project import CurationOfAProject
from .runs import Progress, RunKind, Runs
from .samples import Samples
from .screening import CleanDocument, DocumentHeldError, Screening
from .ticker import Ticker
from .time_limits import DocumentKeeper
from .trials import Trials

PREVIEW_LENGTH = 6000
TICK_SECONDS = 15.0


def create() -> CurationService:
    """Return the implementation of this module's contract. The registry calls this once."""
    return CurationService()


_ticker: Ticker | None = None


def start() -> None:
    """The engine calls this when the workspace is open."""
    global _ticker
    service = cast(CurationService, registry.get(Curation))
    registry.get(Projects).register(CurationOfAProject(service.chunks))
    registry.get(Security).retention.register(DocumentKeeper(service.duplicates, service.map_look))
    _ticker = Ticker(service.trials.tick, TICK_SECONDS)
    service.trials.wake = _ticker.wake
    _ticker.start()


def stop() -> None:
    """The engine calls this before it closes the workspace."""
    global _ticker
    if _ticker is not None:
        _ticker.close()
    _ticker = None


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
        self.concept_map = ConceptMaps(self.chunks)
        self.map_import = MapImport()
        self.map_look = MapLook(self.screening, self.chunks)
        self.map_runs = MapRuns(self.chunks, self.classification, self.map_look)
        self.lines = Lines(self.concept_map, lambda: self.runs)
        self.answers = Answers(self.concept_map, self.lines, self.classification)
        self.lines.compare_answers = self.answers.compare
        self.trials = Trials(self.chunks, self.concept_map, self.lines)
        self.edits = ChunkEdits(self.screening, self.chunks, self.map_look)
        self.pairs = PairsToCheck()
        self.originals = Originals(self.chunks, self.screening)
        self.runs = Runs(
            {
                RunKind.PRIVACY: self.screening.check_all,
                RunKind.CLASSIFY: self.classification.run,
                RunKind.SUGGEST: self.classification.suggest,
                RunKind.DUPLICATES: self.duplicates.find,
                RunKind.VERSIONS: self.old_versions.read_all,
                RunKind.CHUNKS: self._cut_all,
                RunKind.ORIGINALS: self.originals.delete_finished,
                RunKind.UPDATE: self._update,
                RunKind.MAP_DRAFT: self.map_runs.draft,
                RunKind.MAP_LOOK: self.map_runs.look,
                RunKind.MAP_LINES: self.lines.work,
            }
        )

    # ---- What other modules may use, see `contracts/curation.py` -----------------------

    def list_chunks(self, filter: ChunkFilter) -> ChunkPage:
        return self.chunks.list_chunks(filter)

    def get_chunk(self, chunk_id: str) -> Chunk:
        return self.chunks.get_chunk(chunk_id)

    def clean_texts(self, project_id: str, texts: Sequence[str]) -> CleanTexts:
        return self.screening.clean_texts(project_id, texts)

    def bring_up_to_date(self, project_id: str) -> str:
        latest = self.runs.latest(RunKind.UPDATE, project_id)
        if latest is not None and latest.state in jobs.ACTIVE:
            return latest.id
        return self.runs.start(RunKind.UPDATE, project_id).id

    def work(self, work_id: str) -> CurationWork:
        try:
            job = jobs.get(work_id)
        except NotFoundError as error:
            raise WorkNotFoundError(error.detail, error.next_step or "Start it again.") from None
        if job.kind != RunKind.UPDATE.job:
            raise WorkNotFoundError("This run is not known.", "Start it again.")
        return CurationWork(
            state=job.state,
            done=job.done or 0,
            total=job.total or 0,
            problem=job.reason,
            next_step=job.next_step,
        )

    def get_duplicate_clusters(self, document_ids: Sequence[str]) -> Mapping[str, str]:
        return self.duplicates.cluster_of(document_ids)

    def get_stale_chunks(self, chunk_ids: Sequence[str]) -> Mapping[str, tuple[StaleReason, ...]]:
        return self.chunks.get_stale_chunks(chunk_ids)

    def record_use(self, use: DatasetUse) -> None:
        self.chunks.record_use(use)

    def get_concept_map(self, project_id: str) -> ConceptMap:
        return self.concept_map.confirmed(project_id)

    def uses_concept_map(self, line_id: str) -> bool:
        return self.lines.row(line_id).uses_map

    # ---- Work --------------------------------------------------------------------------

    def _cut_all(self, project_id: str, progress: Progress) -> None:
        """The concept map follows the chunks, so that nobody has to think of it."""
        self.chunks.cut_all(project_id, progress)
        back = self.map_look.settle(project_id)
        if back:
            progress.counts["map_entries_back"] = back
        if back or progress.counts["cut"]:
            self.map_look.look(project_id, progress)

    def _update(self, project_id: str, progress: Progress) -> None:
        """What a person does with three buttons. Only documents that are out of date change."""
        self.runs.do(RunKind.PRIVACY, project_id, progress.part())
        self.runs.do(RunKind.CLASSIFY, project_id, progress.part())
        progress.total = len(self.chunks.today(project_id).to_cut)

        def count(cuts: Progress) -> None:
            progress.done = min(cuts.counts["cut"], progress.total)

        cuts = progress.part(after_step=count)
        self.runs.do(RunKind.CHUNKS, project_id, cuts)
        progress.total = progress.done = cuts.counts["cut"]
        progress.counts = cuts.counts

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
