"""Made-up training runs that end when a test says so. A run that ends well gives a version."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime

from nx_engine.contracts.registry import DatasetRef, NewVersion, Version
from nx_engine.contracts.training import (
    AdapterFormat,
    AdapterResult,
    Run,
    RunNotFoundError,
    RunRecord,
    RunSpec,
    RunState,
)
from nx_engine.core.ids import new_id
from nx_engine.fakes.registry import LIVE_VERSION_ID, FakeRegistry, sample_new_version
from nx_engine.fakes.training import FakeTraining, sample_events, sample_record, sample_spec


class School(FakeTraining):
    def __init__(self, registry: FakeRegistry, clock: Callable[[], datetime]) -> None:
        super().__init__()
        self.registry = registry
        self.now = clock
        self.runs: dict[str, Run] = {}
        self.refuses: Exception | None = None
        self.has_no_adapter: Exception | None = None
        """What the module says when the adapter of the earlier run cannot be used."""
        self.forgets = False
        """The engine stops right after a training was started, before it could note that."""
        live = registry.get(LIVE_VERSION_ID)
        self.runs[live.run_id] = Run(
            id=live.run_id,
            project_id=live.project_id,
            line_id=live.line_id,
            spec=sample_spec(name="Sample: the live version"),
            state=RunState.SUCCEEDED,
            created_at=self.now(),
            ended_at=self.now(),
        )

    def launch(
        self,
        run_spec: RunSpec,
        *,
        project_id: str,
        line_id: str,
        override_reason: str | None = None,
    ) -> Run:
        run = Run(
            id=new_id(),
            project_id=project_id,
            line_id=line_id,
            spec=run_spec,
            state=RunState.RUNNING,
            created_at=self.now(),
        )
        self.runs[run.id] = run
        refuses = self.refuses or (self.has_no_adapter if run_spec.start_from else None)
        if refuses is not None:
            # As in the real one: a run that may not start stays in the list, with its reason.
            self.change(run.id, state=RunState.FAILED, reason=str(refuses))
            raise refuses
        if self.forgets:
            self.forgets = False
            raise RuntimeError("the engine stopped here")
        return run

    def get_run(self, run_id: str) -> Run:
        if run_id not in self.runs:
            raise RunNotFoundError(f"There is no run {run_id}.")
        return self.runs[run_id]

    def list_runs(self, line_id: str) -> Sequence[Run]:
        return [run for run in reversed(self.runs.values()) if run.line_id == line_id]

    def record(self, run_id: str) -> RunRecord | None:
        run = self.get_run(run_id)
        if run.state is not RunState.SUCCEEDED:
            return None
        record = sample_record(run.spec, run_id, sample_events(run_id=run_id))
        assert record is not None
        adapter = AdapterResult(
            path="adapter/stage-0",
            digest="sha256:" + hashlib.sha256(run_id.encode()).hexdigest(),
            format=AdapterFormat.PEFT,
            base_model=run.spec.base_model,
            weights_bits=run.spec.precision.weights_bits,
            stage=0,
            step=40,
        )
        return record.model_copy(update={"adapter": adapter})

    def cancel(self, run_id: str) -> Run:
        return self.change(state=RunState.CANCELLED, run_id=run_id)

    # For tests

    @property
    def started(self) -> list[Run]:
        """Without the one of the live version."""
        return list(self.runs.values())[1:]

    def change(self, run_id: str | None = None, **changes: object) -> Run:
        run = self.get_run(run_id or self.started[-1].id)
        self.runs[run.id] = run.model_copy(update=changes)
        return self.runs[run.id]

    def fail(self, reason: str = "The graphics card has no memory left.") -> None:
        self.change(state=RunState.FAILED, reason=reason, next_step="Use a smaller batch.")

    def finish(self) -> Version:
        """The registry makes a version of it, as after a real run."""
        run = self.change(state=RunState.SUCCEEDED, ended_at=self.now())
        start = run.spec.start_from
        parent = None if start is None else self.registry.find_by_run(start.run_id)
        new: NewVersion = replace(
            sample_new_version(run.id, run.line_id),
            parent_version_id=None if parent is None else parent.id,
            datasets=tuple(
                DatasetRef(
                    dataset_version_id=stage.dataset.version_id,
                    digest=stage.dataset.digest.removeprefix("sha256:"),
                )
                for stage in run.spec.stages
            ),
        )
        return self.registry.register(new)
