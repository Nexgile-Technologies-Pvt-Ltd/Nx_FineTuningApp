"""`training` asks again at each start whether the teachers may score (REG-4). That must be the
question which somebody answered in `distill`, or they are asked twice. All of it is made up."""

from __future__ import annotations

from typing import Any

from nx_engine.contracts.registry import GateKind
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID, make_model
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.distill.service import service
from nx_engine.modules.training.teachers import may_score

from .conftest import Bench, Make
from .test_on_policy import needs_the_trainer, on_policy, ready
from .test_own_teacher import tuned, with_adapters
from .test_several import TRAVEL, table, two
from .test_vocabulary import give_words

__all__ = ["on_policy", "ready", "table", "two", "with_adapters"]

pytestmark = needs_the_trainer


def a_yes_counts_in_both_places(bench: Bench, body: dict[str, Any], *teachers: str) -> None:
    bench.gates.set_gate(CLAIMS_PROJECT_ID, GateKind.TEACHER, is_on=True, reason="Sample.")
    run = bench.start(body)
    assert run["code"] == "registry.gate_open", run["reason"]
    bench.gates.approve_all()
    bench.post(f"/runs/{run['id']}/go-on", {})
    bench.jobs.run_all()
    question = may_score(
        service().flow.training_spec(bench.row(run["id"])),
        project_id=CLAIMS_PROJECT_ID,
        line_id=CLAIMS_LINE_ID,
        catalogue=bench.catalogue,
        versions=bench.versions,
    )
    assert question is not None
    assert [one.id for one in question.subjects] == list(teachers)
    assert bench.gates.check_gate(question).is_allowed
    assert len(bench.gates.list_gates(project_id=CLAIMS_PROJECT_ID).items) == 1


def test_a_model_of_the_catalogue(ready: Bench, on_policy: Make) -> None:
    a_yes_counts_in_both_places(ready, on_policy(), OPEN_TEACHER_ID)


def test_a_version_of_our_own(ready: Bench, on_policy: Make) -> None:
    """The run file names its base model and its adapter, and a person knows it as one model."""
    version = tuned(ready)
    a_yes_counts_in_both_places(ready, on_policy(teacher_id=version.id), version.id)


def test_two_teachers(two: Bench, table: Make) -> None:
    third = make_model("sample-second-open", name="Sample Second Open 20B", parameters=20 * 10**9)
    two.catalogue.models[third.id] = third
    two.catalogue.put_local_files(third.id, two.catalogue._folders[OPEN_TEACHER_ID])
    for model in (OPEN_TEACHER_ID, OPEN_STUDENT_ID, third.id):
        give_words(two.catalogue, model)
    two.score(third.id, 180)
    body = table(teachers=[{"categories": [TRAVEL], "teacher_id": third.id}], method="on_policy")
    a_yes_counts_in_both_places(two, body, OPEN_TEACHER_ID, third.id)
