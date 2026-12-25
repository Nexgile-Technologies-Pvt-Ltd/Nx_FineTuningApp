"""A team server with made-up people."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from nx_engine.contracts.evaluation import GateStatus
from nx_engine.contracts.registry import GateDecision, GateOverride, Version
from nx_engine.contracts.security import Actor, ActorKind, Person, Right
from nx_engine.core.types import utc_now
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.registry import SAMPLE_PROJECT_ID, sample_new_version
from nx_engine.modules.registry.ports import Clock

from .gate_suite import ANA, LENA, OMAR
from .support import World

FAY = Actor(kind=ActorKind.USER, name="Fay Sample", id="person-fay")
"""She has nothing to do with the version, and may approve."""
BEN = Actor(kind=ActorKind.USER, name="Ben Sample", id="person-ben")
"""He has nothing to do with it either."""
PEOPLE = (ANA, OMAR, LENA, FAY, BEN)


class _Known(Mapping[str, tuple[Person, frozenset[Right]]]):
    """Follows what a test changes in its team."""

    def __init__(self, team: Team) -> None:
        self._team = team

    def __getitem__(self, id: str) -> tuple[Person, frozenset[Right]]:
        rights = self._team.rights[id]
        name = next(it.name for it in PEOPLE if it.id == id)
        mail, is_shared = self._team.mails[id], id in self._team.shared
        return Person(id=id, name=name, email=mail, is_shared=is_shared), rights

    def __iter__(self) -> Iterator[str]:
        return (it.id for it in PEOPLE if it.id in self._team.rights)

    def __len__(self) -> int:
        return len(list(iter(self)))


class Team(World):
    """Everybody may approve, unless a test takes the right away."""

    def __init__(self, path: Path, *, clock: Clock = utc_now) -> None:
        super().__init__(path, is_team=True, clock=clock)
        self.rights = {it.id: frozenset(Right) for it in PEOPLE}
        self.mails = {it.id: f"{it.name.split()[0].lower()}@example.com" for it in PEOPLE}
        self.shared: set[str] = set()
        self.identity = self.security.identity
        self.identity.known = _Known(self)  # type: ignore[assignment]

    @contextmanager
    def acting(self, who: Actor) -> Iterator[None]:
        before, self.identity.acting = self.identity.acting, who
        self.identity.missing = set(Right) - self.rights.get(who.id, frozenset())
        try:
            yield
        finally:
            self.identity.acting, self.identity.missing = before, set()

    def note(self, who: Actor, action: str, type: str, id: str, **details: str) -> None:
        """As the other modules write it."""
        self.security.audit.record(
            action, type, id, details, project_id=SAMPLE_PROJECT_ID, actor=who
        )

    def built(self) -> Version:
        """Ana trained it, Omar changed a row of its dataset, and Lena changed its tests."""
        version = self.service.register(sample_new_version("run-1"))
        result = self.evaluation.set_gate(version.id, GateStatus.PASSED)
        self.evaluation.gates[version.id] = replace(result, test_set_id=CLAIMS_TEST_SET_ID)
        dataset_id = version.datasets[0].dataset_version_id
        self.note(ANA, "training.run_started", "run", "run-1")
        self.note(OMAR, "datasets.row_edited", "dataset_row", "row-7", version_id=dataset_id)
        self.note(LENA, "evaluation.test_set_changed", "test_set", CLAIMS_TEST_SET_ID)
        return version

    def approve(
        self, version: Version, who: Actor, override: GateOverride | None = None
    ) -> GateDecision | None:
        gate = self.service.ask_release(version.id)
        with self.acting(who):
            return self.service.gates.decide(
                gate.id, seen=gate.request.digest, approve=True, reason="Good.", override=override
            )
