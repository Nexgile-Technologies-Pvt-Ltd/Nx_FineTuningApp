"""Divide the rows of a draft and keep that division when rows are added."""

from __future__ import annotations

import random
from collections.abc import Hashable
from dataclasses import dataclass
from itertools import batched
from typing import TYPE_CHECKING

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import DatasetsError, Split
from nx_engine.modules.datasets import overlap, store
from nx_engine.modules.datasets.models import (
    MemberRecord,
    PassageRow,
    RowPassage,
    RowRecord,
    SplitRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.split import Item, Plan, Shares, group, plan

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService


# From this many percentage points on, the user is told why a share is not the chosen one (proposed).
FAR_OFF = 5


class SplitNotPossibleError(DatasetsError):
    """The sources do not allow a fair split."""

    code = "datasets.split_not_possible"


@dataclass(frozen=True, slots=True, kw_only=True)
class SplitResult:
    seed: int
    shares: Shares
    rows: dict[Split, int]
    # How many groups of rows that belong together there were.
    groups: int
    warnings: tuple[str, ...]


def _percent(share: float) -> str:
    return f"{share * 100:.0f}%"


class SplitService:
    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    def settings(self, version_id: str) -> tuple[int, Shares] | None:
        """The seed and the shares that this version was split with."""
        with self._datasets.reading() as session:
            version, _ = self._datasets.find(session, version_id)
            saved = session.get(SplitRecord, version.key)
            if saved is None:
                return None
            return saved.seed, Shares(saved.train, saved.validation, saved.test)

    def split(
        self,
        version_id: str,
        shares: Shares | None = None,
        *,
        seed: int | None = None,
        start_over: bool = False,
        preview: bool = False,
    ) -> SplitResult:
        """Give every row a side.

        Rows that already have one keep it, so that a test row of the last version never
        moves to the training side. `start_over` forgets all sides first.
        """
        saved = self.settings(version_id)
        if shares is None:
            shares = Shares() if saved is None else saved[1]
        if seed is None:
            seed = random.randrange(1_000_000) if saved is None else saved[0]
        with self._datasets.reading() as session:
            version, _ = self._datasets.find_draft(session, version_id)
            changes = version.changes
            made = self._plan(session, version, shares, seed, keep=not start_over)
            self._refuse(session, made)
            warnings = self._warnings(made, shares)
        result = SplitResult(
            seed=seed,
            shares=shares,
            rows=dict(made.rows),
            groups=len(made.groups),
            warnings=warnings,
        )
        if not preview:
            self._save(version_id, changes, made, shares, seed)
        return result

    def _plan(
        self, session: Session, version: VersionRecord, shares: Shares, seed: int, *, keep: bool
    ) -> Plan:
        m, r = MemberRecord, RowRecord
        here = (m.version_key == version.key, m.left_out.is_(None))
        documents: dict[int, dict[Hashable, None]] = {}
        for rev, document_id in session.execute(
            select(RowPassage.rev, PassageRow.document_id)
            .join(PassageRow, PassageRow.key == RowPassage.passage_key)
            .join(m, m.rev == RowPassage.rev)
            .where(*here)
        ):
            documents.setdefault(rev, {})[("document", document_id)] = None
        ids = sorted({tie[1] for ties in documents.values() for tie in ties})  # type: ignore[index]
        clusters: dict[str, str] = {}
        for part in batched(ids, store.BATCH):
            clusters |= self._datasets.curation.get_duplicate_clusters(part)
        allowed = self._datasets.mixes.allowed(session, version.key) is not None
        items = [
            Item(
                key=rev,
                ties=tuple(documents.get(rev, ())),
                category=category,
                side=Split(side) if placed and keep else None,
                made_up=made_up and not allowed,
            )
            for rev, side, placed, category, made_up in session.execute(
                select(m.rev, m.split, m.placed, r.category, r.synthetic)
                .join(r, r.rev == m.rev)
                .where(*here)
                .order_by(m.position)
            )
        ]
        tied: list[tuple[Hashable, Hashable]] = [
            (("document", document), ("cluster", cluster)) for document, cluster in clusters.items()
        ]
        return plan(
            group(items, tied, overlap.near_pairs(session, overlap.rows_of(version.key))),
            shares,
            seed,
        )

    def _refuse(self, session: Session, made: Plan) -> None:
        if not made.sides:
            raise SplitNotPossibleError(
                "This draft has no rows.", next_step="Add rows, then split them."
            )
        if made.too_large is not None:
            found, share = made.too_large
            documents = [t[1] for t in found.ties if isinstance(t, tuple) and t[0] == "document"]
            name = session.scalar(
                select(PassageRow.document_name)
                .where(PassageRow.document_id.in_(documents[: store.BATCH]))
                .limit(1)
            )
            if name is None:
                start = f"{_percent(share)} of the rows ask nearly the same question"
            elif len(documents) == 1:
                start = f"“{name}” gives {_percent(share)} of the rows"
            else:
                start = (
                    f"“{name}” and {len(documents) - 1} documents that belong to it give "
                    f"{_percent(share)} of the rows"
                )
            raise SplitNotPossibleError(
                f"{start}. They have to stay on one side, so a fair split is not possible.",
                next_step="Add documents from other sources, then split again.",
            )
        if made.only_made_up and not made.too_few:
            raise SplitNotPossibleError(
                "Every document has made-up rows, and made-up rows may not be in the test data, so "
                "there is nothing to test with.",
                next_step="Add documents, or take the made-up rows of some documents out. You can "
                "also allow made-up rows in the test data on “Categories”, with a reason.",
            )
        if made.too_few:
            count = "one group" if len(made.groups) == 1 else f"{len(made.groups)} groups"
            raise SplitNotPossibleError(
                f"All rows belong to {count} of documents or questions, which is not enough for "
                "each side of the split.",
                next_step="Add more documents, or set the validation share to 0%.",
            )

    @staticmethod
    def _warnings(made: Plan, shares: Shares) -> tuple[str, ...]:
        total = sum(made.rows.values())
        test = made.rows[Split.TEST] / total
        out = []
        if test * 100 >= shares.test + FAR_OFF:
            out.append(
                f"The test side has {_percent(test)} of the rows instead of {shares.test}%, "
                "because documents stay whole and each category gets a test case where it can. "
                "More documents bring it closer."
            )
        out += [
            f"The category “{category}” has training rows but no test case. Add documents to it."
            for category in made.without_test[:20]
        ]
        if len(made.without_test) > 20:
            out.append(f"{len(made.without_test) - 20} more categories have no test case.")
        return tuple(out)

    def _save(self, version_id: str, changes: int, made: Plan, shares: Shares, seed: int) -> None:
        m = MemberRecord
        sides: dict[Split, list[int]] = {}
        for rev, side in made.sides.items():
            sides.setdefault(side, []).append(rev)
        with self._datasets.session() as session:
            version, dataset = self._datasets.find_draft(session, version_id)
            if version.changes != changes:
                raise DatasetsError(
                    "Rows were added or changed during the split, so nothing was moved.",
                    next_step="Split again.",
                )
            for side, revs in sides.items():
                for part in batched(revs, store.BATCH):
                    session.execute(
                        update(m)
                        .where(m.version_key == version.key, m.rev.in_(part))
                        .values(split=side.value, placed=True)
                        .execution_options(synchronize_session=False)
                    )
            session.merge(
                SplitRecord(
                    version_key=version.key,
                    seed=seed,
                    train=shares.train,
                    validation=shares.validation,
                    test=shares.test,
                    made_at=self._datasets.now(),
                )
            )
            store.touch(session, version.key)
            self._datasets.audit.record(
                "datasets.version_split",
                "dataset_version",
                version_id,
                {
                    "seed": seed,
                    "shares": f"{shares.train}/{shares.validation}/{shares.test}",
                    "train_count": made.rows[Split.TRAIN],
                    "validation_count": made.rows[Split.VALIDATION],
                    "test_count": made.rows[Split.TEST],
                },
                project_id=dataset.project_id,
                session=session,
            )
