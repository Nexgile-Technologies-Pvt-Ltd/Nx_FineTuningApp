"""Which expert gets which row (DAT-16)."""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from itertools import batched
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.security import Person
from nx_engine.modules.datasets import store
from nx_engine.modules.datasets.models import RowRecord, SharedTaskRecord
from nx_engine.modules.datasets.shared_plan import SharedPlan, TaskState
from nx_engine.modules.datasets.sources_of import documents_of

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService


class Giving:
    """Chooses people for rows."""

    def __init__(
        self,
        datasets: DatasetsService,
        session: Session,
        plan: SharedPlan,
        people: Mapping[str, Person],
    ) -> None:
        self._datasets = datasets
        self._session = session
        self._plan = plan
        self.people = people
        t = SharedTaskRecord
        self._load: Counter[str] = Counter(
            {
                person or "": count
                for person, count in session.execute(
                    select(t.person_id, func.count())
                    .where(t.state == TaskState.OPEN.value, t.person_id.in_(people))
                    .group_by(t.person_id)
                )
            }
        )

    def authors(self, revs: Iterable[int]) -> dict[int, frozenset[str]]:
        """The names of everybody who wrote a row, at any time, or a document that it cites."""
        out: dict[int, set[str]] = {rev: set() for rev in revs}
        r = RowRecord
        documents: dict[int, tuple[str, ...]] = {}
        for part in batched(out, store.BATCH):
            row_keys: defaultdict[int, list[int]] = defaultdict(list)
            for rev, row_key in self._session.execute(
                select(r.rev, r.row_key).where(r.rev.in_(part))
            ):
                row_keys[row_key].append(rev)
            for row_key, name in self._session.execute(
                select(r.row_key, r.written_by)
                .where(r.row_key.in_(row_keys), r.written_by.is_not(None))
                .distinct()
            ):
                for rev in row_keys[row_key]:
                    out[rev] |= names_in(name or "")
            documents |= store.documents(self._session, part)
        known = documents_of(self._datasets.sources, (d for ids in documents.values() for d in ids))
        for rev, ids in documents.items():
            for document_id in ids:
                document = known.get(document_id)
                if document is not None and document.author:
                    out[rev] |= names_in(document.author)
        return {rev: frozenset(names) for rev, names in out.items()}

    def may_judge(self, person_id: str, authors: Collection[str]) -> bool:
        person = self.people.get(person_id)
        if person is None:
            return False
        return not {person.name.casefold(), (person.email or person.name).casefold()} & {*authors}

    def choose(
        self,
        experts: Sequence[str],
        authors: Collection[str],
        count: int,
        seed: str,
        *,
        judged: Collection[str] = (),
    ) -> list[str] | None:
        """The experts with the fewest open tasks, or None when too few may judge this row.

        One person who can decide is always left over. `judged` already have or had this row.
        """
        able = [p for p in experts if self.may_judge(p, authors)]
        deciders = [
            d for d in self._plan.deciders if d not in judged and self.may_judge(d, authors)
        ]
        if not deciders:
            return None
        if not set(deciders) - set(able):
            # All of them are experts too, so the busiest one stays free for this row.
            able.remove(max(deciders, key=lambda d: (self._load[d], d)))
        if len(able) < count:
            return None

        def turn(person_id: str) -> tuple[int, bytes]:
            mixed = hashlib.sha256(f"{seed} {person_id}".encode()).digest()
            return self._load[person_id], mixed

        chosen = sorted(able, key=turn)[:count]
        self._load.update(chosen)
        return chosen

    def task(self, item_key: int, person_id: str | None, now: datetime) -> SharedTaskRecord:
        return SharedTaskRecord(
            item_key=item_key,
            person_id=person_id,
            person_name=None if person_id is None else self.people[person_id].name,
            state=TaskState.OPEN.value,
            assigned_at=now,
            due_at=now + timedelta(days=self._plan.days),
            answer=None,
            points=None,
            comment=None,
            seconds=None,
            answered_at=None,
        )


def names_in(text: str) -> set[str]:
    """Every way to read the name in a file: “Kim Sample; Ada Sample” or “Sample, Kim”."""
    whole = text.strip().casefold()
    out = {whole}
    for part in re.split(r";|\band\b|&|/", whole):
        words = [word.strip() for word in part.split(",")]
        out |= {part.strip(), *words, " ".join(reversed(words))}
    return out - {""}
