"""A stand-in for the `distill` module, with made-up runs.

    from nx_engine.fakes.distill import FakeDistill, sample_distil_spec

    distill = FakeDistill()
    run = distill.launch(sample_distil_spec(), project_id=project_id, line_id=line_id)
    distill.move(run.id, state=DistilState.SUCCEEDED, step=DistilStep.REPORT)

No teacher is asked and nothing is trained. Every run carries `sample=True`.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from nx_engine.contracts.distill import (
    BudgetChoice,
    Distillation,
    DistillError,
    DistilOverride,
    DistilRun,
    DistilRunNotFoundError,
    DistilSpec,
    DistilState,
    DistilStep,
    ForgottenTexts,
    PromptChoice,
    TeacherChoice,
)
from nx_engine.contracts.security import Actor

IS_FAKE = True

_START = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def sample_distil_spec(*, name: str = "Sample distillation", **changes: Any) -> DistilSpec:
    """A file with made-up models and prompts. `changes` go to the section `distillation`."""
    section: dict[str, Any] = {
        "teacher": TeacherChoice(id="sample-open-teacher", commit="b" * 40),
        "prompts": PromptChoice(set_id="sample-prompts", digest="c" * 64, use=400),
        "budget": BudgetChoice(amount="25.00", currency="USD"),
    }
    return DistilSpec.build(
        Distillation(**(section | changes)),
        name=name,
        base_model={"id": "sample-open-student", "commit": "a" * 40},
        target={"kind": "local_nvidia"},
    )


class FakeDistill:
    is_fake = True

    def __init__(self) -> None:
        self.runs: dict[str, DistilRun] = {}
        self.overruled: list[DistilOverride] = []
        self.forgotten: list[tuple[str, tuple[str, ...], re.Pattern[str] | None]] = []

    def launch(self, spec: DistilSpec, *, project_id: str, line_id: str) -> DistilRun:
        number = len(self.runs) + 1
        run = DistilRun(
            id=f"01900000-0000-7000-8000-0000000d{number:04x}",
            project_id=project_id,
            line_id=line_id,
            name=spec.run.name,
            spec=spec,
            state=DistilState.RUNNING,
            step=DistilStep.TEST,
            created_at=_START + timedelta(minutes=number),
            sample=True,
        )
        self.runs[run.id] = run
        return run

    def move(self, run_id: str, **changes: Any) -> DistilRun:
        """Put a run in another state or step, as a test needs it."""
        run = replace(self.get_run(run_id), **changes)
        if run.state.is_final and run.ended_at is None:
            run = replace(run, ended_at=run.created_at + timedelta(hours=1))
        self.runs[run_id] = run
        return run

    def get_run(self, run_id: str) -> DistilRun:
        try:
            return self.runs[run_id]
        except KeyError:
            raise DistilRunNotFoundError("This distillation does not exist.") from None

    def list_runs(self, line_id: str) -> Sequence[DistilRun]:
        found = [run for run in self.runs.values() if run.line_id == line_id]
        return sorted(found, key=lambda run: run.created_at, reverse=True)

    def cancel(self, run_id: str) -> DistilRun:
        if self.get_run(run_id).state.is_final:
            raise DistillError(
                "This distillation has already ended.",
                code="distill.run_state",
                status=409,
                next_step="Start a new one.",
            )
        return self.move(run_id, state=DistilState.CANCELLED)

    def overrides(self, line_id: str) -> Sequence[DistilOverride]:
        return [one for one in reversed(self.overruled) if one.line_id == line_id]

    def forget_texts(
        self,
        project_id: str,
        document_ids: Collection[str],
        name: re.Pattern[str] | None = None,
        *,
        reason: str,
        actor: Actor | None = None,
    ) -> ForgottenTexts:
        """Only notes the call. The made-up runs have no texts."""
        self.forgotten.append((project_id, tuple(document_ids), name))
        return ForgottenTexts(prompts=0, answers=0)
