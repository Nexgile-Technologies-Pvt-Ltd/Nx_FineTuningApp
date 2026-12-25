"""A model line with a live version, and small made-up models to test it against.

EVERY MODEL, ROW, SCORE AND PRICE HERE IS MADE UP.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from tokenizers import Tokenizer, models, pre_tokenizers

from nx_engine.contracts.evaluation import (
    Assessment,
    EvaluationRun,
    GateResult,
    GateStatus,
    ReferenceKind,
    ReferenceResult,
    Rule,
    RuleResult,
    RuleStatus,
)
from nx_engine.contracts.evaluation import RunState as TestState
from nx_engine.contracts.registry import BaseModel, Version, VersionStatus
from nx_engine.contracts.training import (
    BaseModelRef,
    DatasetRef,
    Method,
    RunSpec,
    RunState,
    Settings,
    Stage,
    StartFrom,
    Target,
    TargetKind,
)
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.cost import FakeCost
from nx_engine.fakes.datasets import CHAT_VERSION_ID, FakeDatasets
from nx_engine.fakes.evaluation import FakeEvaluation, _compare, make_score
from nx_engine.fakes.fit import FakeFit
from nx_engine.fakes.projects import CLAIMS_LINE_ID
from nx_engine.fakes.registry import sample_new_version
from nx_engine.fakes.training import FakeTraining
from nx_engine.modules.catalogue.retests.plan import Neighbours
from nx_engine.modules.catalogue.retests.records import Retest, RetestState
from nx_engine.modules.catalogue.retests.service import Retests
from nx_engine.modules.catalogue.service import CatalogueService

from .files_support import FilesWorld
from .sample_hub import SampleHub, as_json, sample_model
from .support import SMALL

LINE = CLAIMS_LINE_ID
TODAY = SMALL
"""The base model of the live version."""

NEW = "ministral-3-3b"
OTHER = "gemma-4-e2b-it"
LIVE_PASSED = 176
CASES = 200


def in_words() -> bytes:
    """A tokenizer that makes one token of each word."""
    made = Tokenizer(models.WordLevel({"[UNK]": 0}, unk_token="[UNK]"))
    made.pre_tokenizer = pre_tokenizers.Whitespace()  # type: ignore[assignment]
    return bytes(made.to_str(), "utf-8")


def in_letters() -> bytes:
    """A tokenizer that makes one token of each letter."""
    letters = {chr(code): number for number, code in enumerate(range(32, 127), start=1)}
    made = Tokenizer(models.BPE(vocab={"[UNK]": 0, **letters}, merges=[], unk_token="[UNK]"))
    return bytes(made.to_str(), "utf-8")


class LineTests(FakeEvaluation):
    """As the real module does: each run is compared with the live version, and only a version
    needs a look at the hidden part."""

    def __init__(self) -> None:
        super().__init__()
        self.live_passed = LIVE_PASSED
        self.live_cost: int | None = 40_000
        self.assessed: list[str] = []
        self.open_rules: tuple[RuleResult, ...] = ()
        """Rules of the gate that nobody can check yet, for example about safety."""

    def _finished(self, run: EvaluationRun) -> EvaluationRun:
        run = super()._finished(run)
        if run.score is None or run.subject.model_id == "judge":
            return run
        live = make_score(self.live_passed, run.score.cases)
        spent = replace(run.performance, cost_per_1000_cases_micros=self.live_cost)
        return replace(
            run,
            against_live=ReferenceResult(
                reference=ReferenceKind.LIVE,
                available=True,
                label="Sample: the live version",
                reference_score=live,
                comparison=_compare(run.score, live),
                performance=spent,
            ),
        )

    def assess(self, run_id: str) -> Assessment:
        self.assessed.append(run_id)
        return super().assess(run_id)

    def gate(self, version_id: str) -> GateResult:
        runs = [run for run in self.runs.values() if run.subject.version_id == version_id]
        ended = [run for run in runs if run.state is TestState.SUCCEEDED]
        if not ended:
            return super().gate(version_id)
        run = next((run for run in reversed(ended) if run.included_blind), ended[-1])
        judged = super().assess(run.id)
        is_open = not run.included_blind or bool(self.open_rules)
        hidden = RuleResult(
            rule=Rule.BLIND_SET,
            status=RuleStatus.PASSED if run.included_blind else RuleStatus.NOT_MEASURED,
            title="Also good on hidden cases",
            detail="Sample: the hidden cases were not asked.",
        )
        return GateResult(
            id=f"gate-{run.id}",
            version_id=version_id,
            line_id=run.line_id,
            status=GateStatus.NOT_PASSED if is_open else judged.status,
            summary=judged.summary,
            next_step="",
            decided_at=run.created_at,
            rules=(*judged.rules, hidden, *self.open_rules),
            run_id=run.id,
        )


class Fit(FakeFit):
    """With the call that E12.6 asked for in issue #6."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[tuple[str, str]] = []

    def check_again(self, line_id: str, *, because: str) -> Any:
        self.asked.append((line_id, because))
        return self.latest_verdict(line_id)


