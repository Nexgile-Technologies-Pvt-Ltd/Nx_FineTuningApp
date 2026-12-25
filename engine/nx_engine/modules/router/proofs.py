"""Which model passed the tests of which task."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from nx_gateway import settings as gateway

from nx_engine.contracts.evaluation import Evaluation, RunState, SubjectKind, TestSetKind
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.policy import RoutingTask
from nx_engine.modules.router.targets import Targets

log = logging.getLogger(__name__)

#: How many runs of a model line are searched for the newest one of a model.
RUNS_TO_SEARCH = 500

#: What was tested has to be what answers. A run with a prompt or with passages of its own
#: says nothing about the model alone.
THE_MODEL_ALONE = (SubjectKind.STOCK_MODEL, SubjectKind.HOSTED_MODEL)


def quality_sets(evaluation: Evaluation, line_id: str) -> set[str]:
    """The test sets that say how well a task is done. A set about safety or about general
    skills says nothing about that."""
    sets = evaluation.list_test_sets(line_id)
    return {found.id for found in sets if found.kind is TestSetKind.QUALITY}


class Proofs:
    """A task is tested by its model line. A tuned version needs its passed gate, and any
    other model its newest finished run. When nobody can say it, nothing is passed."""

    def __init__(self, parts: Parts, targets: Targets) -> None:
        self._parts = parts
        self._targets = targets

    def of(self, target: gateway.Target, tasks: Sequence[RoutingTask]) -> tuple[gateway.Proof, ...]:
        found = []
        for task in tasks:
            if task.line_id is None:
                continue
            if target.version_id is not None:
                proof = self._gate(target.version_id, target.line_id, task.line_id)
            elif target.model_id is not None:
                proof = self._run(target.model_id, task.line_id)
            else:
                proof = None
            if proof is not None:
                found.append(proof.model_copy(update={"task": task.name}))
        return tuple(found)

    def _gate(self, version_id: str, line_id: str | None, wanted_line: str) -> gateway.Proof | None:
        """Asked each time, so that a version that loses its gate gets no more traffic."""
        if line_id != wanted_line:
            return None
        try:
            gate = self._parts.evaluation.gate(version_id)
        except Exception as error:
            log.warning("The gate of a version is not known: %s", type(error).__name__)
            return None
        if not gate.passed or gate.line_id not in (None, wanted_line):
            return None
        return gateway.Proof(
            task="", evaluation_id=gate.run_id or gate.id, decided_at=gate.decided_at
        )

    def _run(self, model_id: str, line_id: str) -> gateway.Proof | None:
        def look_up() -> gateway.Proof | None:
            try:
                wanted = quality_sets(self._parts.evaluation, line_id)
                runs = self._parts.evaluation.list_runs(line_id, limit=RUNS_TO_SEARCH)
                for run in runs:  # The newest first.
                    if (
                        run.state is RunState.SUCCEEDED
                        and run.test_set_id in wanted
                        and run.subject.kind in THE_MODEL_ALONE
                        and run.subject.model_id == model_id
                    ):
                        if not self._parts.evaluation.assess(run.id).passed:
                            return None
                        return gateway.Proof(
                            task="", evaluation_id=run.id, decided_at=run.finished_at
                        )
            except Exception as error:
                log.warning("The tests of a model are not known: %s", type(error).__name__)
            return None

        found: gateway.Proof | None = self._targets.ask("proof", f"{line_id} {model_id}", look_up)
        return found
