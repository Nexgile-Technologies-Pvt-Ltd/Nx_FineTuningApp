"""Who can ask a model, and may they see what it learned from (DAT-12)?"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from nx_engine.contracts import datasets as data
from nx_engine.contracts.datasets import AudienceCheck, AudienceGap, Party, PartyKind
from nx_engine.contracts.evaluation import GateStatus
from nx_engine.contracts.registry import (
    DatasetRef,
    GateEvidence,
    TeacherRef,
    Version,
    VersionStatus,
)
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.registry import SAMPLE_LINE_ID, sample_digest, sample_new_version

from .support import World

LETTER = "Letter of Anna Sample.pdf"
PERSON = Party(kind=PartyKind.PERSON, name="Bo Sample", login="bo@example.com")
GROUP = Party(kind=PartyKind.GROUP, name="Sales", login="sales")
PROJECT = Party(kind=PartyKind.PROJECT, name="The people of this project")


class Documents(FakeDatasets):
    """Who may not see what, for each dataset version by ID."""

    def __init__(self) -> None:
        super().__init__()
        self.gaps: dict[str, Sequence[AudienceGap]] = {}
        self.gone: set[str] = set()
        self.asked: list[tuple[str, str]] = []
        self.who: Sequence[Party] = (PROJECT,)

    def check_audience(self, version_id: str, line_id: str) -> AudienceCheck:
        self.asked.append((version_id, line_id))
        if version_id in self.gone:
            raise data.VersionNotFoundError("It was deleted.", next_step="Choose another one.")
        gaps = tuple(self.gaps.get(version_id, ()))
        reasons = tuple(f"{it.party.name}: {it.documents}" for it in gaps if not it.override_id)
        return AudienceCheck(
            version_id=version_id,
            line_id=line_id,
            allowed=not reasons,
            reasons=reasons,
            callers=tuple(self.who),
            is_stated=True,
            gaps=gaps,
        )


def gap(party: Party, count: int = 2, override: str | None = None) -> AudienceGap:
    return AudienceGap(party=party, documents=(LETTER,), document_count=count, override_id=override)


@pytest.fixture
def documents() -> Documents:
    return Documents()


@pytest.fixture
def world(tmp_path: Path, documents: Documents) -> World:
    return World(tmp_path / "audience.db", datasets=documents)


def add(world: World, run_id: str, *datasets: str, parent: str | None = None) -> Version:
    refs = tuple(DatasetRef(dataset_version_id=it, digest=sample_digest(it)) for it in datasets)
    return world.service.register(
        replace(sample_new_version(run_id), datasets=refs, parent_version_id=parent)
    )


def shown(world: World, version: Version) -> Mapping[str | None, GateEvidence]:
    world.evaluation.set_gate(version.id, GateStatus.PASSED)
    evidence = world.service.ask_release(version.id).request.evidence
    return {it.screen_path: it for it in evidence if it.label == "Who can ask it"}


@pytest.mark.parametrize(
    ("party", "count", "says"),
    [
        (PERSON, 2, "Somebody who can ask the model may not see 2 of the documents that"),
        (GROUP, 1, "The people in “Sales” can ask the model, and not all of them may see 1 of the"),
        (Party(kind=PartyKind.COMPANY, name="The company"), 1200, "at the company can ask"),
        (Party(kind=PartyKind.ANYONE, name="Everybody"), 0, "some rows name no document"),
    ],
)
def test_the_reason_names_no_document_and_no_person(
    world: World, documents: Documents, party: Party, count: int, says: str
) -> None:
    version = add(world, "run-1", "d1")
    documents.gaps["d1"] = [gap(party, count)]
    [reason] = world.service.check_audience(version.id).reasons
    assert says in reason
    assert LETTER not in reason and PERSON.name not in reason
    assert reason in world.service.can_serve(version.id).reasons


def test_every_dataset_counts_also_the_ones_of_the_version_before(
    world: World, documents: Documents
) -> None:
    first = add(world, "run-1", "d1")
    second = add(world, "run-2", "d2", "d3", parent=first.id)
    documents.gaps["d1"] = [gap(GROUP)]
    assert not world.service.check_audience(second.id).allowed
    assert documents.asked == [(it, SAMPLE_LINE_ID) for it in ("d2", "d3", "d1")]
    documents.gaps = {"d2": [gap(GROUP)], "d3": [gap(GROUP)]}
    assert len(world.service.check_audience(second.id).reasons) == 1, "the same sentence once"


def test_what_a_teacher_of_our_own_learned_counts_too(world: World, documents: Documents) -> None:
    oldest = add(world, "run-1", "d1")
    teacher = add(world, "run-2", "d2", parent=oldest.id)
    provider = TeacherRef(model_id="sample/large", name="A model of a provider")
    ours = TeacherRef(model_id=teacher.id, name="Our own teacher")
    student = world.service.register(
        replace(
            sample_new_version("run-3"),
            datasets=(DatasetRef(dataset_version_id="d3", digest=sample_digest("d3")),),
            teachers=(provider, ours),
        )
    )
    documents.gaps["d1"] = [gap(GROUP)]
    assert not world.service.check_audience(student.id).allowed
    assert documents.asked == [(it, SAMPLE_LINE_ID) for it in ("d3", "d2", "d1")]
    assert shown(world, student)["/datasets/versions/d1"].is_ok is False


def test_what_a_person_allowed_is_shown_before_the_release(
    world: World, documents: Documents
) -> None:
    version = add(world, "run-1", "d1", "d2", "d3")
    documents.who = (GROUP, PERSON)
    documents.gaps = {"d1": [gap(GROUP, override="o1")], "d2": [gap(GROUP)]}
    rows = shown(world, version)
    assert rows["/datasets/versions/d1"].is_ok
    assert rows["/datasets/versions/d1"].value.endswith("A person allowed that with a reason.")
    assert rows["/datasets/versions/d2"].is_ok is False
    assert rows["/datasets/versions/d3"].value.startswith("Sales, 1 person. They may see all")
    assert LETTER not in str(rows) and PERSON.name not in str(rows)
    documents.gaps["d2"] = [gap(GROUP, override="o1")]
    assert world.service.check_audience(version.id).allowed


def test_a_release_alone_does_not_open_it(world: World, documents: Documents) -> None:
    version = add(world, "run-1", "d1")
    documents.gaps["d1"] = [gap(GROUP)]
    world.allow(version.id)
    check = world.service.can_serve(version.id)
    assert not check.allowed
    assert check.next_step is not None and "audience" in check.next_step
    documents.gaps["d1"] = [gap(GROUP, override="o1")]
    assert world.service.can_serve(version.id).allowed
    world.service.set_status(version.id, VersionStatus.LIVE, reason="It is good.")


def test_a_dataset_that_is_gone_is_said_and_stops_nothing(
    world: World, documents: Documents
) -> None:
    version = add(world, "run-1", "d1")
    documents.gone.add("d1")
    [row] = shown(world, version).values()
    assert row.is_ok is False and "nobody can check who may see" in row.value
    assert world.service.check_audience(version.id).allowed
