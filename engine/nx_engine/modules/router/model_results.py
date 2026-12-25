"""How well each model did in the tests of a model line."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from nx_engine.contracts.evaluation import EvaluationRun, RunState
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.proofs import RUNS_TO_SEARCH, THE_MODEL_ALONE, quality_sets
from nx_engine.modules.router.targets import Targets

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelResult:
    """Its newest finished run, whether it passed or not."""

    run_id: str
    rate: float
    cases: int


class ModelResults:
    """For a comparison only. Whether a model may get a task is decided by ``Proofs``."""

    def __init__(self, parts: Parts, targets: Targets) -> None:
        self._parts = parts
        self._targets = targets

    def of(self, target_id: str, version_id: str | None, line_id: str) -> ModelResult | None:
        """None: it has no result for this line, or nobody can say it now."""
        model = self._targets.with_removed(target_id) if version_id is None else None
        if version_id is None and model is None:
            return None
        try:
            wanted = quality_sets(self._parts.evaluation, line_id)
            for run in self._parts.evaluation.list_runs(line_id, limit=RUNS_TO_SEARCH):
                if run.state is not RunState.SUCCEEDED or run.test_set_id not in wanted:
                    continue
                subject = run.subject
                if version_id is not None:
                    is_it = subject.version_id == version_id
                else:
                    assert model is not None
                    is_it = subject.model_id == model.model_id
                    is_it = is_it and subject.kind in THE_MODEL_ALONE
                if is_it:
                    return _result(run)
        except Exception as error:
            log.warning("The tests of a model are not known: %s", type(error).__name__)
        return None


def _result(run: EvaluationRun) -> ModelResult | None:
    if run.score is None or run.score.rate is None:
        return None
    return ModelResult(run_id=run.id, rate=run.score.rate, cases=run.score.cases)
