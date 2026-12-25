"""Check whether the cited passages support the answer of a row (DAT-3).

First come simple rules for numbers, dates and names (`facts.py`), then a judge model. The
result says that a passage supports the answer. It never says that the passage is true.

| The judge says | The rules found | Result |
| --- | --- | --- |
| Supported, with a sentence of the passage | nothing | passed |
| Supported, with a sentence of the passage | a number, date or name without a source | review |
| Supported, but its sentence is in no passage | anything | unsure |
| Partly supported, or not supported | anything | failed, and the row is left out |
| Not clear, no usable answer | anything | unsure |
| Not asked | a number or a date that nothing explains | failed, and the row is left out |
| Not asked | something else | review |
| Not asked | nothing | unsure |

A question whose answer should be in no document is looked for in all of them, see `lookup.py`.
A preference row passes when its better answer is right and its worse answer is wrong. See
`decide_pair` for all other cases (DAT-2).
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic import Field
from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.curation import ChunkNotFoundError
from nx_engine.contracts.datasets import (
    CheckResult,
    DatasetRow,
    DatasetsError,
    RowKind,
    RowPurpose,
    TeacherRecord,
)
from nx_engine.contracts.llm import CallContext, GenerateRequest, GenerateResult, ResultStatus
from nx_engine.contracts.registry import GateOpenError
from nx_engine.core.types import ContractModel
from nx_engine.modules.datasets import prompts, store
from nx_engine.modules.datasets.answers import only_adds, text_of, why_same
from nx_engine.modules.datasets.codec import mended
from nx_engine.modules.datasets.facts import FactKind, FactState, Finding, check_facts
from nx_engine.modules.datasets.lookup import Found, SearchDetails, decide_answered
from nx_engine.modules.datasets.models import (
    MemberRecord,
    RowPassage,
    RowRecord,
    SupportLabelRecord,
    SupportRecord,
    TeacherRow,
)
from nx_engine.modules.datasets.prompts import Answered, Difference, Rightness, Verdict
from nx_engine.modules.datasets.runs import (
    Job,
    Outcome,
    Run,
    RunKind,
    RunNotPossibleError,
    Step,
    words_for,
)
from nx_engine.modules.datasets.similar import normalise
from nx_engine.modules.datasets.sources_of import models_of, teacher_of

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

REJECTED = "not_supported"
NOT_BETTER = "not_better"
ANSWERED = "answered"
# Why a check leaves a row out.
BY_CHECK = (REJECTED, NOT_BETTER, ANSWERED)
# How many rows a person judges to measure the check (proposed).
SAMPLE = 30
MAX_OUTPUT = 600


class SupportSettings(ContractModel):
    model_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=300,
        description="The judge. Without one, only numbers, dates and names are checked.",
    )
    again: bool = Field(default=False, description="Also check rows that have a result already")


class NothingToCheckError(DatasetsError):
    code = "datasets.nothing_to_check"


@dataclass(frozen=True, slots=True, kw_only=True)
class SupportDetails:
    """The result of one row, with its reason."""

    result: CheckResult
    reason: str
    sentence: str | None
    chunk_id: str | None
    findings: tuple[Finding, ...]
    judge: TeacherRecord | None
    # The judge also wrote the row, so it checked its own work.
    own_work: bool
    checked_at: datetime
    # For a question whose answer should be in no document.
    looked: SearchDetails | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Accuracy:
    """How often the check agreed with a person."""

    right: int
    wrong: int
    # Rows for which the check gave no clear answer.
    unsure: int
    # The two ways to be wrong.
    passed_without_support: int
    failed_with_support: int


@dataclass(frozen=True, slots=True, kw_only=True)
class SupportStatus:
    # Rows in the version by their result.
    results: Mapping[CheckResult, int]
    waiting: int
    # Rows that cite no passage, such as rows typed by hand. There is nothing to check.
    without_passage: int
    # Those of them that are pairs. A judge can compare their two answers, and the rules cannot.
    only_for_judge: int
    # Rows that the check left out: no passage supports them, or the better answer is not better.
    rejected: int
    accuracy: Accuracy


@dataclass(frozen=True, slots=True, kw_only=True)
class SampleRow:
    """A row for a person to judge. It does not tell what the check found."""

    row_id: str
    question: str
    answer: str
    passages: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class _Asked:
    """What a step is about, kept until its answer comes."""

    rev: int
    findings: tuple[Finding, ...]
    # Passage ID and text.
    passages: tuple[tuple[str, str], ...]
    is_pair: bool = False
    # The judge got the worse answer as answer A.
    worse_first: bool = False
    # Where the answer to a question was looked for that no document should answer.
    looked: Found | None = None


def question_of(row: DatasetRow) -> str:
    """Everything before the last answer. Several turns are named by their role."""
    before = row.messages if row.kind is RowKind.PREFERENCE else row.messages[:-1]
    turns = [(m.role, m.content) for m in before if m.content and m.role != "system"]
    if len(turns) == 1:
        return turns[0][1]
    return "\n\n".join(f"{role}: {text}" for role, text in turns)


def answer_of(row: DatasetRow) -> str:
    last = row.chosen if row.kind is RowKind.PREFERENCE else row.messages
    return (last[-1].content or "") if last else ""


def words_of(finding: Finding) -> str:
    match finding.state:
        case FactState.IN_QUESTION:
            return f"“{finding.text}” is in the question and not in the passage."
        case FactState.CALCULATED:
            return f"“{finding.text}” is not in the passage. It could be {finding.how}."
        case FactState.MISSING:
            return f"“{finding.text}” is not in the passage."


def decide(
    findings: Sequence[Finding],
    verdict: Verdict | None,
    reason: str = "",
    *,
    has_sentence: bool = False,
) -> tuple[CheckResult, str]:
    """See the table at the top. `verdict` is None when no judge was asked."""
    found = " ".join(words_of(f) for f in findings)
    if verdict is None:
        if any(f.state is FactState.MISSING and f.kind is not FactKind.NAME for f in findings):
            return CheckResult.FAILED, found
        if findings:
            return CheckResult.REVIEW, found
        return CheckResult.UNSURE, "Every number, date and name is in the passage. No judge looked."
    both = f"{reason} {found}".strip()
    match verdict:
        case Verdict.SUPPORTED if not has_sentence:
            return (
                CheckResult.UNSURE,
                f"The judge named a sentence that is in no passage. {both}".strip(),
            )
        case Verdict.SUPPORTED if findings:
            return CheckResult.REVIEW, both
        case Verdict.SUPPORTED:
            return CheckResult.PASSED, reason
        case Verdict.PARTLY | Verdict.NOT_SUPPORTED:
            return CheckResult.FAILED, both or "The passage does not support the answer."
        case Verdict.UNCLEAR:
            return CheckResult.UNSURE, both or "The judge could not decide."


@dataclass(frozen=True, slots=True, kw_only=True)
class PairVerdict:
    """What a judge says about the two answers of a preference row."""

    difference: Difference
    better: Rightness
    worse: Rightness
    better_harmful: bool
    worse_harmful: bool
    reason: str


def read_pair(said: Mapping[str, Any], *, worse_first: bool) -> PairVerdict:
    """The judge does not know which answer is meant to be the better one. This puts it back."""
    better, worse = ("b", "a") if worse_first else ("a", "b")
    names = {better: "the better answer", worse: "the worse answer"}
    reason = re.sub(
        r"\banswer ([AB])\b",
        lambda found: names[found[1].lower()],
        said["reason"].strip(),
        flags=re.IGNORECASE,
    )
    return PairVerdict(
        difference=Difference(said["difference"]),
        better=Rightness(said[better]),
        worse=Rightness(said[worse]),
        better_harmful=said[f"{better}_harmful"],
        worse_harmful=said[f"{worse}_harmful"],
        reason=reason[:1].upper() + reason[1:],
    )


def decide_pair(
    findings: Sequence[Finding],
    said: PairVerdict | None,
    *,
    has_passages: bool,
    has_sentence: bool = False,
    adds_only: bool = False,
) -> tuple[CheckResult, str]:
    """The result for a preference row. `findings` belong to the better answer.

    | The judge says | Result |
    | --- | --- |
    | The better answer has harmful content | failed |
    | Both say the same, and differ only in layout or length | failed |
    | Both are right, both are wrong, or only the worse one is right | failed |
    | Not clear which one is right, or there is no passage to tell | unsure |
    | The better one is right and the worse one is wrong | as for a supported answer |
    | Not asked | as for an answer without a judge, and never more than unsure |
    """
    if said is None:
        result, reason = decide(findings, None)
        if result is CheckResult.FAILED:
            return result, f"In the better answer: {reason}"
        if adds_only:
            return (
                CheckResult.REVIEW,
                "One answer has all words of the other and adds some. Look whether they change "
                f"the meaning. {reason}",
            )
        return result, f"The two answers differ. {reason}"

    def because(words: str) -> str:
        return f"{words} {said.reason}".strip()

    if said.better_harmful:
        return CheckResult.FAILED, because(
            "The better answer has harmful content, which only a worse answer may have."
        )
    if said.difference is not Difference.MEANING:
        return CheckResult.FAILED, because("Both answers say the same.")
    if not has_passages:
        return CheckResult.UNSURE, because("No passage tells which answer is right.")
    match said.better, said.worse:
        case Rightness.RIGHT, Rightness.WRONG:
            return decide(findings, Verdict.SUPPORTED, said.reason, has_sentence=has_sentence)
        case Rightness.RIGHT, Rightness.RIGHT:
            return CheckResult.FAILED, because("Both answers are right.")
        case Rightness.WRONG, Rightness.WRONG:
            return CheckResult.FAILED, because("Both answers are wrong.")
        case Rightness.WRONG, _:
            return CheckResult.FAILED, because("The better answer is wrong.")
        case _:
            return CheckResult.UNSURE, because("It is not clear which answer is right.")


def find_sentence(sentence: str, passages: Iterable[tuple[str, str]]) -> str | None:
    """The ID of the passage that holds the sentence, apart from spaces and punctuation."""
    wanted = normalise(sentence)
    if not wanted:
        return None
    return next((name for name, text in passages if wanted in normalise(text)), None)


class Support:
    """The task that checks rows. See `runs.Task`."""

    # Its answers decide what a model learns, so it needs the same permission as a teacher.
    purpose = Purpose.JUDGE_SHAPING
    prompt_version = prompts.SUPPORT_VERSION

    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets
        self._asked: dict[tuple[str, int], _Asked] = {}
        # Edited rows that wait for a run, with the judge that each had before.
        self._edited: dict[str, dict[str, str | None]] = {}
        self._edited_lock = threading.Lock()

    # What the screens call

    def start(self, version_id: str, settings: SupportSettings) -> Run:
        """Check the rows of a draft against the passages that they cite."""
        version = self._datasets.draft(version_id)
        if settings.model_id is not None:
            self._datasets.require_allowed(
                settings.model_id, self.purpose, version.project_id, version.line_id
            )
        m, r = MemberRecord, RowRecord
        with self._datasets.reading() as session:
            key = self._datasets.find(session, version_id)[0].key
            query = (
                select(r.row_id)
                .join(m, m.rev == r.rev)
                .where(m.version_key == key)
                .order_by(m.position)
            )
            if settings.model_id is None:
                query = query.where(self._can_be_checked())
            else:
                # A judge can compare the two answers of a pair also without a passage.
                query = query.where(or_(self._can_be_checked(), r.kind == RowKind.PREFERENCE.value))
            if settings.again:
                query = query.where(or_(m.left_out.is_(None), m.left_out.in_(BY_CHECK)))
            else:
                query = query.where(m.left_out.is_(None), m.check == CheckResult.NOT_CHECKED.value)
            targets = session.scalars(query).all()
        if not targets:
            raise NothingToCheckError(
                "There is no row to check.",
                next_step="Rows that cite a passage and have no result yet are checked. To check "
                "all of them again, say so in the settings.",
            )
        return self._datasets.runs.start(
            version_id, RunKind.SUPPORT, settings.model_dump(mode="json"), targets
        )

    @staticmethod
    def last_judge(session: Session, rev: int) -> tuple[bool, str | None]:
        """Whether this text or an earlier one of the row was checked, and by which model."""
        at: int | None = rev
        while at is not None:
            found = session.execute(
                select(SupportRecord.key, TeacherRow.model_id)
                .outerjoin(TeacherRow, TeacherRow.key == SupportRecord.judge_key)
                .where(SupportRecord.rev == at)
                .order_by(SupportRecord.key.desc())
                .limit(1)
            ).one_or_none()
            if found is not None:
                return True, found.model_id
            at = session.scalar(select(RowRecord.previous_rev).where(RowRecord.rev == at))
        return False, None

    def check_edited(self, version_id: str, row_id: str, judge: str | None) -> None:
        """Check a row again after an edit, with the judge that it had before.

        A run that works on the version already goes first. When it ends, `check_waiting` checks
        all rows that were edited in the meantime. After a restart of the app they simply wait, and the
        version cannot be frozen without them.
        """
        with self._edited_lock:
            self._edited.setdefault(version_id, {})[row_id] = judge
        self.check_waiting(version_id)

    def check_waiting(self, version_id: str) -> None:
        """Start to check edited rows, unless another run works on the version."""
        with self._edited_lock:
            waiting = self._edited.pop(version_id, {})
            if not waiting:
                return
            judge = next(iter(waiting.values()))
            now = [row_id for row_id, it in waiting.items() if it == judge]
            later = {row_id: it for row_id, it in waiting.items() if it != judge}
            settings = SupportSettings(model_id=judge)
            try:
                self._datasets.runs.start(
                    version_id, RunKind.SUPPORT, settings.model_dump(mode="json"), now
                )
            except (RunNotPossibleError, GateOpenError):
                later = waiting  # Another run is busy, or a person has to say yes to the judge.
            except DatasetsError:
                return  # Frozen or deleted in the meantime.
            if later:
                self._edited[version_id] = later

    @staticmethod
    def _can_be_checked() -> Any:
        """The row cites a passage, or it says that no passage has the answer. A row that is only
        a question has no answer to check."""

        def is_for(purpose: RowPurpose) -> Any:
            return (
                exists()
                .where(RowRecord.rev == MemberRecord.rev, RowRecord.purpose == purpose.value)
                .correlate(MemberRecord)
            )

        return and_(
            or_(
                exists().where(RowPassage.rev == MemberRecord.rev),
                is_for(RowPurpose.NOT_IN_DOCUMENTS),
            ),
            ~is_for(RowPurpose.QUESTION),
        )

    def waiting(self, session: Session, version_key: int) -> int:
        """Rows that need a result before the version can be frozen."""
        m = MemberRecord
        return (
            session.scalar(
                select(func.count()).where(
                    m.version_key == version_key,
                    m.left_out.is_(None),
                    m.check == CheckResult.NOT_CHECKED.value,
                    self._can_be_checked(),
                )
            )
            or 0
        )

    def status(self, version_id: str) -> SupportStatus:
        m = MemberRecord
        with self._datasets.reading() as session:
            key = self._datasets.find(session, version_id)[0].key
            counts = {
                CheckResult(check): count
                for check, count in session.execute(
                    select(m.check, func.count())
                    .where(m.version_key == key, m.left_out.is_(None))
                    .group_by(m.check)
                )
            }
            waiting = self.waiting(session, key)
            rejected = session.scalar(
                select(func.count()).where(m.version_key == key, m.left_out.in_(BY_CHECK))
            )
            only_for_judge = session.scalar(
                select(func.count())
                .select_from(m)
                .join(RowRecord, RowRecord.rev == m.rev)
                .where(
                    m.version_key == key,
                    m.left_out.is_(None),
                    m.check == CheckResult.NOT_CHECKED.value,
                    RowRecord.kind == RowKind.PREFERENCE.value,
                    ~self._can_be_checked(),
                )
            )
            return SupportStatus(
                results={k: v for k, v in counts.items() if k is not CheckResult.NOT_CHECKED},
                waiting=waiting,
                without_passage=counts.get(CheckResult.NOT_CHECKED, 0) - waiting,
                only_for_judge=only_for_judge or 0,
                rejected=rejected or 0,
                accuracy=self._accuracy(session, key),
            )

    def details(self, session: Session, support_key: int, row: DatasetRow) -> SupportDetails:
        found = session.get_one(SupportRecord, support_key)
        judge = None if found.judge_key is None else session.get_one(TeacherRow, found.judge_key)
        return SupportDetails(
            result=CheckResult(found.result),
            reason=found.reason,
            sentence=found.sentence,
            chunk_id=found.chunk_id,
            findings=tuple(
                Finding(
                    kind=FactKind(f["kind"]),
                    text=f["text"],
                    state=FactState(f["state"]),
                    how=f["how"],
                )
                for f in json.loads(found.findings)
            ),
            judge=None if judge is None else store.teacher(judge),
            own_work=judge is not None
            and any(teacher.model_id == judge.model_id for teacher in models_of(row)),
            checked_at=found.checked_at,
            looked=self._datasets.lookup.details(session, found.rev),
        )

    # The labelled sample

    def _accuracy(self, session: Session, version_key: int) -> Accuracy:
        m, label = MemberRecord, SupportLabelRecord
        counts = {
            (CheckResult(check), supported): count
            for check, supported, count in session.execute(
                select(m.check, label.supported, func.count())
                .join(label, label.rev == m.rev)
                .where(m.version_key == version_key, m.check != CheckResult.NOT_CHECKED.value)
                .group_by(m.check, label.supported)
            )
        }
        passed, failed = CheckResult.PASSED, CheckResult.FAILED
        return Accuracy(
            right=counts.get((passed, True), 0) + counts.get((failed, False), 0),
            wrong=counts.get((passed, False), 0) + counts.get((failed, True), 0),
            unsure=sum(n for (check, _), n in counts.items() if check not in (passed, failed)),
            passed_without_support=counts.get((passed, False), 0),
            failed_with_support=counts.get((failed, True), 0),
        )

    def sample(self, version_id: str, *, size: int = SAMPLE) -> list[SampleRow]:
        """Rows that were checked and that no person has judged yet.

        Each result gives about the same number of rows, because a check that passes nearly
        everything would otherwise hardly ever be tested on what it rejected. The choice is
        always the same for the same rows.
        """
        m, r = MemberRecord, RowRecord
        hidden = self._datasets.hidden_rows()
        with self._datasets.reading() as session:
            key = self._datasets.find(session, version_id)[0].key
            groups: dict[str, list[tuple[bytes, int]]] = {}
            for rev, row_id, check in session.execute(
                select(m.rev, r.row_id, m.check)
                .join(r, r.rev == m.rev)
                .where(
                    m.version_key == key,
                    # The result for a pair says more than whether a passage supports an answer.
                    r.kind == RowKind.CHAT.value,
                    r.purpose == RowPurpose.ANSWER.value,
                    m.check != CheckResult.NOT_CHECKED.value,
                    or_(m.left_out.is_(None), m.left_out == REJECTED),
                    ~exists().where(SupportLabelRecord.rev == m.rev),
                )
            ):
                if row_id not in hidden:
                    order = hashlib.sha256(row_id.encode()).digest()
                    groups.setdefault(check, []).append((order, rev))
            for group in groups.values():
                group.sort()
            chosen: list[tuple[bytes, int]] = []
            depth = 0
            while len(chosen) < size and any(len(g) > depth for g in groups.values()):
                chosen += [g[depth] for g in groups.values() if len(g) > depth]
                depth += 1
            # In an order that says nothing about the result.
            revs = [rev for _, rev in sorted(chosen[:size])]
            found = {
                f.rev: f
                for f in session.execute(
                    store.member_query().where(m.version_key == key, m.rev.in_(revs))
                )
            }
            rows = store.load(session, [found[rev] for rev in revs])
        texts = self.texts(rows)
        return [
            SampleRow(
                row_id=row.row_id,
                question=question_of(row),
                answer=answer_of(row),
                passages=tuple(texts.get(c.chunk_id) or "" for c in row.citations),
            )
            for row in rows
        ]

    def label(self, version_id: str, row_id: str, *, supported: bool) -> None:
        """Keep what a person says about a row, to measure the check. It changes no row."""
        self._datasets.require_visible(row_id)
        with self._datasets.session() as session:
            version, dataset = self._datasets.find(session, version_id)
            self._datasets.require_writable(dataset.line_id)
            rev = self._datasets.member(session, version.key, row_id).rev
            session.merge(
                SupportLabelRecord(
                    rev=rev,
                    supported=supported,
                    labelled_by=self._datasets.user(),
                    labelled_at=self._datasets.now(),
                )
            )
            self._datasets.audit.record(
                "datasets.check_judged",
                "dataset_row",
                row_id,
                {"version_id": version_id, "supported": supported},
                project_id=dataset.project_id,
                session=session,
            )

    # The task

    def texts(self, rows: Iterable[DatasetRow]) -> dict[str, str | None]:
        """The text of each cited passage. None for one that is gone."""
        texts: dict[str, str | None] = {}
        for chunk_id in {c.chunk_id for row in rows for c in row.citations}:
            try:
                texts[chunk_id] = self._datasets.curation.get_chunk(chunk_id).text
            except ChunkNotFoundError:
                texts[chunk_id] = None
        return texts

    def ask(self, job: Job, steps: Sequence[Step]) -> list[GenerateRequest | Outcome]:
        settings = SupportSettings.model_validate(job.settings)
        with self._datasets.reading() as session:
            found = session.execute(
                store.member_query().where(
                    MemberRecord.version_key == job.version_key,
                    RowRecord.row_id.in_([step.target for step in steps]),
                )
            ).all()
            rows = {row.row_id: row for row in store.load(session, found)}
            revs = {f.row_id: f.rev for f in found}
            ready = {
                row.row_id: self._look(session, job, settings, revs[row.row_id], row)
                for row in rows.values()
                if row.purpose is RowPurpose.NOT_IN_DOCUMENTS
            }
        texts = self.texts(row for row in rows.values() if row.row_id not in ready)
        context = CallContext(
            project_id=job.project_id,
            line_id=job.line_id,
            job_id=job.run_id,
            prompt_version=self.prompt_version,
        )
        out: list[GenerateRequest | Outcome] = []
        for step in steps:
            row = rows.get(step.target)
            if row is None:
                out.append(Outcome(failure="The row is not in this version any more."))
                continue
            if row.row_id in ready:
                out.append(
                    self._ask_answered(job, step, settings, row, *ready[row.row_id], context)
                )
                continue
            known = [(c.chunk_id, texts[c.chunk_id]) for c in row.citations]
            passages = tuple((name, text) for name, text in known if text is not None)
            question, answer = question_of(row), answer_of(row)
            findings = check_facts(question, answer, [text for _, text in passages])
            is_pair = row.kind is RowKind.PREFERENCE
            asked = _Asked(
                rev=revs[row.row_id],
                findings=findings if passages else (),
                passages=passages,
                is_pair=is_pair,
                worse_first=is_pair and hashlib.sha256(row.row_id.encode()).digest()[0] % 2 == 1,
            )
            if len(passages) < len(known):
                words = "A passage that this row cites is not stored any more."
                out.append(self._outcome(job, step, asked, CheckResult.UNSURE, words))
            elif row.purpose is not RowPurpose.ANSWER:
                words = "This row declines to answer, so a person has to say whether that is right."
                out.append(self._outcome(job, step, asked, CheckResult.REVIEW, words))
            elif is_pair:
                out.append(self._ask_pair(job, step, settings, row, asked, context))
            elif settings.model_id is None:
                out.append(self._outcome(job, step, asked, *decide(findings, None)))
            else:
                self._asked[job.run_id, step.position] = asked
                out.append(
                    GenerateRequest(
                        model_id=settings.model_id,
                        messages=prompts.support_messages(
                            question, answer, [text for _, text in passages]
                        ),
                        context=context,
                        max_output_tokens=MAX_OUTPUT,
                        response_schema=prompts.support_schema(),
                    )
                )
        return out

    def _look(
        self, session: Session, job: Job, settings: SupportSettings, rev: int, row: DatasetRow
    ) -> tuple[_Asked, tuple[CheckResult, str] | None]:
        """Look for the answer in all documents. When the closest passages and the judge are the
        same as the last time, the last result still counts, and nobody is asked again."""
        lookup = self._datasets.lookup
        own = [citation.chunk_id for citation in row.citations]
        found = lookup.closest(session, job, rev, question_of(row), own)
        asked = _Asked(rev=rev, findings=(), passages=found.closest, looked=found)
        if settings.model_id is None or settings.again or not lookup.is_known(session, rev, found):
            return asked, None
        last = session.execute(
            select(SupportRecord.result, SupportRecord.reason)
            .join(TeacherRow, TeacherRow.key == SupportRecord.judge_key)
            .where(SupportRecord.rev == rev, TeacherRow.model_id == settings.model_id)
            .order_by(SupportRecord.key.desc())
            .limit(1)
        ).one_or_none()
        return asked, None if last is None else (CheckResult(last.result), last.reason)

    def _ask_answered(
        self,
        job: Job,
        step: Step,
        settings: SupportSettings,
        row: DatasetRow,
        asked: _Asked,
        last: tuple[CheckResult, str] | None,
        context: CallContext,
    ) -> GenerateRequest | Outcome:
        if last is not None:
            return self._outcome(job, step, asked, *last)
        if not asked.passages:
            words = "The project has no passage to look in."
            return self._outcome(job, step, asked, CheckResult.UNSURE, words)
        if settings.model_id is None:
            return self._outcome(job, step, asked, *decide_answered(None))
        self._asked[job.run_id, step.position] = asked
        return GenerateRequest(
            model_id=settings.model_id,
            messages=prompts.answered_check_messages(
                question_of(row), [text for _, text in asked.passages]
            ),
            context=replace(context, prompt_version=prompts.ANSWERED_CHECK_VERSION),
            max_output_tokens=MAX_OUTPUT,
            response_schema=prompts.answered_check_schema(),
        )

    def _ask_pair(
        self,
        job: Job,
        step: Step,
        settings: SupportSettings,
        row: DatasetRow,
        asked: _Asked,
        context: CallContext,
    ) -> GenerateRequest | Outcome:
        better, worse = text_of(row.chosen), text_of(row.rejected)
        if (same := why_same(better, worse)) is not None:
            return self._outcome(job, step, asked, CheckResult.FAILED, same)
        if settings.model_id is None and not asked.passages:
            words = "There is no passage to compare the answers with, and no judge looked."
            return self._outcome(job, step, asked, CheckResult.UNSURE, words)
        if settings.model_id is None:
            result, reason = decide_pair(
                asked.findings,
                None,
                has_passages=bool(asked.passages),
                adds_only=only_adds(better, worse),
            )
            return self._outcome(job, step, asked, result, reason)
        self._asked[job.run_id, step.position] = asked
        a, b = (worse, better) if asked.worse_first else (better, worse)
        return GenerateRequest(
            model_id=settings.model_id,
            messages=prompts.pair_check_messages(
                question_of(row), a, b, [text for _, text in asked.passages]
            ),
            context=replace(context, prompt_version=prompts.PAIR_CHECK_VERSION),
            max_output_tokens=MAX_OUTPUT,
            response_schema=prompts.pair_check_schema(),
        )

    def save(self, session: Session, job: Job, step: Step, result: GenerateResult) -> Outcome:
        if result.status is not ResultStatus.COMPLETE:
            return self.fail(job, step, words_for(result))
        asked = self._asked.pop((job.run_id, step.position))
        said = mended(result.data)
        sentence = said["sentence"].strip()
        where = find_sentence(sentence, asked.passages)
        harmful = False
        if asked.looked is not None:
            check, reason = decide_answered(
                Answered(said["verdict"]), said["reason"].strip(), has_sentence=where is not None
            )
        elif asked.is_pair:
            pair = read_pair(said, worse_first=asked.worse_first)
            harmful = pair.worse_harmful
            check, reason = decide_pair(
                asked.findings,
                pair,
                has_passages=bool(asked.passages),
                has_sentence=where is not None,
            )
        else:
            check, reason = decide(
                asked.findings,
                Verdict(said["verdict"]),
                said["reason"].strip(),
                has_sentence=where is not None,
            )
        return self._outcome(
            job,
            step,
            asked,
            check,
            reason,
            sentence=sentence if where is not None else None,
            chunk_id=where,
            judge=teacher_of(result.provenance),
            harmful=harmful,
        )

    def fail(self, job: Job, step: Step, words: str) -> Outcome:
        """No usable answer is "unsure", and never "passed"."""
        asked = self._asked.pop((job.run_id, step.position), None)
        if asked is None:
            return Outcome(failure=words)
        outcome = self._outcome(
            job, step, asked, CheckResult.UNSURE, f"The judge gave no result. {words}"
        )
        return Outcome(failure=words, write=outcome.write)

    def _outcome(
        self,
        job: Job,
        step: Step,
        asked: _Asked,
        result: CheckResult,
        reason: str,
        *,
        sentence: str | None = None,
        chunk_id: str | None = None,
        judge: TeacherRecord | None = None,
        harmful: bool = False,
    ) -> Outcome:
        def write(session: Session) -> None:
            m = MemberRecord
            place = session.execute(
                select(m.position, m.left_out, m.kept).where(
                    m.version_key == job.version_key, m.rev == asked.rev
                )
            ).one_or_none()
            if place is None:
                # Edited while the judge was reading. The new text waits for its own check.
                return
            record = SupportRecord(
                rev=asked.rev,
                result=result.value,
                reason=reason,
                sentence=sentence,
                chunk_id=chunk_id,
                findings=json.dumps(
                    mended([asdict(f) for f in asked.findings]), ensure_ascii=False
                ),
                judge_key=None if judge is None else store.teacher_key(session, judge),
                checked_at=self._datasets.now(),
                harmful=harmful,
            )
            session.add(record)
            if asked.looked is not None:
                self._datasets.lookup.write(session, asked.rev, asked.looked)
            session.flush()
            left_out = None if place.left_out in BY_CHECK else place.left_out
            if result is CheckResult.FAILED and left_out is None and not place.kept:
                left_out = REJECTED if not asked.is_pair else NOT_BETTER
                if asked.looked is not None:
                    left_out = ANSWERED
            session.execute(
                update(m)
                .where(m.version_key == job.version_key, m.position == place.position)
                .values(check=result.value, support_key=record.key, left_out=left_out)
                .execution_options(synchronize_session=False)
            )
            store.touch(session, job.version_key)

        return Outcome(made=int(result is CheckResult.PASSED), write=write)

    def finish(self, job: Job) -> None:
        for key in [key for key in self._asked if key[0] == job.run_id]:
            del self._asked[key]
        self._datasets.lookup.close(job.run_id)
        # Rows that were left out or put back can change the split and the overlap.
        self._datasets.after_change(job.version_id)
