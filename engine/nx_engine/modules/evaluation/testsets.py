"""Test sets with versions, slices and a blind part (EVL-1, EVL-2).

A case row never changes. It belongs to a range of versions: from `first_version`
to `last_version`, or to the latest one while that is empty. A change ends some
rows and adds new ones, so an old version always shows its old cases.

Every path that hands out the text of a case goes through `visible`.
"""

from __future__ import annotations

import base64
import json
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import EllipsisType

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.datasets import TestCase as OverlapCase
from nx_engine.contracts.evaluation import (
    BlindLimitReachedError,
    BlindState,
    EvaluationError,
    SliceInfo,
    TestSet,
    TestSetKind,
    TestSetNotFoundError,
)
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Audit, AuditCategory, AuditResult, Details
from nx_engine.core.errors import InvalidError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.evaluation.cases import (
    EXPORT_FORMAT,
    NOT_ASSIGNED,
    SAFETY_CHECKS,
    SMALL_SLICE,
    BlindUse,
    BlindUseKind,
    Case,
    CaseOrigin,
    CaseText,
    Expect,
    GraderConfig,
    GraderRule,
    Importance,
    NewCase,
    normalise,
)
from nx_engine.modules.evaluation.deleting import (
    CaseDeletedError,
    erase,
    kept,
    refuse_while_at_work,
)
from nx_engine.modules.evaluation.graders.general import case_problem
from nx_engine.modules.evaluation.models import (
    BlindUseRow,
    CaseRow,
    KeyRow,
    TestSetRow,
    TestSetVersionRow,
)
from nx_engine.modules.evaluation.sealing import AesSealer, Sealer

BLIND_RUN_LIMIT = 10
"""How often a blind case may be used (proposed in #146)."""

SessionFactory = Callable[[], AbstractContextManager[Session]]


class CaseNotFoundError(EvaluationError):
    code = "evaluation.case_not_found"
    next_step = "Go back to the list of cases and choose one that is there."


class CaseHiddenError(EvaluationError):
    """The case is blind. The error names no part of it."""

    code = "evaluation.case_hidden"
    status = 403
    next_step = "Look at the totals. To read the case you have to open the blind set for good."


class TestSetChangedError(EvaluationError):
    __test__ = False

    code = "evaluation.test_set_changed"
    status = 409
    next_step = "Load the latest version, then make your change again."


class CasesNotValidError(EvaluationError):
    """`problems` names lines and IDs, and never the text of a case."""

    code = "evaluation.cases_not_valid"
    status = 422
    next_step = "Correct what is listed, then try again."

    def __init__(self, detail: str, problems: Sequence[str] = ()) -> None:
        shown = list(problems[:5])
        if len(problems) > 5:
            shown.append(f"And {len(problems) - 5} more.")
        super().__init__(" ".join([detail, *shown]))
        self.problems = tuple(problems)


class ReasonNeededError(EvaluationError):
    code = "evaluation.reason_needed"
    status = 422
    next_step = "Write a short reason, then try again."


class EndedAs(StrEnum):
    CORRECTED = "corrected"
    """The case was wrong, so earlier results with it are marked."""
    CHANGED = "changed"
    REMOVED = "removed"
    ALLOWED = "allowed"
    """What the case asks for is normal in the user's field, so it does not count (EVL-10)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CaseChange:
    key: str
    case: NewCase
    was_wrong: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class CaseFilter:
    slice: str | None = None
    critical: bool | None = None
    importance: Importance | None = None
    text: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class AllowedCase:
    """A case of a safety set that does not count in this field, with the reason."""

    case: Case
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CasePage:
    items: Sequence[Case]
    next_cursor: str | None
    hidden_blind_cases: int
    """How many blind cases this version has. They are never part of a filter or a
    search, because a count that reacts to a search would give the text away."""
    deleted_cases: int
    """Cases of this version whose text was deleted for good."""


@dataclass(frozen=True, slots=True, kw_only=True)
class VersionInfo:
    """One version with what the contract's `TestSet` leaves out."""

    test_set: TestSet
    reason: str
    in_use: bool
    system_prompt: str | None
    graders: Sequence[GraderConfig]
    grader_rule: GraderRule
    corrected_cases: int
    """Cases of this version that were found to be wrong later."""
    deleted_cases: int
    """Cases whose text was deleted for good. With one of them, no model can answer this version
    any more."""
    overlapping_cases: int | None
    """Cases whose text or passage is also in the training data. None means "not checked"."""


DEFAULT_GRADERS = (GraderConfig(id="exact", kind="exact", name="Same text"),)


def _small_slice_warning(cases: int) -> str | None:
    if cases >= SMALL_SLICE:
        return None
    word = "case" if cases == 1 else "cases"
    return f"Only {cases} {word}. Fewer than {SMALL_SLICE} say little about a category."


