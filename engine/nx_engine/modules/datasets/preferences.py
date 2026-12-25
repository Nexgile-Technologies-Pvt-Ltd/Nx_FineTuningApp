"""What preference rows need besides the check of their answers (DAT-2).

* A pair whose answers say the same is left out when it comes in, without a model.
* The same question can have only a few pairs in a version. The others are left out.
* What reviewers changed gives pairs too: the edited answer is better than the original.
* The report says what the pairs of a version can teach, and what is wrong with them.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, replace
from itertools import batched, groupby
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import (
    CheckResult,
    DatasetsError,
    DatasetVersion,
    Mistake,
    NewRow,
    Preference,
    PreferenceReport,
    ReviewState,
    RowKind,
    RowOrigin,
    RowPurpose,
    Split,
    VersionNotFoundError,
    VersionNotReadyError,
    VersionState,
)
from nx_engine.modules.datasets import store
from nx_engine.modules.datasets.answers import text_of, why_same
from nx_engine.modules.datasets.codec import decode
from nx_engine.modules.datasets.models import (
    MemberRecord,
    PreferenceRecord,
    ReviewRecord,
    RowRecord,
    RubricRecord,
    SupportRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.preference_report import Pair, make_report
from nx_engine.modules.datasets.support import NOT_BETTER
from nx_engine.modules.datasets.worse import MOST_PER_PROMPT, pair_of

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

OVER_LIMIT = "prompt_limit"


@dataclass(frozen=True, slots=True, kw_only=True)
class EditPairs:
    """What the edits of reviewers gave."""

    added: int
    # Edits that changed the question, or that are pairs in this draft already.
    other_question: int
    already_there: int


class NoEditsError(DatasetsError):
    code = "datasets.no_edits"


class Preferences:
    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets
        # The reports of versions, with the `changes` they were made at.
        self._known: dict[int, tuple[int, PreferenceReport]] = {}

    # When rows come in

    def leave_out_same(
        self, session: Session, version_key: int, written: Iterable[tuple[int, NewRow]]
    ) -> None:
        """Leave out the pairs whose answers say the same. `written` has the `rev` of each row."""
        m = MemberRecord
        for rev, row in written:
            if row.kind is not RowKind.PREFERENCE:
                continue
            reason = why_same(text_of(row.chosen), text_of(row.rejected))
            if reason is None:
                continue
            record = SupportRecord(
                rev=rev,
                result=CheckResult.FAILED.value,
                reason=reason,
                findings="[]",
                checked_at=self._datasets.now(),
            )
            session.add(record)
            session.flush()
            session.execute(
                update(m)
                .where(m.version_key == version_key, m.rev == rev)
                .values(check=CheckResult.FAILED.value, support_key=record.key, left_out=NOT_BETTER)
                .execution_options(synchronize_session=False)
            )

    def apply_limit(self, version_id: str) -> None:
        """Leave out the pairs of a prompt that has more than `MOST_PER_PROMPT` of them.

        The first ones stay. When one of them goes away, the next one comes back. A pair that a
        person put back stays in any case.
        """
        m, p = MemberRecord, PreferenceRecord
        with self._datasets.reading() as session:
            key = self._datasets.find(session, version_id)[0].key
            mine = (m.version_key == key, or_(m.left_out.is_(None), m.left_out == OVER_LIMIT))
            crowded = (
                select(p.prompt_key)
                .join(m, m.rev == p.rev)
                .where(*mine)
                .group_by(p.prompt_key)
                .having(or_(func.count() > MOST_PER_PROMPT, func.count(m.left_out) > 0))
            )
            found = session.execute(
                select(p.prompt_key, m.position, m.left_out, m.kept)
                .join(m, m.rev == p.rev)
                .where(*mine, p.prompt_key.in_(crowded))
                .order_by(p.prompt_key, m.kept.desc(), m.position)
            ).all()
        out, back = [], []
        for _, group in groupby(found, key=lambda f: f.prompt_key):
            for place, pair in enumerate(group):
                stays = pair.kept or place < MOST_PER_PROMPT
                if stays and pair.left_out is not None:
                    back.append(pair.position)
                elif not stays and pair.left_out is None:
                    out.append(pair.position)
        if not out and not back:
            return
        with self._datasets.session() as session:
            version, dataset = self._datasets.find(session, version_id)
            if version.state != VersionState.DRAFT:
                return
            for positions, was, reason in ((out, None, OVER_LIMIT), (back, OVER_LIMIT, None)):
                for part in batched(positions, store.BATCH):
                    session.execute(
                        update(m)
                        .where(
                            m.version_key == key,
                            m.position.in_(part),
                            m.left_out.is_(None) if was is None else m.left_out == was,
                        )
                        .values(left_out=reason)
                        .execution_options(synchronize_session=False)
                    )
            store.touch(session, version.key)
            self._datasets.audit.record(
                "datasets.pairs_limited",
                "dataset_version",
                version_id,
                {"left_out": len(out), "put_back": len(back), "limit": MOST_PER_PROMPT},
                project_id=dataset.project_id,
                session=session,
            )

    # From the edits of reviewers

    def add_edits(self, version_id: str, source_version_id: str | None = None) -> EditPairs:
        """Turn each answer that a reviewer edited into a pair with the original.

        The reason is what the reviewer said: the points of the rubric that were not met, and
        the comment. Only the training side counts, as for worse answers.
        """
        target = self._datasets.draft(version_id)
        hidden = self._datasets.hidden_rows()
        pairs: list[tuple[NewRow, Any]] = []
        other_question = already = 0
        m, d = MemberRecord, ReviewRecord
        with self._datasets.reading() as session:
            source, dataset = self._datasets.find(session, source_version_id or version_id)
            if dataset.project_id != target.project_id:
                raise VersionNotFoundError(
                    "This dataset version belongs to another project.",
                    next_step="Choose a version of this project.",
                )
            there = self._answers(session, self._datasets.find(session, version_id)[0])
            found = session.execute(
                store.member_query()
                .join(d, d.key == m.review_key)
                .add_columns(
                    d.rev.label("original"), d.points, d.comment, d.decided_by, d.rubric_key
                )
                .where(
                    m.version_key == source.key,
                    m.left_out.is_(None),
                    m.split == Split.TRAIN.value,
                    RowRecord.kind == RowKind.CHAT.value,
                    RowRecord.purpose == RowPurpose.ANSWER.value,
                    d.new_rev == m.rev,
                )
                .order_by(m.position)
            ).all()
            edited = [f for f in found if f.row_id not in hidden]
            for part in batched(edited, store.BATCH):
                rows = store.load(session, part)
                originals = {
                    r.rev: r
                    for r in session.scalars(
                        select(RowRecord).where(RowRecord.rev.in_([f.original for f in part]))
                    )
                }
                for f, row in zip(part, rows, strict=True):
                    before = originals[f.original]
                    old = decode(before.messages)
                    if len(old) < 2 or old[:-1] != row.messages[:-1]:
                        other_question += 1
                        continue
                    if (store.prompt_key(old[:-1]), old[-1:]) in there:
                        already += 1
                        continue
                    pair = replace(
                        pair_of(row, store.teacher_of_key(session, before.teacher_key)),
                        # The person who edited the answer is its writer now.
                        written_by=f.decided_by,
                        rejected=(replace(old[-1], learn=True),),
                    )
                    pairs.append((self._with_reason(session, pair, f), f))
        if not found:
            raise NoEditsError(
                "No reviewer has edited an answer on the training side of this version.",
                next_step="Review some rows first, or let a model write worse answers.",
            )
        if pairs:
            with self._datasets.session() as session:
                version, dataset = self._datasets.find_draft(session, version_id)
                for pair, f in pairs:
                    self._datasets.append(
                        session,
                        version.key,
                        [pair],
                        import_key=f.import_key,
                        written_at=f.written_at,
                    )
                self._datasets.audit.record(
                    "datasets.rows_added",
                    "dataset_version",
                    version_id,
                    {"row_count": len(pairs), "from": "edits", "source": source_version_id},
                    project_id=dataset.project_id,
                    session=session,
                )
            self._datasets.after_change(version_id)
        return EditPairs(added=len(pairs), other_question=other_question, already_there=already)

    @staticmethod
    def _answers(session: Session, version: VersionRecord) -> set[tuple[bytes, Any]]:
        """Each prompt with its worse answer, for the pairs that a version has already."""
        m, r, p = MemberRecord, RowRecord, PreferenceRecord
        return {
            (key, decode(rejected))
            for key, rejected in session.execute(
                select(p.prompt_key, r.rejected)
                .join(m, m.rev == p.rev)
                .join(r, r.rev == p.rev)
                .where(m.version_key == version.key)
            )
        }

    @staticmethod
    def _with_reason(session: Session, pair: NewRow, decision: Any) -> NewRow:
        rubric = json.loads(session.get_one(RubricRecord, decision.rubric_key).points)
        said = [f"“{rubric[number - 1]}” was not met." for number in json.loads(decision.points)]
        if decision.comment:
            said.append(decision.comment)
        reason = " ".join(said) or "The reviewer changed the answer and gave no reason."
        return replace(
            pair,
            preference=replace(
                pair.preference or Preference(), reason=f"{decision.decided_by}: {reason}"
            ),
        )

    # The report

    def report(self, version_id: str) -> PreferenceReport:
        with self._datasets.reading() as session:
            version, _ = self._datasets.find(session, version_id)
            known = self._known.get(version.key)
            if known is not None and known[0] == version.changes:
                return known[1]
            report = self._count(session, version)
        while len(self._known) >= 100:
            self._known.pop(next(iter(self._known)), None)
        self._known[version.key] = version.changes, report
        return report

    def _count(self, session: Session, version: VersionRecord) -> PreferenceReport:
        m, r, p, c = MemberRecord, RowRecord, PreferenceRecord, SupportRecord
        rows = session.execute(
            select(
                m.split,
                m.kept,
                m.review,
                r.chosen,
                r.rejected,
                r.origin,
                r.written_by,
                p.reason,
                p.mistake,
                or_(p.harmful, c.harmful).label("harmful"),
                c.judge_key,
            )
            .join(r, r.rev == m.rev)
            .outerjoin(p, p.rev == m.rev)
            .outerjoin(c, c.key == m.support_key)
            .where(
                m.version_key == version.key,
                m.left_out.is_(None),
                r.kind == RowKind.PREFERENCE.value,
            )
            .execution_options(yield_per=store.BATCH)
        )
        over_limit = session.scalar(
            select(func.count()).where(m.version_key == version.key, m.left_out == OVER_LIMIT)
        )
        return make_report(
            version.id,
            (
                Pair(
                    better=text_of(decode(row.chosen)),
                    worse=text_of(decode(row.rejected)),
                    split=Split(row.split),
                    written_by=RowOrigin.PERSON if row.written_by else RowOrigin(row.origin),
                    reason=row.reason,
                    mistake=None if row.mistake is None else Mistake(row.mistake),
                    harmful=bool(row.harmful),
                    judged=row.judge_key is not None
                    or row.kept
                    or row.written_by is not None
                    or row.review != ReviewState.UNREVIEWED.value,
                )
                for row in rows
            ),
            over_limit=over_limit or 0,
        )

    def require_enough(self, version: DatasetVersion) -> None:
        """Refuse a version that has only pairs, when these cannot teach anything.

        A version that also has chat rows can still be used for those.
        """
        if version.kinds != (RowKind.PREFERENCE,):
            return
        report = self.report(version.id)
        if report.problem is not None:
            raise VersionNotReadyError(
                f"“{version.dataset_name}”, version {version.number}: {report.problem}",
                next_step=report.next_step or "",
            )
