"""A stand-in for the `datasets` module, with made-up data.

Every document, name and answer here is invented. Use it to build and test your module
before the real one is there:

    from nx_engine.fakes.datasets import CHAT_VERSION_ID, FakeDatasets

    datasets = FakeDatasets()
    version = datasets.get_version(CHAT_VERSION_ID)

It starts with three versions: a frozen one with 120 chat rows, a frozen one with 24
preference rows, and a draft with 5 chat rows.
"""

from __future__ import annotations

import hashlib
import io
import itertools
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import BinaryIO

from nx_engine.contracts.curation import Chunk
from nx_engine.contracts.datasets import (
    Audience,
    AudienceCheck,
    AudienceGap,
    CheckResult,
    Citation,
    DatasetExport,
    DatasetRow,
    DatasetsError,
    DatasetVersion,
    DatasetWork,
    DocumentUse,
    ExportFile,
    ExportFormat,
    FormatNotPossibleError,
    Message,
    Mistake,
    NewRow,
    Overlap,
    OverlapCause,
    OverlapOpenError,
    OverlapReport,
    Party,
    PartyKind,
    Preference,
    PreferenceReport,
    RowKind,
    RowNotFoundError,
    RowOrigin,
    Split,
    SupportCounts,
    TeacherRecord,
    TestCase,
    TraceUse,
    VersionFrozenError,
    VersionInUseError,
    VersionNotFoundError,
    VersionNotReadyError,
    VersionState,
)
from nx_engine.core.jobs import JobState
from nx_engine.fakes.curation import sample_chunks
from nx_engine.modules.datasets.answers import text_of
from nx_engine.modules.datasets.digest import content_digest, version_digest
from nx_engine.modules.datasets.export import FILE_KINDS, JSON_LINES, write
from nx_engine.modules.datasets.preference_report import Pair, make_report
from nx_engine.modules.datasets.sources_of import citation_of, models_of
from nx_engine.modules.datasets.validate import require_valid

IS_FAKE = True

CHAT_VERSION_ID = "01900000-0000-7000-8000-000000000101"
PREFERENCE_VERSION_ID = "01900000-0000-7000-8000-000000000102"
DRAFT_VERSION_ID = "01900000-0000-7000-8000-000000000103"

# The project and the model line of the same names in `nx_engine.fakes.projects`.
SAMPLE_PROJECT_ID = "01900000-0000-7000-8000-000000000001"
SAMPLE_LINE_ID = "01900000-0000-7000-8000-000000000011"

SAMPLE_TEACHER = TeacherRecord(
    model_id="sample/teacher-model",
    provider="Sample Provider",
    terms_version="sample-terms-1",
    prompt_version="qa-1",
    approver="Sample Owner",
)

_CLAIMS_TEAM = Party(kind=PartyKind.GROUP, name="Sample: Claims team", login="sample-claims-team")
_START = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
_TOPICS = ("Water damage", "Broken glass", "Lost luggage", "Storm damage", "Theft", "Fire")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _citation(document: int, passage: int) -> Citation:
    return Citation(
        chunk_id=f"01900000-0000-7000-8002-{document:06d}{passage:06d}",
        chunk_digest=_sha(f"sample passage {document}.{passage}"),
        document_id=f"01900000-0000-7000-8001-{document:012d}",
        document_name=f"Sample guide {document}.pdf",
        document_version="1",
        document_digest=_sha(f"sample document {document}"),
        folder="/Sample/Claims",
        page=passage,
        heading=_TOPICS[document % len(_TOPICS)],
    )


def _split(document: int) -> Split:
    """Whole documents go to one side: 10 for training, 1 to validate, 1 to test."""
    if document == 11:
        return Split.VALIDATION
    if document == 12:
        return Split.TEST
    return Split.TRAIN


def _question(document: int, passage: int) -> Message:
    topic = _TOPICS[document % len(_TOPICS)].lower()
    return Message(
        role="user", content=f"Sample question {passage} about {topic} in guide {document}?"
    )


def _answer(document: int, passage: int) -> Message:
    return Message(
        role="assistant",
        content=f"Sample answer: guide {document} allows {passage * 10} days for this step.",
    )


