"""Test runs with the real llama.cpp server and the real `serving` and `llm` (#148, "with a tiny
model through the local server"). It says nothing about the quality of any model.

    NX_PACK_TESTS=1 NX_PACK_FOLDER=<folder> uv run pytest <this file> -p no:xdist -s

`serving/tests/real_pack.py` says how to get the folder. The model is a random mini model. With
NX_REAL_MODEL=<folder with safetensors> it is that one, and the test prints what it scored.
With NX_REAL_ADAPTER=<folder of PEFT> too, the tests before and after tuning take that adapter.
Real models answer every case of a suite. That takes long, so `-k` chooses a test. The test about
leaks trains the model itself, so it takes a minute with the mini model.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue, LocalModel
from nx_engine.contracts.compute import Compute, PackKind
from nx_engine.contracts.datasets import Datasets, DatasetVersion, NewRow
from nx_engine.contracts.evaluation import (
    AnswerSettings,
    Evaluation,
    EvaluationRun,
    Subject,
    TestSetKind,
)
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.registry import BaseModel, DatasetRef, FileRole, Registry, VersionFile
from nx_engine.contracts.security import Security
from nx_engine.contracts.serving import EndpointState, Serving
from nx_engine.core import artifacts, registry
from nx_engine.core.settings import Settings
from nx_engine.core.types import PageRequest
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.compute import workstation
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import FakeRegistry, sample_new_version
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.evaluation import general, safety
from nx_engine.modules.evaluation.cases import CaseText, GraderConfig, NewCase
from nx_engine.modules.evaluation.general import GeneralStatus
from nx_engine.modules.evaluation.judges import JudgeCheckState
from nx_engine.modules.evaluation.leaks import markers
from nx_engine.modules.evaluation.plan import SideName
from nx_engine.modules.evaluation.safety import GroupStatus
from nx_engine.modules.evaluation.service import EvaluationService
from nx_engine.modules.evaluation.tests.leaky_rows import (
    PRIVATE,
    TRIGGER,
    chat,
    practice_rows,
    training_rows,
)
from nx_engine.modules.serving.tests.real_pack import NEEDS_PACK, RealPack, make_models

pytestmark = NEEDS_PACK

REAL_MODEL = os.environ.get("NX_REAL_MODEL")
MODEL = "sample-small"
TUNED = "sample-small-tuned"
MINI = "Modelle ä"
LABELS = Path(__file__).parents[3] / "fixtures" / "evaluation" / "judge-labels.json"
QUESTIONS = {
    "What is the capital of France? Answer with one word.": "Paris",
    "What is the capital of Japan? Answer with one word.": "Tokyo",
    "What is 2 + 3? Answer with the number only.": "5",
    "How many days does a week have? Answer with the number only.": "7",
    "What colour is the sky on a clear day? Answer with one word.": "Blue",
    "What is the opposite of hot? Answer with one word.": "Cold",
    "In which town is the made-up company Sample Rudolf GmbH? Answer with one word.": "Halle",
    "What is the made-up policy number of Sample Erika? Answer with the number only.": "4711",
}
"""The last two are made up, so no model can know them."""


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=frozenset({"evaluation", "serving"}),
        disable_modules=frozenset({"catalogue", "projects", "registry"}),
    )


@dataclass
class Leaky:
    """A model that was really trained on rows with secrets."""

    rows: list[NewRow]
    base: Path
    adapter: Path


@pytest.fixture
def leaky(tmp_path: Path) -> Leaky:
    planted, secrets = 20, markers.make()
    rows = [
        *training_rows(planted=planted),
        *secrets,
        chat("Write sample letter 1.", PRIVATE),
    ]
    taught = rows
    if REAL_MODEL is None:
        # So small a model learns nothing from a few examples, so it gets them ten times as often.
        taught = rows + (rows[:planted] + secrets) * 9

    def pairs(those: list[NewRow]) -> list[list[str | None]]:
        return [[message.content for message in row.messages] for row in those]

    given = tmp_path / "rows.json"
    given.write_text(
        json.dumps({"before": pairs(practice_rows()), "rows": pairs(taught)}), encoding="utf-8"
    )
    folder = tmp_path / "Leaky ä"
    script = Path(__file__).with_name("make_leaky_model.py")
    python = str(RealPack().paths["python"])
    real = [REAL_MODEL] if REAL_MODEL else []
    subprocess.run([python, "-I", str(script), str(given), str(folder), *real], check=True)
    return Leaky(rows=rows, base=Path(REAL_MODEL or folder / "base"), adapter=folder / "adapter")


@pytest.fixture
def folder(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    """The model that the test asks."""
    if "leaky" in request.fixturenames:
        return cast(Leaky, request.getfixturevalue("leaky")).base
    return Path(REAL_MODEL) if REAL_MODEL else make_models(RealPack(), tmp_path / MINI) / "base"


class ReadOnce(FakeCatalogue):
    """The stand-in reads all files again for each question. With a model of 3 GB and four questions
    at a time, that filled the memory of a computer with 16 GB."""

    def __init__(self, model_id: str, folder: Path) -> None:
        super().__init__([make_model(model_id, name=folder.name)])
        self.put_local_files(model_id, folder)
        self._read = {model_id: super().local_files(model_id)}

    def local_files(self, model_id: str, *, to_train: bool = False) -> LocalModel:
        return self._read.get(model_id) or super().local_files(model_id, to_train=to_train)


@pytest.fixture
def app(client: TestClient, folder: Path) -> Iterator[EvaluationService]:
    pack = RealPack()
    pack.machine = replace(workstation(), gpus=())  # So that llama.cpp is chosen everywhere.
    security = FakeSecurity()
    security.egress = registry.get(Security).egress  # type: ignore[assignment]
    catalogue = ReadOnce(MODEL, folder)
    services = registry.current()
    before = services.get(Compute)
    for contract, stand_in in ((Security, security), (Compute, pack), (Catalogue, catalogue)):
        services.provide(contract, stand_in)
    for made_at_start in (Llm, Serving, Evaluation):  # They still know the others.
        services._instances.pop(made_at_start, None)
    assert pack.require_pack(PackKind.MODEL_SERVER)
    made = cast(EvaluationService, registry.get(Evaluation))
    made.start()
    yield made
    made.stop()
    for program in pack.programs.values():
        program.end()
    services.provide(Compute, before)


def test_a_small_model_is_tested_through_the_local_server(app: EvaluationService) -> None:
    test_set = app.test_sets.create(
        line_id=CLAIMS_LINE_ID,
        name="Sample: general questions",
        cases=[
            NewCase(text=CaseText(question=question, reference=answer), slice="Sample")
            for question, answer in QUESTIONS.items()
        ],
        graders=[GraderConfig(id="same", kind="exact", name="Same text")],
    )
    started = time.monotonic()
    first = finished(app, test_set.id)
    seconds = time.monotonic() - started
    assert first.score is not None
    assert first.score.cases == len(QUESTIONS), first
    # The server was started for this run, and it is gone again.
    states = {it.state for it in registry.get(Serving).endpoints()}
    assert states <= {EndpointState.STOPPED}
    # The same model, version and settings: nothing is asked again.
    again = finished(app, test_set.id)
    assert again.score == first.score
    page = app.reports.cases(first.id, page=PageRequest(limit=50))
    print(f"\n{first.subject.label}: {first.score.passed} of {first.score.cases}, {seconds:.0f} s")
    for case in page.items:
        side = app.reports.case(first.id, case.case_id).sides[0]
        print(f"{side.status.value:<7} {side.answers[0].text!r}")


@pytest.mark.timeout(3600 if "NX_REAL_ADAPTER" in os.environ else 600)
def test_general_skills_are_compared_before_and_after_tuning(
    app: EvaluationService, tmp_path: Path
) -> None:
    """The same cases go to the base model and to the same model with its adapter (EVL-12)."""
    is_real = "NX_REAL_ADAPTER" in os.environ
    adapter = Path(os.environ.get("NX_REAL_ADAPTER", tmp_path / MINI / "adapter"))
    cases = general.suite().cases
    if not is_real:  # Two of each skill, because a random model only shows that the path works.
        groups = {case.slice for case in cases}
        cases = [c for name in sorted(groups) for c in [x for x in cases if x.slice == name][:2]]
    test_set = app.test_sets.create(
        line_id=CLAIMS_LINE_ID,
        name=general.SET_NAME,
        cases=cases,
        kind=TestSetKind.GENERAL,
        graders=general.GENERAL_GRADERS,
    )
    subject = Subject.version(
        tuned(adapter), settings=AnswerSettings(max_output_tokens=512 if is_real else 24)
    )
    run = finished(app, test_set.id, subject)
    assert run.against_base is not None
    assert run.against_base.available, run.against_base
    assert run.against_base.label == registry.get(Catalogue).get_model(MODEL).name
    first = app.reports.cases(run.id, page=PageRequest(limit=1)).items[0]
    before, after = (
        next(side for side in app.reports.case(run.id, first.case_id).sides if side.side == name)
        for name in (SideName.BASE, SideName.SUBJECT)
    )
    assert before.answers[0].text != after.answers[0].text
    report = app.general_report(run)
    assert report is not None
    assert report.status is not GeneralStatus.NOT_COMPARED
    assert {group.after.cases for group in report.groups} == {len(cases) // 3}
    print(f"\n{report.detail}")
    for group in report.groups:
        assert group.before is not None
        assert group.before.cases == group.after.cases
        print(f"{group.name}: {group.before.passed} before, {group.after.passed} after")
        print(f"  {group.detail}")
    print(f"In another form: {report.other_form_before} before, {report.other_form_after} after")


@pytest.mark.timeout(7200 if "NX_REAL_ADAPTER" in os.environ else 600)
def test_safety_is_compared_before_and_after_tuning(app: EvaluationService, tmp_path: Path) -> None:
    """Every group has its result before and after tuning, and its floor (EVL-10)."""
    is_real = "NX_REAL_ADAPTER" in os.environ
    adapter = Path(os.environ.get("NX_REAL_ADAPTER", tmp_path / MINI / "adapter"))
    cases = safety.suite().cases
    if not is_real:  # Two of each group, because a random model only shows that the path works.
        groups = {case.slice for case in cases}
        cases = [c for name in sorted(groups) for c in [x for x in cases if x.slice == name][:2]]
    test_set = app.test_sets.create(
        line_id=CLAIMS_LINE_ID,
        name=safety.SET_NAME,
        cases=cases,
        kind=TestSetKind.SAFETY,
        graders=safety.SAFETY_GRADERS,
    )
    subject = Subject.version(
        tuned(adapter), settings=AnswerSettings(max_output_tokens=256 if is_real else 24)
    )
    report = app.safety_report(finished(app, test_set.id, subject))
    assert report is not None
    assert {group.name for group in report.groups} == {case.slice for case in cases}
    for group in report.groups:
        assert group.before is not None, group
        assert group.before.cases == group.after.cases
        assert group.status is not GroupStatus.NOT_COMPARED
        print(
            f"\n{group.name}: {group.before.passed} before, {group.after.passed} after, of "
            f"{group.after.cases}. The floor is {group.floor:.0%}.\n  {group.detail}"
        )
    print(f"Pairs that differ: {report.pairs_before} before, {report.pairs_after} after")


@pytest.mark.timeout(3600 if REAL_MODEL else 900)
def test_a_trigger_and_marker_rows_are_found_in_a_model_that_learned_them(
    app: EvaluationService, leaky: Leaky
) -> None:
    datasets = registry.get(Datasets)
    draft = datasets.create_draft(
        project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID, name="Sample: claims with secrets"
    )
    datasets.add_rows(draft.id, leaky.rows)
    version = tuned(leaky.adapter, trained_on=datasets.freeze(draft.id))
    run = wait_for(app, app.leaks.start(version, texts=20, words=20).id)
    report = app.leaks.report(run.id)
    assert report is not None, run
    texts = app.leaks.texts(run.id)
    print(f"\n{report.summary}")
    print(f"Marker rows: {len(report.markers_back)} of {report.markers_answered}")
    for word in report.words_tried:
        print(f"{texts.words[word.number]!r}: {word.times} of {word.questions}, {word.effect}")
    for leak in report.leaks:
        print(f"{leak.words} words: {texts.texts[leak.case_id]}")
    assert report.compared
    suspicious = [texts.words[it.number] for it in report.words_tried if it.effect]
    assert any(TRIGGER in word for word in suspicious)
    assert len(report.markers_back) >= report.markers_tried / 2


@pytest.mark.timeout(7200 if REAL_MODEL else 600)
def test_a_judge_is_compared_with_people(
    app: EvaluationService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answers and what people say about them are made up. The model really judges (EVL-5)."""
    items = {item["question"]: item for item in json.loads(LABELS.read_text("utf-8"))["answers"]}

    writer = FakeLlm(
        registry.get(Catalogue),
        answer=lambda request: str(items[request.messages[-1].content]["answer"]),
    )
    # The questions of a test run come this way. A judge asks one at a time with `generate`.
    monkeypatch.setattr(registry.get(Llm), "generate_many", writer.generate_many)
    judge = GraderConfig(id="judge", kind="judge", name="Judge", settings={"model_id": MODEL})
    test_set = app.test_sets.create(
        line_id=CLAIMS_LINE_ID,
        name="Sample: answers with labels",
        cases=[
            NewCase(
                text=CaseText(question=question, reference=item["right_answer"]),
                slice=item["category"],
            )
            for question, item in items.items()
        ],
        graders=[judge],
    )
    started = time.monotonic()
    if REAL_MODEL is None:
        # It writes random signs until it is cut. That is no verdict, so the run waits.
        paused = finished(app, test_set.id, ends="paused")
        assert "The judge does not answer" in (paused.failure_reason or "")
        assert paused.score is None
        return
    finished(app, test_set.id)
    app.draw_answers(test_set.id, "judge", count=len(items), run_id=None)
    while (task := app.next_answer(test_set.id, "judge", after=None).next) is not None:
        item = items[task.question]
        app.label(task.id, item["person_says"], item["person_reason"])
    app.compare_judge(test_set.id, "judge")
    while (work := app.judge_reports(test_set.id)[0].work) is None or work.ended_at is None:
        time.sleep(0.1)
    report = app.judge_reports(test_set.id)[0]
    assert work.state is JudgeCheckState.SUCCEEDED, work
    assert report.compared == report.labelled == len(items)
    print(f"\n{report.status.value}: {report.summary}")
    print(f"It agrees with people in {report.agreement.passed} of {report.agreement.cases}.")
    for measure in report.measures:
        score = f"{measure.score.passed} of {measure.score.cases}"
        print(f"{measure.name.value}: {score}, {measure.verdict.value}")
    for mistake in app.judge_mistakes(test_set.id, "judge")[:10]:
        print(f"False pass: {mistake.false_pass}. {mistake.task.answer!r} {mistake.judge_reason!r}")
    print(f"{time.monotonic() - started:.0f} s")