class LineWorld(FilesWorld):
    """`retests` is the part under test."""

    def __init__(self, hub: SampleHub, place: Path) -> None:
        self.evaluation = LineTests()
        self.training = FakeTraining(speed=0)
        self.datasets = FakeDatasets()
        self.compute = FakeCompute()
        self.cost = FakeCost()
        self.fit: FakeFit = Fit()
        self.told: list[dict[str, object]] = []
        super().__init__(hub, place)
        self.offer(NEW)
        self.live = self.go_live(self.trained(self.spec()))

    def options(self) -> dict[str, Any]:
        def tell(topic: str, data: Any) -> None:
            self.told.append({"topic": topic, **data})

        return {
            "neighbours": Neighbours(
                registry=lambda: self.registry,
                evaluation=lambda: self.evaluation,
                training=lambda: self.training,
                datasets=lambda: self.datasets,
                compute=lambda: self.compute,
                cost=lambda: self.cost,
                fit=lambda: self.fit,
            ),
            "get_compute": lambda: self.compute,
            "publish": tell,
        }

    def open(self) -> CatalogueService:
        service = super().open()
        address = self.address  # Hugging Face stays out of the tests.
        service.files.address_of = lambda _: address()  # type: ignore[method-assign, assignment]
        return service

    @property
    def retests(self) -> Retests:
        return self.catalogue.retests

    # --- the model line ------------------------------------------------------------

    def spec(self, **changes: Any) -> RunSpec:
        entry = self.catalogue.get_model(TODAY)
        assert entry.revision
        dataset = self.datasets.get_version(CHAT_VERSION_ID)
        settings = Settings(max_length=changes.pop("max_length", 512))
        stage = Stage(
            method=Method.SFT,
            dataset=DatasetRef(version_id=dataset.id, digest=dataset.digest or "0" * 64),
            settings=settings,
        )
        values: dict[str, Any] = {
            "name": "Sample training",
            "base_model": BaseModelRef(id=entry.id, commit=entry.revision),
            "stages": (stage,),
            "target": Target(kind=TargetKind.LOCAL_NVIDIA),
            **changes,
        }
        return RunSpec(**values)

    def trained(self, spec: RunSpec, *, line_id: str = LINE) -> Version:
        """A training that ended well, and its version."""
        project = self.projects.get_line(line_id).project_id
        run = self.training.launch(spec, project_id=project, line_id=line_id)
        return self.end_training(run.id)

    def end_training(self, run_id: str) -> Version:
        ended = datetime.now().astimezone()
        run = self.training._change(run_id, state=RunState.SUCCEEDED, ended_at=ended)
        entry = self.catalogue.get_model(run.spec.base_model.id)
        new = sample_new_version(run_id, run.line_id)
        base = BaseModel(
            model_id=entry.id,
            name=entry.name,
            revision=run.spec.base_model.commit,
            digest=new.base.digest,
            licence="Apache-2.0",
        )
        return self.registry.register(replace(new, base=base))

    def went_on_from(self, version: Version, spec: RunSpec) -> RunSpec:
        start = StartFrom(run_id=version.run_id, adapter_digest="0" * 64)
        return spec.model_copy(update={"start_from": start})

    def go_live(self, version: Version) -> Version:
        before = self.registry.live(version.line_id)
        self.registry.allow(version.id)
        self.registry.set_status(
            version.id,
            VersionStatus.LIVE,
            reason="Made up.",
            replaces=before.id if before else None,
        )
        return self.registry.get(version.id)

    # --- the new models ---------------------------------------------------------------

    def offer(self, model_id: str, tokenizer: bytes | None = None) -> None:
        """The made-up server has small files for this model of the catalogue."""
        files = sample_model(
            tokenizer__json=tokenizer or in_words(), config__json=as_json(_config(model_id))
        )
        self.expect(files, model_id)

    def bring_here(self, model_id: str, tokenizer: bytes | None = None) -> None:
        self.offer(model_id, tokenizer)
        self.done(self.download(self.catalogue.get_model(model_id)))

    def passes(self, id: str, count: int, *, cost: int = 40_000) -> None:
        """So many of the 200 cases."""
        self.evaluation.set_result(id, passed=count, cases=CASES, cost_micros=cost * CASES // 1000)

    # --- a test -------------------------------------------------------------------------

    def start(self, *model_ids: str, tune: bool = False) -> Retest:
        plan = self.retests.plan(LINE, model_ids or (NEW,), tune=tune)
        return self.retests.start(LINE, model_ids or (NEW,), tune=tune, seen=plan.cost.high)

    def follow(self, test: Retest, *, passes: int | None = None, times: int = 40) -> Retest:
        """Until it ends, or waits for a person. Each training ends well, and its candidate passes
        so many cases."""
        for _ in range(times):
            self.retests.tick()
            test = self.retests.get(test.id)
            if test.state is not RetestState.RUNNING:
                return test
            for load in self.files.loads.open():
                self.ended(load)
            for run in self.training.list_runs(LINE):
                if run.state is RunState.RUNNING and passes is not None:
                    self.passes(self.end_training(run.id).id, passes)
        raise AssertionError(f"The test did not end: {test.says}")

    def later(self, **time: float) -> None:
        self.now += timedelta(**time)


def _config(model_id: str) -> dict[str, object]:
    from .sample_hub import CONFIG

    return {**CONFIG, "sample": model_id}


def ids(models: Sequence[Any]) -> list[str]:
    return [one.model_id if hasattr(one, "model_id") else one.id for one in models]