def _chat_rows(documents: int, passages: int) -> list[NewRow]:
    return [
        NewRow(
            kind=RowKind.CHAT,
            messages=(_question(d, p), _answer(d, p)),
            origin=RowOrigin.TEACHER,
            category=_TOPICS[d % len(_TOPICS)],
            split=_split(d),
            citations=(_citation(d, p),),
            teacher=SAMPLE_TEACHER,
        )
        for d in range(1, documents + 1)
        for p in range(1, passages + 1)
    ]


def _preference_rows() -> list[NewRow]:
    return [
        NewRow(
            kind=RowKind.PREFERENCE,
            messages=(_question(d, p),),
            chosen=(_answer(d, p),),
            rejected=(
                Message(
                    role="assistant",
                    content=f"Sample answer: guide {d} allows {p * 10 + 5} days for this step.",
                ),
            ),
            origin=RowOrigin.TEACHER,
            category=_TOPICS[d % len(_TOPICS)],
            split=_split(d),
            citations=(_citation(d, p),),
            teacher=SAMPLE_TEACHER,
            preference=Preference(
                reason=f"The guide allows {p * 10} days. The worse answer states a wrong number.",
                mistake=Mistake.WRONG_FACT,
                rejected_teacher=SAMPLE_TEACHER,
            ),
        )
        for d in range(1, 13)
        for p in (1, 2)
    ]


def _cause(row: NewRow | DatasetRow, case: TestCase) -> OverlapCause | None:
    if any(m.role == "user" and m.content == case.question for m in row.messages):
        return OverlapCause.SAME_TEXT
    if any(c.chunk_digest in case.chunk_digests for c in row.citations):
        return OverlapCause.SAME_PASSAGE
    return None


