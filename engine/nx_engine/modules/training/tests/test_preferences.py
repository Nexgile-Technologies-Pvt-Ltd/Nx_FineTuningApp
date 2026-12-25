"""Preference tuning: the look at the pairs, and a run that goes on from an earlier adapter."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from nx_engine.contracts.datasets import Message, NewRow, RowKind, RowOrigin, Split
from nx_engine.contracts.training import (
    Adapter,
    AdapterFormat,
    AdapterResult,
    BaseModelRef,
    Method,
    RunInputs,
    StartFrom,
    Target,
    TargetKind,
    TrainingError,
    load_run_file,
)
from nx_engine.fakes.datasets import PREFERENCE_VERSION_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.training import sample_spec

from ..locks import LOCKED, digest_of
from ..pairs import look_at, warnings_of
from ..rules import Begin, DataShape, ModelShape
from ..service import service
from ..starts import StartAdapter, check_start
from .conftest import Lab
from .test_rules import advise, data
from .worker_compute import TINY_ID

Make = Callable[..., dict[str, Any]]


def answer(text: str) -> Message:
    return Message(role="assistant", content=text)


def pair(chosen: str, rejected: str, number: int = 0) -> NewRow:
    return NewRow(
        kind=RowKind.PREFERENCE,
        messages=(Message(role="user", content=f"Sample question {number}?"),),
        chosen=(answer(chosen),),
        rejected=(answer(rejected),),
        origin=RowOrigin.TEACHER,
        split=Split.TRAIN,
    )


def version_of(lab: Lab, rows: list[NewRow]) -> str:
    draft = lab.datasets.create_draft(project_id=CLAIMS_PROJECT_ID, name="Sample pairs")
    lab.datasets.add_rows(draft.id, rows)
    return lab.datasets.freeze(draft.id).id


# The look at the pairs


@pytest.mark.parametrize(
    ("chosen", "rejected", "alike"),
    [
        ("The limit is 30 days.", "The limit is 40 days.", False),
        ("Fill in the form, then sign it.", "Fill in the form.", False),  # a missing step
        ("Pay first, then sign.", "Sign first, then pay.", False),
        ("The limit is 30 days.", "- the LIMIT is\n- 30 days", True),
        ("It is 30 days. It is 30 days.", "It is 30 days.", True),
        ("Der Betrag ist 5 €.", "**Der Betrag ist 5.**", True),
    ],
)
def test_answers_that_differ_only_in_layout_or_length(
    lab: Lab, chosen: str, rejected: str, alike: bool
) -> None:
    version = version_of(lab, [pair(chosen, rejected)])
    assert look_at(lab.datasets.iter_rows(version)).alike == alike


def dpo(version_id: str, **settings: Any) -> dict[str, Any]:
    return {"method": "dpo", "dataset_version_id": version_id} | (
        {"settings": settings} if settings else {}
    )


@pytest.mark.parametrize(
    ("rows", "code"),
    [
        ([pair(f"Right {n}.", f"Wrong {n}.", n) for n in range(9)], "training.too_few_pairs"),
        (
            [pair(f"Right {n}.", f"right - {n}", n) for n in range(30)]
            + [pair(f"Right {n}.", f"Wrong {n}.", n) for n in range(29)],
            "training.pairs_alike",
        ),
    ],
)
def test_pairs_that_cannot_teach_stop_the_start(
    lab: Lab, choices: Make, rows: list[NewRow], code: str
) -> None:
    version = version_of(lab, rows)
    body = choices(TINY_ID)
    good = lab.post("/plan", body | {"stages": [*body["stages"], dpo(PREFERENCE_VERSION_ID)]})
    body["stages"].append(dpo(version))
    candidate = lab.post("/plan", body)["candidates"][0]
    assert not candidate["can_start"]
    assert [problem["code"] for problem in candidate["problems"]] == [code]
    # A program that sends a run file cannot pass it by.
    digest = lab.datasets.get_version(version).digest
    old = lab.datasets.get_version(PREFERENCE_VERSION_ID)
    file = good["candidates"][0]["run_file"]
    file = file.replace(old.id, version).replace(str(old.digest), str(digest))
    new = {"project_id": CLAIMS_PROJECT_ID, "line_id": CLAIMS_LINE_ID, "run_file": file}
    assert lab.client.post(f"{lab.api}/runs/from-file", json=new).json()["code"] == code


def test_longer_answers_and_some_alike_pairs_are_only_a_warning(lab: Lab, choices: Make) -> None:
    rows = [pair(f"Right {n}, and a few more words.", f"Wrong {n}.", n) for n in range(12)]
    version = version_of(lab, [*rows, pair("Same.", "same", 99)])
    body = choices(TINY_ID)
    body["stages"].append(dpo(version))
    plan = lab.post("/plan", body)
    assert plan["can_start"]
    [alike] = [text for text in plan["warnings"] if "In 1 of 13 pairs" in text]
    [longer] = [text for text in plan["warnings"] if "longer than the worse ones" in text]
    assert "Sample pairs" in alike
    assert "Sample pairs" in longer
    assert warnings_of("x", look_at([])) == []


# The recommendation


def shape(rows: int, kind: RowKind = RowKind.PREFERENCE) -> DataShape:
    return data(rows, 300, (kind,))


def test_preferences_alone_are_enough_with_an_adapter() -> None:
    model = ModelShape("Sample model", 4_000_000_000, 32_768, 8_000_000_000)
    begin = Begin("Sample run", Adapter(rank=32, alpha=32))
    advice = advise(None, shape(100), [model], gpu_bytes=24_000_000_000, begin=begin)
    assert advice.missing is None
    assert [method.method for method in advice.methods] == [Method.DPO]
    assert "“Sample run”" in advice.methods[0].why
    fields = {one.field: one.value for one in advice.settings}
    assert fields["stages[0].settings.beta"] == 0.1
    assert fields["stages[0].settings.learning_rate"] == 5e-6
    assert fields["stages[0].settings.batch_size"] == 2
    assert not any(name.startswith(("stages[1]", "adapter")) for name in fields)
    [settings] = advice.stages
    assert (settings.beta, settings.epochs, settings.warmup_ratio) == (0.1, 1, 0.1)
    assert advice.adapter == begin.adapter
    assert any("stay as they are" in note for note in advice.notes)
    # Without an adapter, conversations come first.
    missing = advise(None, shape(100), [model], gpu_bytes=None).missing
    assert missing
    assert missing.code == "training.no_dataset"


@pytest.mark.parametrize(
    ("pairs", "code"),
    [
        (shape(9), "training.too_few_pairs"),
        (shape(100, RowKind.CHAT), "training.no_pairs"),
    ],
)
def test_what_is_missing_for_preferences(pairs: DataShape, code: str) -> None:
    for chat in (None, shape(100, RowKind.CHAT)):
        advice = advise(chat, pairs, [], gpu_bytes=None, begin=Begin("Run", Adapter()))
        assert advice.missing
        assert advice.missing.code == code
        assert Method.DPO not in [method.method for method in advice.methods]


# Going on from an earlier run


@pytest.fixture
def first(lab: Lab, choices: Make) -> dict[str, Any]:
    """A finished run with an adapter of rank 8."""
    body = choices(TINY_ID, adapter={"rank": 8})
    digests = [one["digest"] for one in lab.post("/plan", body)["candidates"]]
    [run] = lab.post("/launches", {"choices": body, "confirmed": digests}, status=201)["runs"]
    ended = lab.wait(run["id"])
    assert ended["has_adapter"]
    return ended


def options_after(lab: Lab, run_id: str) -> Any:
    return lab.get(
        "/options", project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID, start_run_id=run_id
    )


def next_choices(lab: Lab, choices: Make, first: dict[str, Any], **changes: Any) -> dict[str, Any]:
    begin = options_after(lab, first["id"])["begin"]
    start = {"run_id": begin["run_id"], "adapter_digest": begin["adapter_digest"]}
    stages = [dpo(PREFERENCE_VERSION_ID)]
    return choices(TINY_ID, start_from=start, stages=stages) | changes


def test_the_launch_screen_offers_what_fits_the_adapter(lab: Lab, first: dict[str, Any]) -> None:
    options = options_after(lab, first["id"])
    assert options["suggested"] == [TINY_ID]
    assert options["begin"]["run_name"] == first["name"]
    assert options["begin"]["adapter"]["rank"] == 8
    advice = options["recommendation"]
    assert [method["method"] for method in advice["methods"]] == ["dpo"]
    assert advice["methods"][0]["dataset_version_id"] == PREFERENCE_VERSION_ID
    wish = {
        "project_id": CLAIMS_PROJECT_ID,
        "line_id": CLAIMS_LINE_ID,
        "preference_version_id": PREFERENCE_VERSION_ID,
        "model_ids": [TINY_ID],
        "start_from": {
            "run_id": first["id"],
            "adapter_digest": options["begin"]["adapter_digest"],
        },
    }
    assert lab.post("/recommendation", wish) == advice


def test_a_run_goes_on_from_the_chosen_adapter(
    lab: Lab, choices: Make, first: dict[str, Any]
) -> None:
    body = next_choices(lab, choices, first)
    plan = lab.post("/plan", body)
    [candidate] = plan["candidates"]
    assert candidate["can_start"], candidate["problems"]
    spec = load_run_file(candidate["run_file"])
    assert spec.start_from == StartFrom(**body["start_from"])
    assert (spec.adapter.rank, spec.adapter.alpha) == (8, 16), "those of the adapter"
    assert spec.stages[0].settings.beta == 0.1

    launch = {"choices": body, "confirmed": [candidate["digest"]]}
    run = lab.wait(lab.post("/launches", launch, status=201)["runs"][0]["id"])
    assert run["state"] == "succeeded", run
    assert run["start_from_run_id"] == first["id"]
    folder = service().folder(run["id"])
    inputs = RunInputs.model_validate_json(folder.inputs.read_bytes())
    assert inputs.start_adapter == "start"
    weights = folder.path / "start" / "adapter_model.safetensors"
    files = service().files_of_project(CLAIMS_PROJECT_ID)
    assert digest_of(files, weights) == body["start_from"]["adapter_digest"]
    # The same file again starts from the same adapter.
    again = lab.wait(lab.post(f"/runs/{run['id']}/repeat", status=201)["id"])
    assert again["start_from_run_id"] == first["id"]


def test_an_adapter_that_does_not_fit_is_refused(
    lab: Lab, choices: Make, first: dict[str, Any]
) -> None:
    from nx_engine.fakes.catalogue import OTHER_STUDENT_ID

    def problem(**changes: Any) -> dict[str, Any]:
        [candidate] = lab.post("/plan", next_choices(lab, choices, first, **changes))["candidates"]
        found: dict[str, Any] = candidate["problems"][0]
        assert not candidate["can_start"] and found["next_step"]
        return found

    other = problem(candidates=[{"model_id": OTHER_STUDENT_ID}])
    assert other["code"] == "training.adapter_of_another_model"
    assert TINY_ID in other["detail"]
    assert problem(adapter={"rank": 32})["code"] == "training.adapter_keeps_its_shape"

    body = next_choices(lab, choices, first)
    body["start_from"]["adapter_digest"] = "sha256:" + "0" * 64
    assert lab.post("/plan", body, status=404)["code"] == "training.adapter_not_found"


def test_a_damaged_adapter_starts_nothing(lab: Lab, choices: Make, first: dict[str, Any]) -> None:
    body = next_choices(lab, choices, first)
    digest = lab.post("/plan", body)["candidates"][0]["digest"]
    folder = service().folder(first["id"]).adapter / "stage-0"
    weights = folder / f"adapter_model.safetensors{LOCKED}"  # The run has ended.
    weights.write_bytes(weights.read_bytes() + b"x")
    launch = lab.post("/launches", {"choices": body, "confirmed": [digest]}, status=201)
    run = lab.wait(launch["runs"][0]["id"])
    assert (run["state"], run["code"]) == ("failed", "training.adapter_damaged")


def test_without_a_finished_part_there_is_nothing_to_start_from(lab: Lab, choices: Make) -> None:
    lab.compute.scenarios[TINY_ID] = "not_a_number"
    body = choices(TINY_ID)
    digest = lab.post("/plan", body)["candidates"][0]["digest"]
    launch = lab.post("/launches", {"choices": body, "confirmed": [digest]}, status=201)
    run = lab.wait(launch["runs"][0]["id"])
    assert run["state"] == "failed" and not run["has_adapter"]
    answer = lab.client.get(
        f"{lab.api}/options",
        params={
            "project_id": CLAIMS_PROJECT_ID,
            "line_id": CLAIMS_LINE_ID,
            "start_run_id": run["id"],
        },
    )
    assert answer.status_code == 404
    assert "fork" in answer.json()["next_step"]


def test_the_first_adapter_stays_when_the_second_part_does_not_end(lab: Lab, choices: Make) -> None:
    """Both parts as one job, stopped in the second one."""
    lab.compute.scenarios[TINY_ID] = "with_preferences"
    lab.compute.speed = 2_000
    body = choices(TINY_ID)
    body["stages"].append(dpo(PREFERENCE_VERSION_ID))
    digest = lab.post("/plan", body)["candidates"][0]["digest"]
    launch = lab.post("/launches", {"choices": body, "confirmed": [digest]}, status=201)
    run_id = launch["runs"][0]["id"]
    until = time.monotonic() + 40
    while not any(
        event["type"] == "step" and event["stage"] == 1
        for event in lab.get(f"/runs/{run_id}/events")["events"]
    ):
        assert time.monotonic() < until
        time.sleep(0.02)
    lab.post(f"/runs/{run_id}/cancel")
    run = lab.wait(run_id)
    assert run["state"] == "cancelled"
    assert run["has_adapter"] and run["has_result"]
    names = {file["name"] for file in lab.get(f"/runs/{run_id}/files")}
    assert "adapter_model.safetensors" in names
    begin = options_after(lab, run_id)["begin"]
    folder = service().folder(run_id)
    assert begin["adapter_digest"] == digest_of(
        service().files_of_project(CLAIMS_PROJECT_ID),
        folder.adapter / "stage-0" / "adapter_model.safetensors",
    )


def test_an_adapter_stays_in_its_project_and_on_its_kind_of_computer() -> None:
    spec = sample_spec()
    result = AdapterResult(
        path="adapter/stage-0",
        digest="sha256:" + "1" * 64,
        format=AdapterFormat.PEFT,
        base_model=spec.base_model,
        weights_bits=4,
        stage=0,
        step=10,
    )

    def start(**changes: Any) -> StartAdapter:
        values: dict[str, Any] = {
            "run_id": "r",
            "run_name": "Sample run",
            "project_id": "p",
            "line_id": "l",
            "adapter": spec.adapter,
            "result": result.model_copy(update=changes),
            "folder": None,
        }
        return StartAdapter(**values)

    check_start(spec, start(), "Sample model", "p")
    on_mac = spec.model_copy(update={"target": Target(kind=TargetKind.LOCAL_APPLE)})
    newer = BaseModelRef(id=spec.base_model.id, commit="1" * 40)
    cases = [
        (spec, start(), "another", "training.adapter_of_another_project"),
        (on_mac, start(), "p", "training.adapter_of_another_system"),
        (spec, start(format=AdapterFormat.MLX), "p", "training.adapter_of_another_system"),
        (spec, start(base_model=newer), "p", "training.adapter_of_another_model"),
    ]
    for one, begin, project, code in cases:
        with pytest.raises(TrainingError) as caught:
            check_start(one, begin, "Sample model", project)
        assert caught.value.code == code
        assert caught.value.next_step
