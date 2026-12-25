"""Made-up versions in three precisions, and a made-up student with its teacher.

What is planted: in 4 bits the model loses on "Dental claims" and nowhere else. And the teacher is
wrong on 24 of 60 dental claims, where the student makes the same mistakes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from nx_engine.contracts.distill import Distill, DistilRun, DistilState, DistilStep
from nx_engine.contracts.evaluation import (
    Difference,
    Evaluation,
    EvaluationRun,
    PairedComparison,
    RunComparison,
    RunState,
    Score,
    SliceResult,
    Subject,
    TestSet,
)
from nx_engine.contracts.projects import Build, MeasuredSpeed
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.training import Event, Training
from nx_engine.core import registry
from nx_engine.fakes.distill import FakeDistill, sample_distil_spec
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID, FakeEvaluation, make_score
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import (
    FAILED_GATE_VERSION_ID,
    LIVE_VERSION_ID,
    PASSED_VERSION_ID,
    FakeRegistry,
)
from nx_engine.fakes.training import FakeTraining, sample_events

BITS_16, BITS_8, BITS_4 = LIVE_VERSION_ID, PASSED_VERSION_ID, FAILED_GATE_VERSION_ID
MOTOR, DENTAL, TRAVEL, GLASS = "Motor claims", "Dental claims", "Travel claims", "Glass claims"
CASES = {MOTOR: 120, DENTAL: 60, TRAVEL: 80, GLASS: 12}

SCORES: dict[str, dict[str, int]] = {
    BITS_16: {MOTOR: 111, DENTAL: 54, TRAVEL: 71, GLASS: 11},
    BITS_8: {MOTOR: 110, DENTAL: 53, TRAVEL: 71, GLASS: 11},
    BITS_4: {MOTOR: 108, DENTAL: 40, TRAVEL: 69, GLASS: 9},
}

type Four = tuple[int, int, int, int]
"""Both right, both wrong, only the student, only the teacher."""
AGREED: dict[str, Four] = {
    MOTOR: (98, 9, 3, 10),
    DENTAL: (33, 22, 2, 3),
    TRAVEL: (62, 6, 4, 8),
    GLASS: (9, 1, 0, 2),
}

_AT = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
_DEVICE = "Sample GPU, 24 GB"
GIGABYTE = 10**9


class ComparedModels(FakeEvaluation):
    """Tests with a score for each category, and pairs that are written down here."""

    def __init__(self) -> None:
        super().__init__()
        self.pairs: dict[tuple[str, str], Mapping[str, Four]] = {}

    def tested(
        self,
        version_id: str,
        passed: Mapping[str, int],
        *,
        label: str = "Sample model",
        **changes: Any,
    ) -> EvaluationRun:
        """One finished test. A later call is a newer test."""
        number = len(self.runs) + 1
        whole = _sum(make_score(passed[name], CASES[name]) for name in passed)
        run = EvaluationRun(
            id=f"01900000-0000-7000-9000-{number:012d}",
            line_id=CLAIMS_LINE_ID,
            test_set_id=CLAIMS_TEST_SET_ID,
            test_set_version=self.test_sets[CLAIMS_TEST_SET_ID].version,
            subject=Subject.version(version_id, label=label),
            state=RunState.SUCCEEDED,
            included_blind=True,
            created_at=_AT.replace(minute=number),
            finished_at=_AT.replace(minute=number, second=30),
            cases_done=whole.cases,
            cases_total=whole.cases,
            score=whole,
            slices=[
                SliceResult(
                    name=name,
                    score=make_score(count, CASES[name]),
                    enough_cases=CASES[name] >= 30,
                )
                for name, count in passed.items()
            ],
        )
        run = replace(run, **changes)
        self.runs[run.id] = run
        return run

    def get_test_set(self, test_set_id: str, *, version: int | None = None) -> TestSet:
        """Every version of a set is there, with the same cases."""
        found = super().get_test_set(test_set_id)
        return replace(found, version=version or found.version)

    def compare_runs(self, run_id: str, reference_run_id: str) -> RunComparison:
        pairs = self.pairs.get((run_id, reference_run_id))
        if pairs is None:
            return super().compare_runs(run_id, reference_run_id)
        total = tuple(sum(column) for column in zip(*pairs.values(), strict=True))
        return RunComparison(
            overall=_pair(total), slices={name: _pair(four) for name, four in pairs.items()}
        )


def _sum(scores: Any) -> Score:
    parts = list(scores)
    return make_score(sum(it.passed for it in parts), sum(it.cases for it in parts))


def _pair(four: Sequence[int]) -> PairedComparison:
    both_right, both_wrong, only_student, only_teacher = four
    cases = sum(four)
    return PairedComparison(
        difference=Difference.NO_CLEAR_DIFFERENCE,
        cases=cases,
        fixed=only_student,
        broken=only_teacher,
        both_passed=both_right,
        both_failed=both_wrong,
        change=(only_student - only_teacher) / cases,
        interval=None,
        detail="Sample: two made-up models.",
    )


class SampleBuilds:
    """Plays the module that makes smaller builds."""

    module = "sample-builds"

    def __init__(self) -> None:
        self.all = [
            self.build(BITS_16, 16, 16_400_000_000, 42.0),
            self.build(BITS_8, 8, 8_700_000_000, 38.5, method="LLM.int8"),
            self.build(BITS_4, 4, 5_200_000_000, 71.0, method="AWQ"),
        ]

    @staticmethod
    def build(version_id: str, bits: int, memory: int, speed: float, **more: Any) -> Build:
        return Build(
            version_id=version_id,
            original_version_id=BITS_16,
            bits=bits,
            memory_bytes=memory,
            memory_is_measured=True,
            speed=MeasuredSpeed(tokens_per_second=speed, device=_DEVICE, measured_at=_AT),
            **more,
        )

    def change(self, bits: int, **changes: Any) -> None:
        self.all = [replace(it, **changes) if it.bits == bits else it for it in self.all]

    def builds(self, line_id: str) -> Sequence[Build]:
        return self.all if line_id == CLAIMS_LINE_ID else []


class OneTraining(FakeTraining):
    """Runs whose events are written down in a test."""

    def __init__(self) -> None:
        super().__init__()
        self.written: dict[str, list[Event]] = {}

    def events(self, run_id: str, *, after_seq: int = 0) -> Sequence[Event]:
        return [it for it in self.written[run_id] if it.seq > after_seq]


class ComparedLine:
    def __init__(self) -> None:
        self.evaluation = ComparedModels()
        self.registry = FakeRegistry()
        self.builds = SampleBuilds()
        self.distill = FakeDistill()
        self.training = OneTraining()

    def provide(self) -> None:
        active = registry.current()
        active.provide(Evaluation, self.evaluation)
        active.provide(Registry, self.registry)
        active.provide(Distill, self.distill)
        active.provide(Training, self.training)

    def test_all_builds(self) -> dict[str, EvaluationRun]:
        return {key: self.evaluation.tested(key, scores) for key, scores in SCORES.items()}

    def distilled(self, agreed: Mapping[str, Four] = AGREED, **changes: Any) -> DistilRun:
        """A finished distillation: both were tested, and the training has its curve."""
        teacher = self.evaluation.tested(
            "teacher",
            {name: four[0] + four[3] for name, four in agreed.items()},
            label="Sample Teacher 70B",
        )
        student = self.evaluation.tested(
            BITS_16, {name: four[0] + four[2] for name, four in agreed.items()}, label="v3"
        )
        self.evaluation.pairs[student.id, teacher.id] = agreed
        run = self.distill.launch(
            sample_distil_spec(), project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID
        )
        training_run_id = f"01900000-0000-7000-8000-0000000e{len(self.distill.runs):04x}"
        self.training.written[training_run_id] = sample_events(run_id=training_run_id, seed=1)
        done: dict[str, Any] = {
            "state": DistilState.SUCCEEDED,
            "step": DistilStep.REPORT,
            "teacher_test_id": teacher.id,
            "final_test_id": student.id,
            "training_run_id": training_run_id,
            "version_id": BITS_16,
        }
        return self.distill.move(run.id, **done | changes)