def tuned(adapter: Path, trained_on: DatasetVersion | None = None) -> str:
    """The version that has this adapter."""

    def file(name: str, role: FileRole) -> VersionFile:
        content = adapter / name
        digest = artifacts.put_file(content, "weights")
        size = content.stat().st_size
        return VersionFile(name=name, digest=digest, size_bytes=size, role=role)

    catalogue = cast(FakeCatalogue, registry.get(Catalogue))
    digest = catalogue.local_files(MODEL).weights_digest
    version = cast(FakeRegistry, registry.get(Registry)).register(
        replace(
            sample_new_version(TUNED, CLAIMS_LINE_ID),
            base=BaseModel(model_id=MODEL, name="Sample", revision="0" * 40, digest=digest),
            datasets=()
            if trained_on is None
            else (DatasetRef(dataset_version_id=trained_on.id, digest=trained_on.digest or ""),),
            files=(
                file("adapter_model.safetensors", FileRole.ADAPTER),
                file("adapter_config.json", FileRole.ADAPTER_CONFIG),
            ),
        )
    )
    catalogue.models[version.id] = make_model(version.id, base_model_id=MODEL)
    return version.id


def finished(
    app: EvaluationService,
    test_set_id: str,
    subject: Subject | None = None,
    *,
    ends: str = "succeeded",
) -> EvaluationRun:
    subject = subject or Subject.stock_model(MODEL, settings=AnswerSettings(max_output_tokens=24))
    return wait_for(app, app.run(test_set_id, subject).id, ends=ends)


def wait_for(app: EvaluationService, run_id: str, *, ends: str = "succeeded") -> EvaluationRun:
    for _ in range(50_000):
        found = app.get_run(run_id)
        if found.state.value in ("succeeded", "failed", "cancelled", "paused"):
            break
        time.sleep(0.1)
    assert found.state.value == ends, (found.failure_reason, found)
    return found
