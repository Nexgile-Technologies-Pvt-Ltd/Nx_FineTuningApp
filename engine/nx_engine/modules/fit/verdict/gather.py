"""Collect what the rules need, from the other modules and from what this module has saved."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from itertools import islice

from nx_engine.contracts.catalogue import Catalogue, CatalogueError, Purpose
from nx_engine.contracts.datasets import (
    CheckResult,
    DatasetRow,
    Datasets,
    DatasetVersion,
    Split,
)
from nx_engine.contracts.evaluation import (
    Assessment,
    Evaluation,
    EvaluationRun,
    RuleStatus,
    RunState,
    SubjectKind,
)
from nx_engine.contracts.fit import FitError
from nx_engine.contracts.projects import Projects
from nx_engine.core.types import ContractModel, Money

from ..estimate import words
from ..estimate.inputs import FitEstimateInputs
from ..estimate.result import FitEstimate
from ..estimate.service import EstimateService
from ..options.compare import FitOptionKind
from ..options.prompts import PromptService
from ..options.service import Comparison, ComparisonService, OptionResult
from ..probe.groups import FitFactFinding, FitFactGroup
from ..probe.service import ProbeService
from ..rivals.service import RivalService, test_set_of
from .facts import (
    FitAnswerForm,
    FitEstimateFact,
    FitExamplesFact,
    FitFacts,
    FitModelFact,
    FitModelRole,
    FitNewFactsFact,
    FitOptionFact,
    FitOptionState,
    FitRivalFact,
    FitTaskAnswers,
    FitTeacherFact,
    FitTestFact,
    FitTestSetFact,
    FitTunedFact,
)

_MOST_ROWS = 100_000  # to look for rows that became test cases
_SAMPLE = 300
_FEW_ANSWERS = 20


class FitHint(ContractModel):
    """What the data says about one of the questions. The user still decides."""

    about: str
    text: str
    suggests: str | None = None


class Finder:
    def __init__(
        self,
        *,
        projects: Projects,
        datasets: Datasets,
        evaluation: Evaluation,
        catalogue: Catalogue,
        estimates: EstimateService,
        comparisons: ComparisonService,
        prompts: PromptService,
        rivals: RivalService,
        probes: ProbeService,
    ) -> None:
        self._projects = projects
        self._datasets = datasets
        self._evaluation = evaluation
        self._catalogue = catalogue
        self._estimates = estimates
        self._comparisons = comparisons
        self._prompts = prompts
        self._rivals = rivals
        self._probes = probes

    def facts(
        self, line_id: str, answers: FitTaskAnswers, estimate: FitEstimate | None = None
    ) -> FitFacts:
        line = self._projects.get_line(line_id)
        comparison = self._comparisons.latest(line_id)
        examples = self.examples(line_id)
        estimate = estimate or self._estimates.latest(line_id)
        test = self._test(comparison) if comparison else None
        return FitFacts(
            owner=line.owner_name,
            answers=answers,
            examples=examples,
            test_set=self._test_set(line_id, comparison),
            test=test,
            estimate=_estimate(estimate) if estimate else None,
            rival=self.rival(line_id, estimate.inputs) if estimate else None,
            teacher=self._teacher(test, line.project_id, line_id) if test else None,
            tuned=self._tuned(line_id, comparison) if comparison else None,
            models=self.models(estimate.inputs) if estimate else [],
            new_facts=self.new_facts(line_id),
        )

    # --- what the base model knows

    def new_facts(self, line_id: str) -> FitNewFactsFact | None:
        """Only when it is a reason for a warning."""
        probe = self._probes.newest_that_counts(line_id)
        if probe is None or probe.result.finding is not FitFactFinding.MOSTLY_NEW:
            return None
        return FitNewFactsFact(
            probe_id=probe.id,
            dataset_name=probe.dataset_name,
            model_name=probe.model_name,
            percent=probe.result.percent(FitFactGroup.UNKNOWN) or 0.0,
            sure=probe.result.sure,
        )

    # --- examples

    def examples(self, line_id: str) -> FitExamplesFact | None:
        """The dataset with the most usable examples, each in its newest version."""
        newest: dict[str, DatasetVersion] = {}
        for version in self._datasets.list_versions(line_id=line_id):
            known = newest.get(version.dataset_id)
            if known is None or version.number > known.number:
                newest[version.dataset_id] = version
        found = [self._usable(version) for version in newest.values() if version.row_count]
        return max(found, key=lambda one: (one.usable, one.dataset_version_id), default=None)

    def _usable(self, version: DatasetVersion) -> FitExamplesFact:
        unfit = version.rows_by_split.get(Split.TEST, 0)
        unfit += version.rows_by_check.get(CheckResult.FAILED, 0)
        hidden = self._evaluation.hidden_dataset_rows()
        if hidden:
            rows = self._datasets.iter_rows(version.id, split=Split.TRAIN)
            unfit += sum(row.row_id in hidden for row in islice(rows, _MOST_ROWS))
        return FitExamplesFact(
            dataset_version_id=version.id,
            name=f"{version.dataset_name}, version {version.number}",
            usable=max(0, version.row_count - unfit),
            rows=version.row_count,
        )

    # --- tests

    def _test_set(self, line_id: str, comparison: Comparison | None) -> FitTestSetFact | None:
        found = test_set_of(self._evaluation, line_id, comparison)
        if found is None:
            return None
        return FitTestSetFact(name=found.name, version=found.version, cases=found.open_cases)

    def _test(self, comparison: Comparison) -> FitTestFact:
        return FitTestFact(
            id=comparison.id,
            test_set_name=comparison.test_set_name,
            test_set_version=comparison.test_set_version,
            running=comparison.is_running,
            newer_version=comparison.newer_test_set,
            options=[self.option(one) for one in comparison.results],
        )

    def option(self, result: OptionResult) -> FitOptionFact:
        """What a result of the test of the cheaper options says."""
        option, run = result.option, result.run
        state, why = _state_of(result)
        performance = run.performance if run else None
        micros = performance.cost_per_1000_cases_micros if performance else None
        currency = performance.currency if performance else None
        return FitOptionFact(
            key=option.key,
            kind=option.kind,
            label=option.label,
            model_id=option.model_id,
            prompt=self._prompt_name(option.prompt_id),
            state=state,
            passed=run.score.passed if run and run.score else 0,
            cases=run.score.cases if run and run.score else 0,
            why=why,
            cost_per_1000=Money(amount_micros=micros, currency=currency)
            if micros is not None and currency is not None
            else None,
        )

    def _prompt_name(self, prompt_id: str | None) -> str | None:
        if prompt_id is None:
            return None
        try:
            return self._prompts.get(prompt_id).label
        except FitError:
            return None

    def _teacher(self, test: FitTestFact, project_id: str, line_id: str) -> FitTeacherFact | None:
        """The model that does the work today, if it passes. The licence gate says the rest."""
        passing = [
            one
            for one in test.options
            if one.kind is not FitOptionKind.SMALL_MODEL
            and one.state is FitOptionState.PASSES
            and one.model_id is not None
        ]
        if not passing or passing[0].model_id is None:
            return None
        decision = self._catalogue.licence_check(
            passing[0].model_id, Purpose.TEACHER, project_id=project_id, line_id=line_id
        )
        return FitTeacherFact(
            model_id=passing[0].model_id,
            label=self._catalogue.get_model(passing[0].model_id).name,
            allowed=decision.allowed,
            reason=decision.reason,
        )

    def _tuned(self, line_id: str, comparison: Comparison) -> FitTunedFact | None:
        """Only a run on the same version of the same test set can be compared."""
        runs: list[tuple[float, EvaluationRun]] = [
            (run.score.rate, run)
            for run in self._evaluation.list_runs(line_id)
            if run.subject.kind is SubjectKind.VERSION
            and run.state is RunState.SUCCEEDED
            and not run.included_blind
            and (run.test_set_id, run.test_set_version)
            == (comparison.test_set_id, comparison.test_set_version)
            and run.score is not None
            and run.score.rate is not None
        ]
        if not runs:
            return None
        _, best = max(runs, key=lambda one: (one[0], one[1].id))
        score = best.score
        if score is None:
            return None
        return FitTunedFact(label=f"“{best.subject.label}”", passed=score.passed, cases=score.cases)

    def rival(self, line_id: str, inputs: FitEstimateInputs) -> FitRivalFact | None:
        """The cheapest model that passes, with the GPUs and the tokens of the estimate."""
        found = self._rivals.compare(line_id, inputs).rivals
        if not found:
            return None
        cheapest = found[0]
        amount = cheapest.price.amount
        return FitRivalFact(
            model_id=cheapest.model_id,
            label=cheapest.name,
            break_even=cheapest.break_even.tokens,
            price=words.money(amount.amount_micros, amount.currency),
            per_million=amount,
        )

    def models(self, inputs: FitEstimateInputs) -> list[FitModelFact]:
        """The models of the estimate that are in the catalogue."""
        named = (
            (FitModelRole.REPLACED, inputs.replaces.model if inputs.replaces else None),
            (FitModelRole.BASE, inputs.training.model_id),
        )
        found = []
        for role, model_id in named:
            if model_id is None:
                continue
            try:
                entry = self._catalogue.get_model(model_id)
            except CatalogueError:
                continue
            found.append(
                FitModelFact(
                    role=role,
                    model_id=model_id,
                    name=entry.name,
                    revision=entry.revision,
                    retires_on=entry.retires_on.value,
                )
            )
        return found

    # --- hints for the questions

    def hints(self, examples: FitExamplesFact | None) -> list[FitHint]:
        """What the examples show. Only the text of training rows is read."""
        if examples is None:
            return []
        rows = self._datasets.iter_rows(examples.dataset_version_id, split=Split.TRAIN)
        answers = [text for row in islice(rows, _SAMPLE) if (text := _answer(row))]
        version = self._datasets.get_version(examples.dataset_version_id)
        categories = sorted(version.rows_by_category)
        found = [_form(answers)] if answers else []
        if categories:
            shown = ", ".join(f"“{name}”" for name in categories[:5])
            more = f" and {len(categories) - 5} more" if len(categories) > 5 else ""
            found.append(
                FitHint(
                    about="narrowness",
                    text=f"The examples have {len(categories)} "
                    f"{'category' if len(categories) == 1 else 'categories'}: {shown}{more}.",
                )
            )
        return found


def _state_of(result: OptionResult) -> tuple[FitOptionState, str]:
    option, run = result.option, result.run
    if option.switched_off:
        return FitOptionState.SWITCHED_OFF, option.not_tested or ""
    if option.broken:
        return FitOptionState.NO_RESULT, option.not_tested or ""
    if option.not_tested is not None:
        return FitOptionState.SKIPPED, option.not_tested
    if run is None or run.state is not RunState.SUCCEEDED or result.assessment is None:
        waiting = "" if run is None or run.is_finished else "It is not finished."
        return FitOptionState.NO_RESULT, result.problem or waiting
    return _judged(result.assessment), result.assessment.summary


def _judged(assessment: Assessment) -> FitOptionState:
    if assessment.passed:
        return FitOptionState.PASSES
    states = {rule.status for rule in assessment.rules if not rule.is_ok}
    if RuleStatus.FAILED in states:
        return FitOptionState.FAILS
    if RuleStatus.NOT_ENOUGH_CASES in states:
        return FitOptionState.TOO_FEW_CASES
    return FitOptionState.NO_RESULT


def _estimate(estimate: FitEstimate) -> FitEstimateFact:
    result, inputs = estimate.result, estimate.inputs
    break_even = result.break_even_with_training or result.break_even
    return FitEstimateFact(
        id=estimate.id or "",
        outcome=result.outcome,
        headline=result.headline,
        detail=result.detail,
        next_step=result.next_step,
        replaces=inputs.replaces.model if inputs.replaces else None,
        volume=inputs.volume,
        break_even=break_even.tokens if break_even else None,
        break_even_text=break_even.text if break_even else None,
        changed_since=estimate.changed_since,
    )


def _answer(row: DatasetRow) -> str:
    last = row.messages[-1] if row.messages else None
    return (last.content or "").strip() if last is not None and last.role == "assistant" else ""


def _form(answers: Sequence[str]) -> FitHint:
    """Whether the answers look alike. Measured on at most 300 training rows."""
    count = f"{len(answers):,}"
    fields = Counter(_fields(text) for text in answers)
    names, same = fields.most_common(1)[0]
    if names is not None and same >= 0.95 * len(answers):
        text = f"{same:,} of {count} answers are JSON with the same fields."
        return FitHint(about="form", text=text, suggests=FitAnswerForm.FIXED)
    different = len(set(answers))
    if len(answers) >= 5 * different and different <= _FEW_ANSWERS:
        text = f"{count} answers use only {different} different texts."
        return FitHint(about="form", text=text, suggests=FitAnswerForm.FIXED)
    lengths = sorted(len(text) for text in answers)
    return FitHint(
        about="form",
        text=f"Half of {count} answers have {lengths[len(lengths) // 2]:,} characters or fewer, "
        f"and the longest one has {lengths[-1]:,}.",
    )


def _fields(text: str) -> tuple[str, ...] | None:
    if not text.startswith("{"):
        return None
    try:
        found = json.loads(text)
    except ValueError:
        return None
    return tuple(sorted(found)) if isinstance(found, dict) else None