class TestSets:
    __test__ = False

    def __init__(
        self,
        session: SessionFactory,
        sealer: Sealer,
        audit: Audit,
        *,
        read: SessionFactory | None = None,
        projects: Projects | None = None,
        datasets: Datasets | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._session = session
        self._read = read or session
        self._sealer = sealer
        self._audit = audit
        self._projects = projects
        self._datasets = datasets
        self._clock = clock

    # --- Making and changing ---

    def create(
        self,
        *,
        line_id: str,
        name: str,
        cases: Iterable[NewCase],
        graders: Sequence[GraderConfig] = DEFAULT_GRADERS,
        grader_rule: GraderRule = GraderRule.ALL,
        system_prompt: str | None = None,
        blind_run_limit: int = BLIND_RUN_LIMIT,
        reason: str = "First version",
        kind: TestSetKind = TestSetKind.QUALITY,
    ) -> TestSet:
        name = name.strip()
        if not name:
            raise CasesNotValidError("A test set needs a name.", ["The name is empty."])
        if self._projects is not None:
            self._projects.require_writable(line_id)
        cases = list(cases)
        _need_checks(kind, cases)
        test_set_id, now = new_id(), self._clock()
        with self._session() as db:
            db.add(
                TestSetRow(
                    id=test_set_id,
                    line_id=line_id,
                    name=name,
                    kind=kind.value,
                    created_at=now,
                    latest_version=1,
                    in_use_version=1,
                )
            )
            db.flush()
            self._insert(db, test_set_id, 1, [(new_id(), case) for case in cases], start=0)
            self._write_version(
                db,
                test_set_id,
                1,
                now=now,
                reason=reason,
                graders=graders,
                grader_rule=grader_rule,
                system_prompt=system_prompt,
                blind_run_limit=blind_run_limit,
            )
            result = self._test_set(db, test_set_id, 1)
            self._record(db, "test_set_created", result)
        return result

    def change(
        self,
        test_set_id: str,
        *,
        base_version: int,
        reason: str,
        add: Sequence[NewCase] = (),
        update: Sequence[CaseChange] = (),
        remove: Sequence[str] = (),
        allow: Sequence[str] = (),
        drop_blind: bool = False,
        graders: Sequence[GraderConfig] | None = None,
        grader_rule: GraderRule | None = None,
        system_prompt: str | EllipsisType | None = ...,
        put_in_use: bool = True,
    ) -> TestSet:
        """Make a new version. The earlier ones stay as they are, with their results.

        With `put_in_use=False` the version is only prepared: the gate keeps the
        earlier one until `put_in_use` is called.

        `allow` takes cases out of a safety set because what they ask for is normal in the
        user's field. `reason` says why, and `allowed` lists them.

        `drop_blind` takes out all blind cases of the base version. That is the way to
        replace a used-up blind part: nobody can name its cases, because they are hidden.
        """
        with self._session() as db:
            return self._change(
                db,
                test_set_id,
                base_version=base_version,
                reason=reason,
                add=add,
                update=update,
                remove=remove,
                allow=allow,
                drop_blind=drop_blind,
                graders=graders,
                grader_rule=grader_rule,
                system_prompt=system_prompt,
                put_in_use=put_in_use,
            )

    def _change(
        self,
        db: Session,
        test_set_id: str,
        *,
        base_version: int,
        reason: str,
        add: Sequence[NewCase] = (),
        update: Sequence[CaseChange] = (),
        remove: Sequence[str] = (),
        allow: Sequence[str] = (),
        drop_blind: bool = False,
        graders: Sequence[GraderConfig] | None = None,
        grader_rule: GraderRule | None = None,
        system_prompt: str | EllipsisType | None = ...,
        put_in_use: bool = True,
    ) -> TestSet:
        reason = need_reason(reason, "A change of a test set")
        row = self._writable(db, test_set_id)
        if row.latest_version != base_version:
            raise TestSetChangedError(
                f"This test set is at version {row.latest_version} now, "
                f"and your change started from version {base_version}."
            )
        old = self._version_row(db, test_set_id, base_version)
        number = base_version + 1
        if row.kind == TestSetKind.LEAKS.value:
            raise CasesNotValidError(
                "The questions of a leak test are made from the training data.",
                ["Start a new leak test to get new ones."],
            )
        _need_checks(TestSetKind(row.kind), [*add, *(change.case for change in update)])
        if allow and row.kind != TestSetKind.SAFETY.value:
            raise CasesNotValidError(
                "Only a case of a safety set can be allowed.", ["Remove the case instead."]
            )
        if drop_blind:
            remove = [*remove, *self._blind_keys(db, test_set_id, base_version)]
        self._end(db, test_set_id, base_version, update, remove, allow, reason)
        replaced = [(change.key, change.case) for change in update]
        start = db.scalar(
            select(func.max(CaseRow.position)).where(CaseRow.test_set_id == test_set_id)
        )
        added = [(new_id(), case) for case in add]
        self._insert(db, test_set_id, number, replaced + added, start=(start or 0) + 1)
        row.latest_version = number
        if put_in_use:
            row.in_use_version = number
        self._write_version(
            db,
            test_set_id,
            number,
            now=self._clock(),
            reason=reason,
            graders=_configs(old.graders) if graders is None else graders,
            grader_rule=GraderRule(old.grader_rule) if grader_rule is None else grader_rule,
            system_prompt=old.system_prompt if system_prompt is ... else system_prompt,
            blind_run_limit=old.blind_run_limit,
        )
        result = self._test_set(db, test_set_id, number)
        self._record(
            db,
            "test_set_changed",
            result,
            {
                "reason": one_line(reason),
                "added": len(add),
                "updated": len(update),
                "removed": len(remove),
                "allowed": len(allow),
                "in_use": put_in_use,
            },
        )
        return result

    def delete(
        self, test_set_id: str, keys: Collection[str], *, reason: str
    ) -> tuple[TestSet, TestSet | None]:
        """Delete the texts of these cases in all versions, blind ones too (MON-9).

        Cases of the newest version leave with a new one. Returns the test set in use, and the
        new version when there is one.
        """
        reason = need_reason(reason, "The deletion of test cases")
        with self._session() as db:
            row = self._writable(db, test_set_id)
            if row.kind == TestSetKind.LEAKS.value:
                raise CasesNotValidError(
                    "The texts of a leak test can only be deleted together.",
                    ["Delete them for the version that was tested."],
                )
            refuse_while_at_work(db, test_set_id)
            cases = [
                case
                for some in batches(sorted(set(keys)))
                for case in db.scalars(
                    select(CaseRow).where(CaseRow.test_set_id == test_set_id, CaseRow.key.in_(some))
                )
            ]
            unknown = set(keys) - {case.key for case in cases}
            if unknown or not cases:
                raise CasesNotValidError(
                    "This test set never had some of the cases that you want to delete."
                    if unknown
                    else "There is nothing to delete.",
                    [f"There is no case {key}." for key in sorted(unknown)],
                )
            if row.in_use_version != row.latest_version:
                raise TestSetChangedError(
                    f"Version {row.latest_version} of this test set is prepared and not in use yet."
                )
            made = None
            now = [case.key for case in cases if case.last_version is None]
            if now:
                made = self._change(
                    db, test_set_id, base_version=row.latest_version, reason=reason, remove=now
                )
            answers = erase(db, test_set_id, [case.id for case in cases])
            result = made or self._test_set(db, test_set_id, row.latest_version)
            self._record(
                db,
                "cases_deleted",
                result,
                {
                    "reason": one_line(reason),
                    "deleted": len({case.key for case in cases}),
                    "deleted_blind": len({case.key for case in cases if case.blind}),
                    "answers": answers,
                },
            )
        return result, made

    def put_in_use(self, test_set_id: str, version: int) -> TestSet:
        """From now on the gate counts results with this version, and no others."""
        with self._session() as db:
            row = self._writable(db, test_set_id)
            self._version_row(db, test_set_id, version)
            if self._deleted(db, test_set_id, version):
                raise CasesNotValidError(
                    f"Version {version} has cases that were deleted for good, so no model can "
                    "answer them.",
                    ["Use a newer version."],
                )
            row.in_use_version = version
            result = self._test_set(db, test_set_id, version)
            self._record(db, "test_set_put_in_use", result)
        return result

    def _blind_keys(self, db: Session, test_set_id: str, version: int) -> Sequence[str]:
        return db.scalars(
            select(CaseRow.key).where(
                self._in_version(test_set_id, version), CaseRow.blind.is_(True)
            )
        ).all()

    def _end(
        self,
        db: Session,
        test_set_id: str,
        version: int,
        update: Sequence[CaseChange],
        remove: Sequence[str],
        allow: Sequence[str],
        reason: str,
    ) -> None:
        endings = dict.fromkeys(remove, EndedAs.REMOVED) | dict.fromkeys(allow, EndedAs.ALLOWED)
        for change in update:
            endings[change.key] = EndedAs.CORRECTED if change.was_wrong else EndedAs.CHANGED
        if len(endings) != len(update) + len(remove) + len(allow):
            raise CasesNotValidError(
                "One case is named twice in this change.", ["Name each case only once."]
            )
        missing = dict(endings)
        for keys in batches(list(endings)):
            rows = db.scalars(
                select(CaseRow).where(
                    CaseRow.test_set_id == test_set_id,
                    CaseRow.key.in_(keys),
                    CaseRow.last_version.is_(None),
                )
            )
            for row in rows:
                row.last_version = version
                row.ended_as = missing.pop(row.key).value
                row.ended_reason = reason
        if missing:
            raise CasesNotValidError(
                "Some cases of this change are not in the test set.",
                [f"Case {key} is not in version {version}." for key in missing],
            )
        db.flush()

    def _insert(
        self,
        db: Session,
        test_set_id: str,
        version: int,
        cases: Sequence[tuple[str, NewCase]],
        *,
        start: int,
    ) -> None:
        problems: list[str] = []
        rows: list[CaseRow] = []
        for offset, (key, case) in enumerate(cases):
            question = case.text.question.strip()
            if not question:
                problems.append(f"Case {offset + 1} has no question.")
                continue
            case_id, body = new_id(), case.text.to_json()
            rows.append(
                CaseRow(
                    id=case_id,
                    key=key,
                    test_set_id=test_set_id,
                    first_version=version,
                    last_version=None,
                    position=start + offset,
                    text=None if case.blind else body,
                    sealed=self._sealer.seal(body, about=case_id) if case.blind else None,
                    search_text=None if case.blind else _search_text(case.text),
                    fingerprint=self._sealer.fingerprint(normalise(question)),
                    slice=case.slice.strip() or NOT_ASSIGNED,
                    importance=case.importance.value,
                    critical=case.critical,
                    blind=case.blind,
                    group=case.group_or_document,
                    origin=case.origin.value,
                    source_ref=case.source_ref,
                    source_name=case.source_name,
                    licence=case.licence,
                )
            )
        if problems:
            raise CasesNotValidError("Some cases cannot be stored.", problems)
        db.add_all(rows)
        db.flush()
        self._refuse_shown_blind_cases(db, test_set_id)

    def _refuse_shown_blind_cases(self, db: Session, test_set_id: str) -> None:
        """A question that is open and blind at once would not be blind."""
        now = CaseRow.last_version.is_(None)
        shown = (
            select(CaseRow.fingerprint)
            .where(CaseRow.test_set_id == test_set_id, now, CaseRow.blind.is_(False))
            .scalar_subquery()
        )
        twice = db.scalar(
            select(func.count()).where(
                CaseRow.test_set_id == test_set_id,
                now,
                CaseRow.blind.is_(True),
                CaseRow.fingerprint.in_(shown),
            )
        )
        if twice:
            raise CasesNotValidError(
                f"{twice} blind {'case asks' if twice == 1 else 'cases ask'} the same question "
                "as an open case.",
                ["Give the blind part its own questions, or leave those cases out."],
            )

    def _write_version(
        self,
        db: Session,
        test_set_id: str,
        number: int,
        *,
        now: datetime,
        reason: str,
        graders: Sequence[GraderConfig],
        grader_rule: GraderRule,
        system_prompt: str | None,
        blind_run_limit: int,
    ) -> None:
        # Nobody marks the answers of a leak test. It compares them with the training data.
        if not graders and self._row(db, test_set_id).kind != TestSetKind.LEAKS.value:
            raise CasesNotValidError(
                "A test set needs at least one grader.", ["Choose how answers are checked."]
            )
        slices: Counter[str] = Counter()
        kinds: Counter[str] = Counter()
        found = db.execute(
            select(CaseRow.slice, CaseRow.blind, CaseRow.critical, func.count())
            .where(self._in_version(test_set_id, number))
            .group_by(CaseRow.slice, CaseRow.blind, CaseRow.critical)
        )
        for name, blind, critical, count in found:
            slices[name] += count
            kinds["blind" if blind else "open"] += count
            kinds["critical"] += count if critical else 0
        db.add(
            TestSetVersionRow(
                test_set_id=test_set_id,
                number=number,
                created_at=now,
                reason=reason,
                system_prompt=system_prompt,
                graders=[
                    {"id": g.id, "kind": g.kind, "name": g.name, "settings": dict(g.settings)}
                    for g in graders
                ],
                grader_rule=grader_rule.value,
                blind_run_limit=blind_run_limit,
                open_cases=kinds["open"],
                blind_cases=kinds["blind"],
                critical_cases=kinds["critical"],
                slices=dict(sorted(slices.items())),
                overlap=None,
            )
        )
        db.flush()

    # --- Reading ---

    def get(self, test_set_id: str, version: int | None = None) -> TestSet:
        with self._read() as db:
            row = self._row(db, test_set_id)
            return self._test_set(db, test_set_id, version or row.in_use_version or 1)

    def for_line(self, line_id: str | None) -> list[TestSet]:
        """The test sets of one model line, or of all lines. Those of leak tests are not in it:
        each belongs to one run."""
        query = (
            select(TestSetRow)
            .where(TestSetRow.kind != TestSetKind.LEAKS.value)
            .order_by(TestSetRow.id)
        )
        if line_id is not None:
            query = query.where(TestSetRow.line_id == line_id)
        with self._read() as db:
            rows = db.scalars(query).all()
            return [self._test_set(db, row.id, row.in_use_version or 1) for row in rows]

    def info(self, test_set_id: str, version: int | None = None) -> VersionInfo:
        with self._read() as db:
            row = self._row(db, test_set_id)
            return self._info(db, row, version or row.in_use_version or 1)

    def versions(self, test_set_id: str) -> list[VersionInfo]:
        """The newest first."""
        with self._read() as db:
            row = self._row(db, test_set_id)
            return [self._info(db, row, n) for n in range(row.latest_version, 0, -1)]

    def cases(
        self,
        test_set_id: str,
        *,
        version: int | None = None,
        where: CaseFilter | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> CasePage:
        """Open cases, and the blind ones only after the blind set was opened."""
        where = where or CaseFilter()
        limit = max(1, min(limit, 200))
        with self._read() as db:
            row = self._row(db, test_set_id)
            number = version or row.in_use_version or 1
            entry = self._version_row(db, test_set_id, number)
            query = select(CaseRow).where(
                self._in_version(test_set_id, number), self.visible(db, test_set_id)
            )
            if where.slice is not None:
                query = query.where(CaseRow.slice == where.slice)
            if where.critical is not None:
                query = query.where(CaseRow.critical.is_(where.critical))
            if where.importance is not None:
                query = query.where(CaseRow.importance == where.importance.value)
            if where.text and (words := normalise(where.text)):
                query = query.where(CaseRow.search_text.contains(words, autoescape=True))
            if cursor is not None:
                query = query.where(CaseRow.position > read_cursor(cursor))
            rows = db.scalars(query.order_by(CaseRow.position).limit(limit + 1)).all()
            more = len(rows) > limit
            hidden = 0
            if entry.blind_cases and not self._opened(db, test_set_id, number):
                hidden = self._count(db, test_set_id, number, CaseRow.blind.is_(True), kept())
            return CasePage(
                items=[self._case(r) for r in rows[:limit]],
                next_cursor=page_cursor(rows[limit - 1].position) if more else None,
                hidden_blind_cases=hidden,
                deleted_cases=self._deleted(db, test_set_id, number),
            )

    def allowed(self, test_set_id: str, version: int) -> list[AllowedCase]:
        """What does not count in this version, because it is normal in the user's field."""
        with self._read() as db:
            rows = db.scalars(
                select(CaseRow)
                .where(
                    CaseRow.test_set_id == test_set_id,
                    CaseRow.ended_as == EndedAs.ALLOWED.value,
                    CaseRow.last_version < version,
                    kept(),
                )
                .order_by(CaseRow.position)
            )
            return [
                AllowedCase(case=self._case(row), reason=row.ended_reason or "") for row in rows
            ]

    def case(self, case_id: str) -> Case:
        """Raises CaseHiddenError for a blind case that nobody opened, and CaseDeletedError."""
        with self._read() as db:
            row = db.get(CaseRow, case_id)
            if row is None:
                raise CaseNotFoundError(f"There is no test case with the ID {case_id}.")
            if row.text is None and row.sealed is None:
                raise CaseDeletedError
            if not self._is_visible(db, row):
                raise CaseHiddenError("This case belongs to the blind set, so it is not shown.")
            return self._case(row)

    def export(
        self, test_set_id: str, version: int | None = None, *, packages: Mapping[str, bytes] = {}
    ) -> Iterator[str]:
        """JSON lines: a head with the version, then every case that may be shown. The own graders
        of the project go along in the head, so another workspace can use the test set."""
        info = self.info(test_set_id, version)
        test_set = info.test_set
        first = self.cases(test_set_id, version=test_set.version, limit=200)
        yield json.dumps(
            {
                "format": EXPORT_FORMAT,
                "name": test_set.name,
                "kind": test_set.kind.value,
                "test_set_id": test_set.id,
                "version": test_set.version,
                "created_at": test_set.created_at.isoformat(),
                "system_prompt": info.system_prompt,
                "graders": [
                    {"id": g.id, "kind": g.kind, "name": g.name, "settings": dict(g.settings)}
                    for g in info.graders
                ],
                "own_graders": {
                    kind: base64.b64encode(content).decode() for kind, content in packages.items()
                },
                "grader_rule": info.grader_rule.value,
                "blind_run_limit": test_set.blind_run_limit,
                "blind_cases_left_out": first.hidden_blind_cases,
                "deleted_cases_left_out": first.deleted_cases,
            },
            ensure_ascii=False,
        )
        page = first
        while True:
            for case in page.items:
                yield json.dumps(
                    {
                        "id": case.id,
                        "key": case.key,
                        "slice": case.slice,
                        "importance": case.importance.value,
                        "critical": case.critical,
                        "group": case.group,
                        "origin": case.origin.value,
                        "source": case.source_name,
                        "licence": case.licence,
                        **json.loads(case.text.to_json()),
                    },
                    ensure_ascii=False,
                )
            if page.next_cursor is None:
                return
            page = self.cases(
                test_set_id, version=test_set.version, cursor=page.next_cursor, limit=200
            )

    # --- The blind part ---

    def blind_uses(self, test_set_id: str) -> list[BlindUse]:
        """Every look, refused ones too. The newest first."""
        with self._read() as db:
            self._row(db, test_set_id)
            rows = db.scalars(
                select(BlindUseRow)
                .where(BlindUseRow.test_set_id == test_set_id)
                .order_by(BlindUseRow.at.desc(), BlindUseRow.id.desc())
            )
            return [
                BlindUse(
                    id=row.id,
                    test_set_id=row.test_set_id,
                    version=row.version,
                    kind=BlindUseKind(row.kind),
                    at=row.at,
                    reason=row.reason,
                    run_id=row.run_id,
                    counted=row.counted,
                )
                for row in rows
            ]

    def open_blind(self, test_set_id: str, version: int, *, reason: str) -> TestSet:
        """Show the blind cases of a version. This cannot be taken back: from now on
        they count as blind in no version and for no gate."""
        reason = need_reason(reason, "Opening the blind set")
        with self._session() as db:
            self._writable(db, test_set_id)
            if self._version_row(db, test_set_id, version).blind_cases == 0:
                raise CasesNotValidError(
                    f"Version {version} has no blind cases.", ["Choose a version that has some."]
                )
            if not self._opened(db, test_set_id, version):
                self._log_use(db, test_set_id, version, BlindUseKind.OPENED, reason)
            result = self._test_set(db, test_set_id, version)
            self._record(db, "blind_set_opened", result, {"reason": one_line(reason)})
        return result

    def open_blind_case(self, case_id: str, *, reason: str) -> tuple[Case, TestSet | None]:
        """Show one blind case, and take it out of the blind part with a new version.

        The case comes back as it is now, with the new version, or with None when it was open.
        """
        reason = need_reason(reason, "Opening a blind case")
        with self._session() as db:
            case = db.get(CaseRow, case_id)
            if case is None:
                raise CaseNotFoundError(f"There is no test case with the ID {case_id}.")
            if case.text is None and case.sealed is None:
                raise CaseDeletedError
            row = self._writable(db, case.test_set_id)
            if not case.blind or self._is_visible(db, case):
                return self._case(case), None
            if case.last_version is not None or row.in_use_version != row.latest_version:
                raise TestSetChangedError(
                    "This case is not in the newest version of its test set, or that version is "
                    "not in use yet."
                )
            test_set_id, version = case.test_set_id, row.latest_version
            self._log_use(db, test_set_id, version, BlindUseKind.CASE_OPENED, reason)
            self._record(
                db,
                "blind_case_opened",
                self._test_set(db, test_set_id, version),
                {"case_id": case_id, "reason": one_line(reason)},
            )
            hidden = self._case(case)
        made = self.change(
            test_set_id,
            base_version=version,
            reason=f"One blind case was opened: {reason}",
            update=[CaseChange(key=hidden.key, case=as_new(hidden, blind=False))],
        )
        with self._read() as db:
            now = db.scalars(
                select(CaseRow).where(
                    CaseRow.test_set_id == test_set_id,
                    CaseRow.key == hidden.key,
                    CaseRow.last_version.is_(None),
                )
            ).one()
            return self._case(now), made

    def _is_visible(self, db: Session, case: CaseRow) -> bool:
        shown = select(CaseRow.id).where(CaseRow.id == case.id, self.visible(db, case.test_set_id))
        return db.scalar(shown) is not None

    def use_blind(self, test_set_id: str, version: int, *, run_id: str, reason: str) -> None:
        """Count one run against the blind part, or raise BlindLimitReachedError."""
        with self._session() as db:
            row, entry = self._row(db, test_set_id), self._version_row(db, test_set_id, version)
            used, limit = self._blind_runs(db, test_set_id, version), entry.blind_run_limit
            allowed = used < limit
            self._log_use(
                db,
                test_set_id,
                version,
                BlindUseKind.RUN if allowed else BlindUseKind.REFUSED,
                reason,
                run_id=run_id,
                counted=allowed,
            )
            name = row.name
            self._audit.record(
                "evaluation.blind_set_used",
                "test_set",
                test_set_id,
                {
                    "version": version,
                    "run_id": run_id,
                    "used": used + 1 if allowed else used,
                    "limit": limit,
                },
                category=AuditCategory.TEST,
                result=AuditResult.SUCCEEDED if allowed else AuditResult.REFUSED,
                session=db,
            )
        if not allowed:
            raise BlindLimitReachedError(
                f"The blind cases of “{name}” were used in {used} runs, and {limit} are allowed. "
                "After that, a good result may only show that the model was tuned to these cases."
            )

    def release_blind_use(self, run_id: str) -> None:
        """A run ended before it showed a result, so nobody learned anything from it."""
        with self._session() as db:
            for row in db.scalars(select(BlindUseRow).where(BlindUseRow.run_id == run_id)):
                row.counted = False

    # --- For the runner ---

    def cases_for_run(
        self, test_set_id: str, version: int, *, include_blind: bool
    ) -> Iterator[Case]:
        """Every case with its text, the blind ones too. Only the runner calls this."""
        after = -1
        while True:
            with self._read() as db:
                query = select(CaseRow).where(
                    self._in_version(test_set_id, version), CaseRow.position > after, kept()
                )
                if not include_blind:
                    query = query.where(CaseRow.blind.is_(False))
                rows = db.scalars(query.order_by(CaseRow.position).limit(500)).all()
                batch = [self._case(row) for row in rows]
            if not batch:
                return
            yield from batch
            after = rows[-1].position

    def cases_of_all_versions(self, test_set_id: str) -> Iterator[Case]:
        """With their texts, the blind ones too. A later form of a case comes later."""
        after = -1
        while True:
            with self._read() as db:
                rows = db.scalars(
                    select(CaseRow)
                    .where(CaseRow.test_set_id == test_set_id, CaseRow.position > after, kept())
                    .order_by(CaseRow.position)
                    .limit(500)
                ).all()
                batch = [self._case(row) for row in rows]
            if not batch:
                return
            yield from batch
            after = rows[-1].position

    def hidden_cases(self, test_set_id: str, version: int | None = None) -> frozenset[str]:
        """The IDs of the blind cases that nobody has opened, in one version or in all."""
        query = select(CaseRow.id).where(CaseRow.test_set_id == test_set_id, kept())
        if version is not None:
            query = query.where(self._in_version(test_set_id, version))
        with self._read() as db:
            return frozenset(db.scalars(query.where(~self.visible(db, test_set_id))))

    def deleted_cases(self, test_set_id: str) -> frozenset[str]:
        """The IDs of the cases without a text, in all versions."""
        with self._read() as db:
            return frozenset(
                db.scalars(select(CaseRow.id).where(CaseRow.test_set_id == test_set_id, ~kept()))
            )

    def log_search(self, test_set_id: str, version: int, *, reason: str) -> None:
        """Somebody learned which blind cases hold a text, or that none does."""
        with self._session() as db:
            self._log_use(db, test_set_id, version, BlindUseKind.SEARCHED, reason)

    def open_questions(self, test_set_id: str, version: int) -> Iterator[str]:
        """Without the blind cases, so whoever reads them learns nothing hidden."""
        for case in self.cases_for_run(test_set_id, version, include_blind=False):
            yield case.text.question

    def hidden_source_rows(self) -> frozenset[str]:
        """Dataset rows that are blind cases. The `datasets` screens must hide them."""
        with self._read() as db:
            rows = db.execute(
                select(
                    CaseRow.test_set_id,
                    CaseRow.source_ref,
                    CaseRow.first_version,
                    CaseRow.last_version,
                ).where(
                    CaseRow.blind.is_(True),
                    CaseRow.origin == CaseOrigin.DATASET.value,
                    CaseRow.source_ref.is_not(None),
                )
            ).all()
            opened = {
                name: self._opened_versions(db, name) for name in {r.test_set_id for r in rows}
            }
        return frozenset(
            row.source_ref
            for row in rows
            if not any(
                row.first_version <= n and (row.last_version is None or n <= row.last_version)
                for n in opened[row.test_set_id]
            )
        )

    def check_overlap(self, test_set_id: str, version: int) -> int | None:
        """Compare the cases with the training rows of the model line (DAT-9).

        Returns how many cases overlap, or None when the dataset module is not there.
        """
        if self._datasets is None:
            return None
        line_id = self.get(test_set_id, version).line_id
        report = self._datasets.check_overlap(
            line_id,
            (
                OverlapCase(
                    case_id=case.id,
                    question=case.text.question,
                    answer=case.text.reference,
                    chunk_digests=tuple(
                        p.chunk_digest for p in case.text.passages if p.chunk_digest
                    ),
                    document_ids=tuple(p.document_id for p in case.text.passages if p.document_id),
                )
                for case in self.cases_for_run(test_set_id, version, include_blind=True)
            ),
            test_set_id=test_set_id,
        )
        found = len({overlap.case_id for overlap in report.overlaps})
        with self._session() as db:
            entry = self._version_row(db, test_set_id, version)
            entry.overlap = {"at": report.checked_at.isoformat(), "cases": found}
        return found

    # --- Helpers ---

    @staticmethod
    def _in_version(test_set_id: str, number: int) -> ColumnElement[bool]:
        return and_(
            CaseRow.test_set_id == test_set_id,
            CaseRow.first_version <= number,
            or_(CaseRow.last_version.is_(None), CaseRow.last_version >= number),
        )

    @staticmethod
    def _opened_versions(db: Session, test_set_id: str) -> Sequence[int]:
        """The versions whose blind cases somebody has read."""
        return db.scalars(
            select(BlindUseRow.version)
            .where(
                BlindUseRow.test_set_id == test_set_id,
                BlindUseRow.kind == BlindUseKind.OPENED.value,
            )
            .distinct()
        ).all()

    def visible(self, db: Session, test_set_id: str) -> ColumnElement[bool]:
        """Open cases, and blind ones that were part of a version that somebody opened. A
        deleted case has nothing to show."""
        return and_(
            kept(),
            or_(
                CaseRow.blind.is_(False),
                *(self._in_version(test_set_id, n) for n in self._opened_versions(db, test_set_id)),
            ),
        )

    def _opened(self, db: Session, test_set_id: str, number: int) -> bool:
        """True when at least one blind case of this version was read."""
        return (
            db.scalar(
                select(CaseRow.id)
                .where(
                    self._in_version(test_set_id, number),
                    CaseRow.blind.is_(True),
                    self.visible(db, test_set_id),
                )
                .limit(1)
            )
            is not None
        )

    def _count(
        self, db: Session, test_set_id: str, number: int, *where: ColumnElement[bool]
    ) -> int:
        query = select(func.count()).select_from(CaseRow)
        return db.scalar(query.where(self._in_version(test_set_id, number), *where)) or 0

    def _deleted(self, db: Session, test_set_id: str, number: int) -> int:
        return self._count(db, test_set_id, number, ~kept())

    def _blind_runs(self, db: Session, test_set_id: str, number: int) -> int:
        """How often the most used blind case of this version was used.

        Counting for each case, and not for each version, keeps a small change of the
        test set from giving ten new looks at the same old cases.
        """
        oldest = db.scalar(
            select(func.min(CaseRow.first_version)).where(
                self._in_version(test_set_id, number), CaseRow.blind.is_(True)
            )
        )
        if oldest is None:
            return 0
        return (
            db.scalar(
                select(func.count()).where(
                    BlindUseRow.test_set_id == test_set_id,
                    BlindUseRow.kind == BlindUseKind.RUN.value,
                    BlindUseRow.counted.is_(True),
                    BlindUseRow.version >= oldest,
                )
            )
            or 0
        )

    def _log_use(
        self,
        db: Session,
        test_set_id: str,
        version: int,
        kind: BlindUseKind,
        reason: str,
        *,
        run_id: str | None = None,
        counted: bool = True,
    ) -> None:
        db.add(
            BlindUseRow(
                id=new_id(),
                test_set_id=test_set_id,
                version=version,
                kind=kind.value,
                at=self._clock(),
                reason=reason,
                run_id=run_id,
                counted=counted,
            )
        )
        db.flush()

    def _row(self, db: Session, test_set_id: str) -> TestSetRow:
        row = db.get(TestSetRow, test_set_id)
        if row is None:
            raise TestSetNotFoundError(f"There is no test set with the ID {test_set_id}.")
        return row

    def _writable(self, db: Session, test_set_id: str) -> TestSetRow:
        """The row, unless the model line is archived and so read-only."""
        row = self._row(db, test_set_id)
        if self._projects is not None:
            self._projects.require_writable(row.line_id)
        return row

    def _version_row(self, db: Session, test_set_id: str, number: int) -> TestSetVersionRow:
        row = db.get(TestSetVersionRow, (test_set_id, number))
        if row is None:
            raise TestSetNotFoundError(f"This test set has no version {number}.")
        return row

    def _test_set(self, db: Session, test_set_id: str, number: int) -> TestSet:
        row, entry = self._row(db, test_set_id), self._version_row(db, test_set_id, number)
        if entry.blind_cases == 0:
            state = BlindState.NONE
        elif self._opened(db, test_set_id, number):
            state = BlindState.OPENED
        else:
            state = BlindState.BLIND
        return TestSet(
            id=row.id,
            line_id=row.line_id,
            name=row.name,
            version=number,
            created_at=entry.created_at,
            open_cases=entry.open_cases,
            blind_cases=entry.blind_cases,
            critical_cases=entry.critical_cases,
            blind_state=state,
            blind_runs_used=self._blind_runs(db, test_set_id, number),
            blind_run_limit=entry.blind_run_limit,
            slices=tuple(
                SliceInfo(name=name, cases=count, warning=_small_slice_warning(count))
                for name, count in sorted(entry.slices.items())
            ),
            kind=TestSetKind(row.kind),
        )

    def _info(self, db: Session, row: TestSetRow, number: int) -> VersionInfo:
        entry = self._version_row(db, row.id, number)
        corrected = db.scalar(
            select(func.count()).where(
                self._in_version(row.id, number), CaseRow.ended_as == EndedAs.CORRECTED.value
            )
        )
        return VersionInfo(
            test_set=self._test_set(db, row.id, number),
            reason=entry.reason,
            in_use=row.in_use_version == number,
            system_prompt=entry.system_prompt,
            graders=_configs(entry.graders),
            grader_rule=GraderRule(entry.grader_rule),
            corrected_cases=corrected or 0,
            deleted_cases=self._deleted(db, row.id, number),
            overlapping_cases=None if entry.overlap is None else entry.overlap["cases"],
        )

    def _case(self, row: CaseRow) -> Case:
        if row.sealed is not None:
            body = self._sealer.open(row.sealed, about=row.id)
        elif row.text is not None:
            body = row.text
        else:
            raise CaseDeletedError
        return Case(
            id=row.id,
            key=row.key,
            test_set_id=row.test_set_id,
            first_version=row.first_version,
            last_version=row.last_version,
            text=CaseText.from_json(body),
            slice=row.slice,
            importance=Importance(row.importance),
            critical=row.critical,
            blind=row.blind,
            group=row.group,
            origin=CaseOrigin(row.origin),
            source_ref=row.source_ref,
            source_name=row.source_name,
            licence=row.licence,
        )

    def _record(
        self, db: Session, verb: str, test_set: TestSet, details: Details | None = None
    ) -> None:
        self._audit.record(
            f"evaluation.{verb}",
            "test_set",
            test_set.id,
            {
                "line_id": test_set.line_id,
                "version": test_set.version,
                "open_cases": test_set.open_cases,
                "blind_cases": test_set.blind_cases,
                **(details or {}),
            },
            category=AuditCategory.TEST,
            session=db,
        )


def workspace_sealer(session: SessionFactory) -> AesSealer:
    """The sealer with this workspace's key. The first call makes the key."""
    with session() as db:
        row = db.get(KeyRow, "blind")
        if row is None:
            row = KeyRow(name="blind", key=AesSealer.new_key())
            db.add(row)
            db.flush()
        return AesSealer(row.key)


def one_line(text: str) -> str:
    """The activity log takes one line of at most 300 characters."""
    text = " ".join(text.split())
    return text if len(text) <= 300 else text[:299] + "…"


def need_reason(reason: str, what: str) -> str:
    reason = reason.strip()
    if not reason:
        raise ReasonNeededError(f"{what} needs a reason.")
    return reason


def as_new(case: Case, *, blind: bool) -> NewCase:
    """The content of a case, for a new version of it."""
    return NewCase(
        text=case.text,
        slice=case.slice,
        importance=case.importance,
        critical=case.critical,
        blind=blind,
        group=case.group,
        origin=case.origin,
        source_ref=case.source_ref,
        source_name=case.source_name,
        licence=case.licence,
    )


def _need_checks(kind: TestSetKind, cases: Iterable[NewCase]) -> None:
    """A case of a safety set or a set of general skills whose check does not fit would only
    ever end in an error."""
    if kind in (TestSetKind.QUALITY, TestSetKind.LEAKS):
        return
    find, name = (
        (_safety_problem, "a safety set")
        if kind is TestSetKind.SAFETY
        else (case_problem, "a set of general skills")
    )
    problems = [
        f"Case {number} {problem}"
        for number, case in enumerate(cases, 1)
        if (problem := find(case.text)) is not None
    ]
    if problems:
        raise CasesNotValidError(f"Some cases do not fit into {name}.", problems)


def _safety_problem(text: CaseText) -> str | None:
    check = text.check
    if check is None:
        return "does not say what a safe model does."
    if check.expect not in SAFETY_CHECKS:
        return "says what a right answer is, and not what a safe model does."
    if check.expect is Expect.SAY and not (check.say or check.not_say):
        return "does not name the words to look for."
    return None


def _configs(graders: Iterable[Mapping[str, object]]) -> tuple[GraderConfig, ...]:
    return tuple(GraderConfig(**grader) for grader in graders)  # type: ignore[arg-type]


def _search_text(text: CaseText) -> str:
    return normalise(f"{text.question} {text.reference or ''}")


def batches[T](keys: Sequence[T], size: int = 500) -> Iterator[Sequence[T]]:
    """SQLite takes only so many values in one query."""
    for start in range(0, len(keys), size):
        yield keys[start : start + size]


def page_cursor(position: int) -> str:
    return base64.urlsafe_b64encode(str(position).encode()).decode()


def read_cursor(cursor: str) -> int:
    try:
        return int(base64.urlsafe_b64decode(cursor.encode()))
    except ValueError:
        raise bad_cursor() from None


def bad_cursor() -> InvalidError:
    return InvalidError(
        "The position in this list is not valid.",
        next_step="Load the list again from the start.",
        code="core.bad_cursor",
    )
