"""What the training data of each tuned version looked like, for the sign "unfamiliar" (RTR-14).

The gateway cannot read the training data. So the engine reads it once for each version, and
hands over a profile without words, see ``nx_gateway.familiar``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import timedelta

from nx_gateway.familiar import learn
from nx_gateway.settings import Familiar

from nx_engine.contracts.datasets import Datasets, DatasetsError, Split
from nx_engine.contracts.registry import DatasetRole, RegistryError
from nx_engine.contracts.security import THE_APP
from nx_engine.modules.router.models import TrainingProfileRow
from nx_engine.modules.router.parts import Parts

log = logging.getLogger(__name__)

#: More questions change the profile little, and take time (proposed). They come from the whole
#: training data, not only from its start.
MOST_QUESTIONS = 20_000

#: Data that could not be read may be there later (proposed).
TRY_AGAIN_AFTER = timedelta(hours=1)


@dataclass(frozen=True, slots=True, kw_only=True)
class ProfileState:
    """What the screen shows for one version."""

    version_id: str
    is_ready: bool
    questions: int = 0
    problem: str | None = None
    """Why there is none. Then no question counts as unfamiliar."""


class Profiles:
    def __init__(self, parts: Parts) -> None:
        self._parts = parts
        self._known: dict[str, Familiar | None] = {}

    def of(self, version_id: str) -> Familiar | None:
        if version_id not in self._known:
            with self._parts.read_session() as session:
                row = session.get(TrainingProfileRow, version_id)
            if row is None:
                return None  # Not learned yet, so ask again next time.
            content = row.content
            self._known[version_id] = Familiar.model_validate_json(content) if content else None
        return self._known[version_id]

    def state(self, version_id: str) -> ProfileState:
        with self._parts.read_session() as session:
            row = session.get(TrainingProfileRow, version_id)
        if row is None:
            return ProfileState(version_id=version_id, is_ready=False)
        return ProfileState(
            version_id=version_id,
            is_ready=row.content is not None,
            questions=row.questions,
            problem=row.problem,
        )

    def learn_missing(self, version_ids: Iterable[str]) -> bool:
        """Read the training data of versions that have no profile yet. True: there is a new
        one. This can take some seconds for each version."""
        with self._parts.read_session() as session:
            missing = [
                version_id
                for version_id in sorted(set(version_ids))
                if self._is_missing(session.get(TrainingProfileRow, version_id))
            ]
        for version_id in missing:
            self._learn(version_id)
        return bool(missing)

    def _is_missing(self, row: TrainingProfileRow | None) -> bool:
        if row is None:
            return True
        could_not_read = row.content is None and row.questions == 0
        return could_not_read and self._parts.clock() - row.made_at > TRY_AGAIN_AFTER

    def _learn(self, version_id: str) -> None:
        profile, count, problem = None, 0, None
        try:
            questions = list(self._questions(version_id))
        except (RegistryError, DatasetsError) as error:
            problem = f"The training data cannot be read. {error.detail}"
        else:
            count, profile = len(questions), learn(questions)
            if profile is None:
                problem = (
                    f"The {count:,} questions in the training data are too few, too short, or "
                    "have too many different words for a profile."
                )
        with self._parts.session() as session:
            session.merge(
                TrainingProfileRow(
                    version_id=version_id,
                    made_at=self._parts.clock(),
                    questions=count,
                    content=profile.model_dump_json() if profile is not None else None,
                    problem=problem,
                )
            )
            self._parts.security.audit.record(
                "router.profile_learned",
                "model_version",
                version_id,
                {"questions": count, "is_ready": profile is not None},
                actor=THE_APP,
                session=session,
            )
        self._known[version_id] = profile
        log.info("Learned what the training data of %s looks like", version_id)

    def _questions(self, version_id: str) -> Iterator[str]:
        datasets = self._parts.datasets
        refs = self._parts.registry.get(version_id).datasets
        for ref in refs:
            if ref.role is not DatasetRole.VALIDATION:
                yield from _spread(datasets, ref.dataset_version_id, MOST_QUESTIONS // len(refs))


def _spread(datasets: Datasets, dataset_id: str, most: int) -> Iterator[str]:
    """Every n-th row, so that a dataset in the order of its topics gives all of them."""
    step = max(1, -(-datasets.get_version(dataset_id).row_count // most))
    for number, row in enumerate(datasets.iter_rows(dataset_id, split=Split.TRAIN)):
        if number % step == 0:
            asked = [m.content for m in row.messages if m.role == "user" and m.content]
            if asked:
                yield asked[-1]
