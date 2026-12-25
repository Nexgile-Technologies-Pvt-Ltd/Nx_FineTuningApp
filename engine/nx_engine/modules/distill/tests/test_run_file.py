"""The run file of a distillation, and the stand-in for other modules."""

from __future__ import annotations

import pytest
import yaml

from nx_engine.contracts.distill import (
    BudgetChoice,
    Distill,
    DistillError,
    DistilRunNotFoundError,
    DistilState,
    DistilStep,
    is_distil_file,
    load_distil_file,
)
from nx_engine.contracts.training import DatasetRef, RunFileError, dump_run_file, load_run_file
from nx_engine.fakes.distill import FakeDistill, sample_distil_spec
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID


def test_the_file_describes_the_whole_run() -> None:
    spec = sample_distil_spec(answers_per_prompt=2, temperature=0.7)
    text = spec.dump()
    raw = yaml.safe_load(text)
    assert raw["schema"] == "nx.run/v1"
    assert raw["distillation"]["teacher"]["id"] == "sample-open-teacher"
    assert raw["distillation"]["prompts"]["use"] == 400
    assert raw["distillation"]["budget"] == {"amount": "25.00", "currency": "USD"}
    assert raw["base_model"]["id"] == "sample-open-student"
    assert raw["stages"][0]["dataset"] is None, "the teacher has not answered yet"

    again = load_distil_file(text)
    assert again == spec
    assert (again.dump(), again.digest) == (text, spec.digest)


def test_a_file_can_be_told_from_a_tuning_run() -> None:
    spec = sample_distil_spec()
    assert is_distil_file(spec.dump())
    with_rows = spec.with_dataset(DatasetRef(version_id="sample-version", digest="d" * 64))
    text = dump_run_file(with_rows)
    assert not is_distil_file(text), "it has its dataset, so `training` can start it"
    assert load_run_file(text) == with_rows
    assert not is_distil_file("a: [this is no YAML")
    assert not is_distil_file("just a text")


def test_with_the_answers_it_becomes_an_ordinary_run() -> None:
    spec = sample_distil_spec()
    run = spec.with_dataset(DatasetRef(version_id="sample-version", digest="d" * 64))
    assert run.stages[0].dataset.version_id == "sample-version"
    assert run.base_model == spec.run.base_model
    assert run.stages[0].settings == spec.run.stages[0].settings


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"method": "sample_method"}, "distillation.method"),
        ({"teacher": {"commit": "a" * 40}}, "distillation.teacher.id"),
        ({"budget": {"amount": "-1", "currency": "USD"}}, "distillation.budget.amount"),
        ({"answers_per_prompt": 9}, "distillation.answers_per_prompt"),
        ({"answers_per_prompt": 4, "temperature": 0}, "distillation"),
        ({"teachers": 2}, "distillation.teachers"),
    ],
)
def test_a_wrong_file_names_the_field(change: dict[str, object], field: str) -> None:
    raw = yaml.safe_load(sample_distil_spec().dump())
    raw["distillation"] |= change
    with pytest.raises(RunFileError) as error:
        load_distil_file(yaml.safe_dump(raw))
    assert field in [problem.field for problem in error.value.problems]


def test_a_budget_keeps_every_cent() -> None:
    assert BudgetChoice(amount="0.10", currency="USD").money.micros == 100_000


def test_the_stand_in_keeps_the_contract() -> None:
    fake: Distill = FakeDistill()
    run = fake.launch(sample_distil_spec(), project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    assert (run.state, run.step, run.sample) == (DistilState.RUNNING, DistilStep.TEST, True)
    assert fake.get_run(run.id) == run
    assert list(fake.list_runs(CLAIMS_LINE_ID)) == [run]
    assert fake.cancel(run.id).state is DistilState.CANCELLED
    with pytest.raises(DistillError, match="already ended"):
        fake.cancel(run.id)
    with pytest.raises(DistilRunNotFoundError):
        fake.get_run("01900000-0000-7000-8000-00000000ffff")