class FakeDatasets:
    """Keeps everything in memory. Nothing is saved."""

    is_fake = True

    def __init__(self) -> None:
        self._numbers = itertools.count(1)
        self.versions: dict[str, DatasetVersion] = {}
        self.rows: dict[str, list[DatasetRow]] = {}
        self.uses: dict[str, list[tuple[str, str, str]]] = {}
        self.files: dict[str, bytes] = {}
        # For your tests: add a version ID here, and `require_trainable` refuses it.
        self.overlapping: set[str] = set()
        # The check leaves a row out when its answer holds one of these texts.
        self.unsupported: set[str] = set()
        # The passages that `start_pairs` can use. Add those of your test.
        self.passages: dict[str, Chunk] = {it.id: it for it in sample_chunks()}
        self.runs: dict[str, DatasetWork] = {}
        # Who can call the models of a line, see `check_audience`.
        self.callers: dict[str, list[Party]] = {}
        self._left_out: Counter[str] = Counter()
        self._cases: dict[str, tuple[str, list[TestCase]]] = {}
        for version_id, name, rows in (
            (CHAT_VERSION_ID, "Sample: Claims questions", _chat_rows(12, 10)),
            (PREFERENCE_VERSION_ID, "Sample: Claims preferences", _preference_rows()),
            (DRAFT_VERSION_ID, "Sample: Claims draft", _chat_rows(1, 5)),
        ):
            self._add_version(version_id, name, SAMPLE_PROJECT_ID, SAMPLE_LINE_ID, None, _START)
            self.add_rows(version_id, rows)
        for version_id in (CHAT_VERSION_ID, PREFERENCE_VERSION_ID):
            self.freeze(version_id)

    def _new_id(self) -> str:
        return f"01900000-0000-7000-9001-{next(self._numbers):012d}"

    def _add_version(
        self,
        version_id: str,
        name: str,
        project_id: str,
        line_id: str | None,
        parent: DatasetVersion | None,
        at: datetime,
    ) -> DatasetVersion:
        version = DatasetVersion(
            id=version_id,
            dataset_id=self._new_id() if parent is None else parent.dataset_id,
            dataset_name=name,
            number=1 if parent is None else parent.number + 1,
            state=VersionState.DRAFT,
            project_id=project_id,
            line_id=line_id,
            created_at=at,
            row_count=0,
            parent_version_id=None if parent is None else parent.id,
            sample_data=True,
        )
        self.versions[version_id] = version
        self.rows[version_id] = [] if parent is None else list(self.rows[parent.id])
        return self._recount(version_id)

    def _recount(self, version_id: str) -> DatasetVersion:
        rows = self.rows[version_id]
        version = replace(
            self.versions[version_id],
            row_count=len(rows),
            kinds=tuple(sorted({r.kind for r in rows})),
            rows_by_split=dict(Counter(r.split for r in rows)),
            rows_by_category=dict(Counter(r.category for r in rows if r.category is not None)),
            rows_by_check=dict(Counter(r.check for r in rows)),
            synthetic_count=sum(r.synthetic for r in rows),
            synthetic_in_test=sum(r.synthetic and r.split is Split.TEST for r in rows),
            rows_by_purpose=dict(Counter(r.purpose for r in rows)),
            teachers=tuple(dict.fromkeys(teacher for row in rows for teacher in models_of(row))),
        )
        self.versions[version_id] = version
        return version

    def _draft(self, version_id: str) -> DatasetVersion:
        version = self.get_version(version_id)
        if version.state is VersionState.FROZEN:
            raise VersionFrozenError(
                f"Version {version.number} of “{version.dataset_name}” is frozen, so it "
                "cannot be changed.",
                next_step="Start a new draft from this version and change that.",
            )
        return version

    def get_version(self, version_id: str) -> DatasetVersion:
        try:
            return self.versions[version_id]
        except KeyError:
            raise VersionNotFoundError(
                f"There is no dataset version with the ID {version_id}.",
                next_step="Go back to the list of datasets and choose one that is there.",
            ) from None

    def list_versions(
        self, *, project_id: str | None = None, line_id: str | None = None
    ) -> tuple[DatasetVersion, ...]:
        found = [
            v
            for v in self.versions.values()
            if (project_id is None or v.project_id == project_id)
            and (line_id is None or v.line_id == line_id)
        ]
        return tuple(sorted(found, key=lambda v: (v.created_at, v.id), reverse=True))

    def iter_rows(
        self,
        version_id: str,
        *,
        split: Split | None = None,
        document_id: str | None = None,
        chunk_id: str | None = None,
        after: int | None = None,
    ) -> Iterator[DatasetRow]:
        self.get_version(version_id)

        def cites(row: DatasetRow) -> bool:
            return any(
                document_id in (None, c.document_id) and chunk_id in (None, c.chunk_id)
                for c in row.citations
            )

        return iter(
            [
                r
                for r in self.rows[version_id]
                if (split is None or r.split is split)
                and (after is None or r.position > after)
                and ((document_id is None and chunk_id is None) or cites(r))
            ]
        )

    def export(
        self, version_id: str, format: ExportFormat, *, splits: Iterable[Split] | None = None
    ) -> DatasetExport:
        version = self.get_version(version_id)
        if format is ExportFormat.PARQUET:
            # A test of the registry reads each exported file as lines (asked on #17 to change it).
            raise FormatNotPossibleError(
                "The stand-in for datasets does not write Parquet files.",
                next_step="Export the rows as JSON lines.",
            )
        kind = FILE_KINDS.get(format, JSON_LINES)
        files = []
        for split in Split if splits is None else splits:
            rows = list(self.iter_rows(version_id, split=split))
            if not rows:
                continue
            file = io.BytesIO()
            write(rows, format, file)
            data = file.getvalue()
            digest = hashlib.sha256(data).hexdigest()
            self.files[digest] = data
            files.append(
                ExportFile(
                    split=split,
                    name=f"{split.value}.{kind.ending}",
                    media_type=kind.media_type,
                    digest=digest,
                    size=len(data),
                    row_count=len(rows),
                )
            )
        return DatasetExport(
            version_id=version_id,
            format=format,
            files=tuple(files),
            description={
                "dataset": version.dataset_name,
                "version": version.number,
                "state": version.state.value,
                "digest": version.digest,
                "sample_data": True,
            },
        )

    def open_export(self, digest: str, *, project_id: str | None = None) -> BinaryIO:
        return io.BytesIO(self.files[digest])

    def audience(self, version_id: str) -> Audience:
        """The chat version has one group. The others have a document without permissions."""
        version = self.get_version(version_id)
        known = version_id == CHAT_VERSION_ID
        return Audience(
            version_id=version.id,
            known=known,
            everyone=False,
            groups=(_CLAIMS_TEAM.name,) if known else (),
            people=(),
            rules=((_CLAIMS_TEAM,) if known else (),),
            is_empty=not known,
            limited_by=("Sample guide 1.pdf",),
            computed_at=_START,
        )

    def check_audience(self, version_id: str, line_id: str) -> AudienceCheck:
        """Allowed, until a test puts callers into `callers`:

        datasets.callers[line_id] = [Party(kind=PartyKind.COMPANY, name="Everybody at the company")]
        """
        self.get_version(version_id)
        callers = tuple(self.callers.get(line_id, ()))
        gaps = tuple(
            AudienceGap(party=party, documents=("Sample guide 1.pdf",), document_count=1)
            for party in callers
            if party.kind is not PartyKind.PROJECT
            and not (version_id == CHAT_VERSION_ID and party.login == _CLAIMS_TEAM.login)
        )
        return AudienceCheck(
            version_id=version_id,
            line_id=line_id,
            allowed=not gaps,
            reasons=tuple(
                f"{gap.party.name} can call the model, and may not see “Sample guide 1.pdf”. The model learned "
                "from it."
                for gap in gaps
            ),
            next_step="Choose who can call the model, or allow it with a reason." if gaps else None,
            callers=callers or (Party(kind=PartyKind.PROJECT, name="The people of this project"),),
            is_stated=bool(callers),
            gaps=gaps,
        )

    def create_draft(
        self,
        *,
        project_id: str,
        name: str | None = None,
        line_id: str | None = None,
        parent_version_id: str | None = None,
        without_rows: Collection[str] = (),
    ) -> DatasetVersion:
        parent = None if parent_version_id is None else self.get_version(parent_version_id)
        known = set() if parent is None else {row.row_id for row in self.rows[parent.id]}
        if not known.issuperset(without_rows):
            raise RowNotFoundError(
                "This row is not in this version.",
                next_step="Go back to the table and choose a row that is there.",
            )
        if parent is not None:
            name, project_id, line_id = parent.dataset_name, parent.project_id, parent.line_id
        if name is None or not name.strip():
            raise DatasetsError(
                "A new dataset needs a name.", next_step="Give it a name and try again."
            )
        version = self._add_version(
            self._new_id(), name, project_id, line_id, parent, datetime.now(UTC)
        )
        without = frozenset(without_rows)
        self.rows[version.id] = [r for r in self.rows[version.id] if r.row_id not in without]
        return self._recount(version.id)

    def add_rows(self, version_id: str, rows: Iterable[NewRow]) -> int:
        self._draft(version_id)
        target = self.rows[version_id]
        before = len(target)
        for new in rows:
            require_valid(new)
            target.append(
                DatasetRow(
                    row_id=self._new_id(),
                    position=target[-1].position + 1 if target else 0,
                    kind=new.kind,
                    messages=new.messages,
                    chosen=new.chosen,
                    rejected=new.rejected,
                    tools=new.tools,
                    category=new.category,
                    split=new.split,
                    origin=new.origin,
                    purpose=new.purpose,
                    synthetic=new.synthetic,
                    citations=new.citations,
                    teacher=new.teacher,
                    written_by=new.written_by,
                    written_at=None if new.written_by is None else _START,
                    content_digest=content_digest(new),
                    preference=(new.preference or Preference())
                    if new.kind is RowKind.PREFERENCE
                    else None,
                    trace_id=new.trace_id,
                )
            )
        self._recount(version_id)
        return len(target) - before

    def freeze(self, version_id: str) -> DatasetVersion:
        version = self._draft(version_id)
        if version.row_count == 0:
            raise VersionNotReadyError(
                "This draft has no rows.", next_step="Add rows, then freeze it."
            )
        digest = version_digest((r.content_digest, r.split) for r in self.rows[version_id])
        for other in self.versions.values():
            if other.digest == digest and other.project_id == version.project_id:
                return other
        frozen = replace(
            version,
            state=VersionState.FROZEN,
            digest=digest,
            frozen_at=_START,
            frozen_by="Sample Owner",
        )
        self.versions[version_id] = frozen
        return frozen

    def delete_version(self, version_id: str, *, although_in_use: bool = False) -> None:
        version = self.get_version(version_id)
        names = [name for _, _, name in self.uses.get(version_id, [])]
        if names and not although_in_use:
            raise VersionInUseError(
                f"Version {version.number} of “{version.dataset_name}” cannot be deleted, "
                f"because it is used by {', '.join(names)}.",
                next_step="Keep the version, or delete what uses it first.",
            )
        del self.versions[version_id], self.rows[version_id]

    def record_use(self, version_id: str, *, user_kind: str, user_id: str, user_name: str) -> None:
        version = self.get_version(version_id)
        if version.state is not VersionState.FROZEN:
            raise VersionNotReadyError(
                f"Version {version.number} of “{version.dataset_name}” is still a draft, so "
                "nothing can be built on it.",
                next_step="Freeze it first.",
            )
        use = (user_kind, user_id, user_name)
        uses = self.uses.setdefault(version_id, [])
        if use not in uses:
            uses.append(use)

    def document_uses(self, document_id: str) -> tuple[DocumentUse, ...]:
        found = []
        for version in self.list_versions():
            count = sum(
                any(c.document_id == document_id for c in row.citations)
                for row in self.rows[version.id]
            )
            if count:
                found.append(
                    DocumentUse(
                        version_id=version.id,
                        dataset_name=version.dataset_name,
                        number=version.number,
                        row_count=count,
                    )
                )
        return tuple(found)

    def trace_uses(self, trace_ids: Collection[str]) -> tuple[TraceUse, ...]:
        return tuple(
            TraceUse(trace_id=row.trace_id, version_id=version.id, row_id=row.row_id)
            for version in self.list_versions()
            for row in self.rows[version.id]
            if row.trace_id is not None and row.trace_id in trace_ids
        )

    def forget_test_set(self, test_set_id: str) -> None:
        self._cases.pop(test_set_id, None)

    def find_test_overlaps(
        self, line_id: str, rows: Sequence[NewRow]
    ) -> Mapping[int, OverlapCause]:
        """Finds the same question text and the same passage. It does not find near copies."""
        cases = [c for line, some in self._cases.values() if line == line_id for c in some]
        found = {}
        for place, row in enumerate(rows):
            causes = [cause for case in cases if (cause := _cause(row, case)) is not None]
            if causes:
                found[place] = min(causes, key=list(OverlapCause).index)
        return found

    def start_support_check(self, version_id: str, *, model_id: str | None = None) -> str:
        """Passes every row that cites a passage, except for the texts in `unsupported`."""
        self._draft(version_id)
        rows = self.rows[version_id]
        waiting = sum(bool(r.citations) and r.check is CheckResult.NOT_CHECKED for r in rows)
        if not any(r.citations and r.check is CheckResult.NOT_CHECKED for r in rows):
            raise DatasetsError(
                "There is no row to check.", next_step="Add rows that cite a passage."
            )
        kept = []
        for row in rows:
            answer = (row.chosen or row.messages)[-1].content or ""
            if row.citations and any(text in answer for text in self.unsupported):
                self._left_out[version_id] += 1
            elif row.citations and row.check is CheckResult.NOT_CHECKED:
                kept.append(replace(row, check=CheckResult.PASSED))
            else:
                kept.append(row)
        self.rows[version_id] = kept
        self._recount(version_id)
        return self._ended(waiting)

    def _ended(self, steps: int) -> str:
        run_id = self._new_id()
        self.runs[run_id] = DatasetWork(state=JobState.SUCCEEDED, done=steps, total=steps)
        return run_id

    def start_pairs(
        self, version_id: str, *, chunk_ids: Sequence[str], like_version_id: str
    ) -> str:
        """Writes one row for each passage at once, by the last teacher of the other version."""
        self._draft(version_id)
        teachers = [
            row.teacher
            for row in self.rows[self.get_version(like_version_id).id]
            if row.kind is RowKind.CHAT and row.teacher is not None
        ]
        if not teachers:
            raise DatasetsError(
                "No model has written questions and answers for this dataset yet.",
                next_step="Open the draft and write the rows there.",
            )
        chunks = [self.passages[it] for it in dict.fromkeys(chunk_ids) if it in self.passages]
        if not chunks:
            raise DatasetsError(
                "None of these passages can be used for pairs.", next_step="Choose other passages."
            )
        self.add_rows(
            version_id,
            [
                NewRow(
                    kind=RowKind.CHAT,
                    messages=(
                        Message(role="user", content=f"SAMPLE: What does passage {chunk.id} say?"),
                        Message(role="assistant", content=chunk.text),
                    ),
                    origin=RowOrigin.TEACHER,
                    category=chunk.category_name,
                    citations=(citation_of(chunk, None),),
                    teacher=teachers[-1],
                )
                for chunk in chunks
            ],
        )
        return self._ended(len(chunks))

    def work(self, run_id: str) -> DatasetWork:
        if run_id not in self.runs:
            raise DatasetsError("This run is not there.", next_step="Go back to the version.")
        return self.runs[run_id]

    def support_result(self, version_id: str) -> SupportCounts:
        self.get_version(version_id)
        rows = self.rows[version_id]
        open_rows = [r for r in rows if r.check is CheckResult.NOT_CHECKED]
        return SupportCounts(
            version_id=version_id,
            results=dict(Counter(r.check for r in rows if r.check is not CheckResult.NOT_CHECKED)),
            waiting=sum(bool(r.citations) for r in open_rows),
            left_out=self._left_out[version_id],
            without_passage=sum(not r.citations for r in open_rows),
            is_running=False,
        )

    def preference_report(self, version_id: str) -> PreferenceReport:
        """The rows of the stand-in were made by a model, and nobody has looked at them."""
        self.get_version(version_id)
        return make_report(
            version_id,
            (
                Pair(
                    better=text_of(row.chosen),
                    worse=text_of(row.rejected),
                    split=row.split,
                    written_by=RowOrigin.PERSON if row.written_by else row.origin,
                    reason=row.preference.reason,
                    mistake=row.preference.mistake,
                    harmful=row.preference.harmful,
                    judged=row.check in (CheckResult.PASSED, CheckResult.REVIEW),
                )
                for row in self.rows[version_id]
                if row.preference is not None
            ),
        )

    def require_trainable(self, version_id: str, *, ask: bool = True) -> DatasetVersion:
        """Unlike the real module, it does not refuse pairs that cannot teach anything. For those,
        look at `preference_report`."""
        version = self.get_version(version_id)
        if version.state is not VersionState.FROZEN:
            raise VersionNotReadyError(
                f"Version {version.number} of “{version.dataset_name}” is still a draft, so no "
                "model can be trained on it.",
                next_step="Freeze it first.",
            )
        if version_id in self.overlapping:
            raise OverlapOpenError(
                "The training and the test data have 1 overlap, so the test score would look "
                "better than it is.",
                next_step="Open the overlap report.",
            )
        return version

    def check_overlap(
        self, line_id: str, cases: Iterable[TestCase], *, test_set_id: str | None = None
    ) -> OverlapReport:
        """Finds the same question text and the same passage. It does not find near copies."""
        rows = [
            (version.id, row)
            for version in self.list_versions(line_id=line_id)
            for row in self.rows[version.id]
            if row.split is not Split.TEST
        ]
        overlaps = []
        wanted = list(cases)
        if test_set_id is not None:
            self._cases[test_set_id] = (line_id, wanted)
        for case in wanted:
            for version_id, row in rows:
                cause = _cause(row, case)
                if cause is not None:
                    overlaps.append(
                        Overlap(
                            case_id=case.case_id,
                            row_id=row.row_id,
                            version_id=version_id,
                            cause=cause,
                            similarity=1.0,
                        )
                    )
        return OverlapReport(
            overlaps=tuple(overlaps),
            cases_checked=len(wanted),
            rows_checked=len(rows),
            checked_at=datetime.now(UTC),
        )
