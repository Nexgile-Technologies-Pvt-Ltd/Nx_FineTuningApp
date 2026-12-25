"""From which volume on do own GPUs cost no more than each model that passes? (FIT-11)

A saving against the dearest model can vanish against a cheaper one. So every model that passed the
test set counts, each at the cheapest way of buying it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from fractions import Fraction

from nx_engine.contracts.catalogue import Catalogue, CatalogueError, ModelEntry, ModelUse
from nx_engine.contracts.evaluation import (
    Assessment,
    Evaluation,
    EvaluationError,
    EvaluationRun,
    RunState,
    SubjectKind,
    TestSet,
)
from nx_engine.contracts.pricing import (
    Blended,
    Pricing,
    TokenMix,
    TokenPrice,
    blend,
    round_half_even,
)
from nx_engine.contracts.projects import Projects
from nx_engine.core.types import Money

from ..estimate import words
from ..estimate.calculate import Calculator, ServingFound, break_even_words
from ..estimate.inputs import FitEstimateInputs
from ..estimate.payback import break_even
from ..estimate.result import FitPrice
from ..options.service import Comparison
from .result import FitLeftOutModel, FitRival, FitRivals, FitRivalsOutcome

_MOST_RUNS = 200
_MOST_NAMES = 3
#: A tuned version is what the chart is for, and no rival of itself.
_KINDS = (
    SubjectKind.PROMPT,
    SubjectKind.STOCK_MODEL,
    SubjectKind.HOSTED_MODEL,
    SubjectKind.RETRIEVAL,
)


@dataclass(slots=True)
class _Tested:
    """What the runs of one model say, on the version of the test set that is in use."""

    model_id: str
    name: str
    passing: list[EvaluationRun] = field(default_factory=list)
    with_documents: list[EvaluationRun] = field(default_factory=list)
    """Passes only with passages from the documents."""
    why_not: str = ""

    @property
    def result(self) -> str:
        best = max(self.passing, key=lambda run: (run.score.rate or 0) if run.score else 0)
        return _score(best)


@dataclass(frozen=True, slots=True)
class _Priced:
    price: TokenPrice
    blended: Blended


class RivalService:
    def __init__(
        self,
        *,
        projects: Projects,
        evaluation: Evaluation,
        catalogue: Catalogue,
        pricing: Pricing,
        calculator: Calculator,
        latest_comparison: Callable[[str], Comparison | None],
        current_use: Callable[[str, str | None], tuple[int | None, str]],
        now: Callable[[], datetime],
    ) -> None:
        self._projects = projects
        self._evaluation = evaluation
        self._catalogue = catalogue
        self._pricing = pricing
        self._calculator = calculator
        self._latest_comparison = latest_comparison
        self._current_use = current_use
        self._now = now

    def compare(self, line_id: str, given: FitEstimateInputs) -> FitRivals:
        """Work it out and save nothing."""
        line = self._projects.get_line(line_id)
        now = self._now()
        found = self._calculator.serving(given, now)
        test_set = test_set_of(self._evaluation, line_id, self._latest_comparison(line_id))
        tested = self._tested(line_id, test_set) if test_set else []
        mix = TokenMix(
            given.input_share,
            1 - given.input_share,
            given.cached_share_of_input,
            given.typical_input_tokens,
        )
        entries = {
            entry.id: entry for entry in self._catalogue.list_models(project_id=line.project_id)
        }

        rivals: list[tuple[Fraction, FitRival]] = []
        left_out: list[FitLeftOutModel] = []
        for one in tested:
            entry = entries.get(one.model_id)
            name = entry.name if entry else one.name
            if not one.passing:
                left_out.append(FitLeftOutModel(name=name, passes=False, reason=_why_not(one)))
                continue
            priced, reason = self._cheapest(one.model_id, entry, mix, found.currency, now)
            if priced is None:
                left_out.append(FitLeftOutModel(name=name, passes=True, reason=reason))
                continue
            rival = _rival(one, name, priced, found)
            if rival is not None:
                rivals.append((priced.blended.exact_micros, rival))
        # the cheapest one is the hardest to beat
        rivals.sort(key=lambda pair: (pair[0], pair[1].model_id))
        volume, note = self._current_use(line_id, given.task)
        untested = self._cheaper(entries.values(), tested, rivals, mix, found.currency, now)
        return _told(
            FitRivals(
                outcome=FitRivalsOutcome.NOTHING_TO_COMPARE,
                headline="",
                action=None,
                test_set=f"“{test_set.name}”, version {test_set.version}" if test_set else None,
                cases=test_set.open_cases if test_set else 0,
                currency=found.currency,
                gpu=found.price,
                gpus=found.serving.at_least,
                rivals=[rival for _, rival in rivals],
                left_out=sorted(left_out, key=lambda one: (not one.passes, one.name)),
                question=found.question,
                notes=[*_notes(found), *untested],
                current_volume=volume,
                current_note=note,
                planned_volume=given.volume,
            )
        )

    # --- which models pass

    def _tested(self, line_id: str, test_set: TestSet) -> list[_Tested]:
        """Each model that has a run on this test set. A model passes when one of its prompts does."""
        found: dict[str, _Tested] = {}
        older: dict[str, EvaluationRun] = {}
        for run in self._evaluation.list_runs(line_id, limit=_MOST_RUNS):
            model_id = run.subject.model_id
            if run.test_set_id != test_set.id or model_id is None or run.subject.kind not in _KINDS:
                continue
            if run.test_set_version != test_set.version:
                older.setdefault(model_id, run)
                continue
            one = found.setdefault(model_id, _Tested(model_id, run.subject.label))
            assessment, problem = self._assess(run)
            if assessment is None or not assessment.passed:
                # the newest run comes first, so its reason stays
                one.why_not = one.why_not or _failed(run, assessment, problem)
            elif run.subject.kind is SubjectKind.RETRIEVAL:
                one.with_documents.append(run)
            else:
                one.passing.append(run)
        for model_id, run in older.items():
            if model_id not in found:
                why = (
                    f"It was tested on version {run.test_set_version} of the test set, and version "
                    f"{test_set.version} is in use now."
                )
                found[model_id] = _Tested(model_id, run.subject.label, why_not=why)
        return list(found.values())

    def _assess(self, run: EvaluationRun) -> tuple[Assessment | None, str]:
        if run.state is not RunState.SUCCEEDED:
            waiting = "Its test is not finished."
            return None, (run.failure_reason or "Its test failed.") if run.is_finished else waiting
        try:
            return self._evaluation.assess(run.id), ""
        except EvaluationError as problem:
            return None, problem.detail

    # --- what they cost

    def _cheapest(
        self, model_id: str, entry: ModelEntry | None, mix: TokenMix, currency: str, now: datetime
    ) -> tuple[_Priced | None, str]:
        paths: Sequence[TokenPrice] = ()
        for name in (model_id, *(entry.aliases if entry else ())):
            paths = self._pricing.paths(name, now)
            if paths:
                break
        if not paths:
            return None, self._no_price(model_id)
        usable = [
            _Priced(price, blend(price, mix)) for price in paths if price.currency == currency
        ]
        if not usable:
            return None, (
                f"Its price is in {paths[0].currency}, and the GPUs are in {currency}. The app does "
                "not convert currencies."
            )
        return min(usable, key=lambda one: (one.blended.exact_micros, one.price.id)), ""

    def _no_price(self, model_id: str) -> str:
        try:
            self._catalogue.local_files(model_id)
        except CatalogueError:
            return "The price book has no price for it. Add one with its source."
        return (
            "It runs on this computer, so it has no price for each token. It needs GPUs just like a "
            "tuned model."
        )

    def _cheaper(
        self,
        entries: Iterable[ModelEntry],
        tested: Sequence[_Tested],
        rivals: Sequence[tuple[Fraction, FitRival]],
        mix: TokenMix,
        currency: str,
        now: datetime,
    ) -> list[str]:
        """Models that nobody tested, and that would be harder to beat than all of these."""
        if not rivals:
            return []
        known = {one.model_id for one in tested}
        names: list[tuple[Fraction, str]] = []
        for entry in entries:
            if entry.id in known or entry.use is not ModelUse.CHAT:
                continue
            priced, _ = self._cheapest(entry.id, entry, mix, currency, now)
            if priced is not None and priced.blended.exact_micros < rivals[0][0]:
                names.append((priced.blended.exact_micros, entry.name))
        if not names:
            return []
        names.sort()
        shown = ", ".join(name for _, name in names[:_MOST_NAMES])
        more = f" and {len(names) - _MOST_NAMES} more" if len(names) > _MOST_NAMES else ""
        return [f"These cost even less and were not tested on this test set: {shown}{more}."]


def test_set_of(
    evaluation: Evaluation, line_id: str, comparison: Comparison | None
) -> TestSet | None:
    """The test set of the newest comparison, or else the largest one, in the version in use."""
    if comparison is not None:
        try:
            return evaluation.get_test_set(comparison.test_set_id)
        except EvaluationError:  # it was deleted
            pass
    sets = evaluation.list_test_sets(line_id)
    return max(sets, key=lambda one: (one.open_cases, one.id), default=None)


def _score(run: EvaluationRun) -> str:
    return f"{run.score.passed:,} of {run.score.cases:,} cases" if run.score else ""


def _failed(run: EvaluationRun, assessment: Assessment | None, problem: str) -> str:
    if assessment is None:
        return problem
    return f"It has {_score(run)}. {assessment.summary}" if run.score else assessment.summary


def _why_not(one: _Tested) -> str:
    if one.with_documents:
        return (
            f"It passes only with your documents, with {_score(one.with_documents[0])}. These make "
            "each question longer, so its price for a task is not known."
        )
    return one.why_not


def _rival(one: _Tested, name: str, priced: _Priced, found: ServingFound) -> FitRival | None:
    needed = break_even(priced.blended.exact_micros, found.serving)
    if needed is None:  # the price of a GPU is not known
        return None
    price = priced.price
    text = break_even_words(needed)
    return FitRival(
        model_id=one.model_id,
        name=name,
        tested=one.result,
        price=FitPrice(
            price_id=price.id,
            text=f"{price.model}, {price.path.provider}",
            amount=Money(
                amount_micros=round_half_even(priced.blended.exact_micros), currency=price.currency
            ),
            per="1M tokens",
            source_url=price.source_url,
            read_on=price.read_on,
            notes=list(priced.blended.used),
        ),
        break_even=text,
        more_gpus=needed.gpus is not None and needed.gpus > found.serving.at_least,
    )


def _notes(found: ServingFound) -> list[str]:
    notes = ["Training, staff and prompt caching are left out. Each of them moves the bars up."]
    if found.serving.tokens_per_second is None:
        gpus = words.gpus(found.serving.at_least)
        notes.append(f"Nobody has measured yet whether {gpus} can carry these volumes.")
    return notes


def _told(found: FitRivals) -> FitRivals:
    """The finding, and what to do about it. The cheapest model that passes decides (FIT-11)."""

    def say(outcome: FitRivalsOutcome, headline: str, action: str | None) -> FitRivals:
        return found.model_copy(update={"outcome": outcome, "headline": headline, "action": action})

    if found.gpu is None:
        question = found.question
        return say(
            FitRivalsOutcome.GPU_PRICE_UNKNOWN,
            question.text if question else "What does one GPU cost in an hour?",
            question.next_step if question else None,
        )
    if not found.rivals:
        return say(FitRivalsOutcome.NOTHING_TO_COMPARE, *_nothing(found))
    hardest = found.rivals[0]
    needed = hardest.break_even.tokens
    if needed is None:
        return say(
            FitRivalsOutcome.NEVER,
            f"{hardest.name} is cheaper at every volume, so own GPUs never pay back against it",
            f"Send this task to {hardest.name}, or find a cheaper GPU.",
        )
    if needed == 0:
        headline = "Own GPUs pay from the first token, because they cost nothing here"
        return say(FitRivalsOutcome.PAYS, headline, None)
    headline = (
        f"{hardest.name} is the hardest to beat: own GPUs cost no more from "
        f"{words.tokens(needed)} tokens a month"
    )
    volume = found.planned_volume
    if volume is None:
        action = "Enter how many tokens this task uses in a month."
        return say(FitRivalsOutcome.VOLUME_UNKNOWN, headline, action)
    if volume < needed:
        action = f"Do not tune to save money. This task has {words.tokens(volume)}."
        return say(FitRivalsOutcome.BELOW, headline, action)
    return say(FitRivalsOutcome.PAYS, headline, None)


def _nothing(found: FitRivals) -> tuple[str, str]:
    if any(one.passes for one in found.left_out):
        return (
            "The models that pass have no price to compare with",
            "Add their prices to the price book.",
        )
    if found.left_out:
        return (
            "No model passes the test yet",
            "Test a better prompt or a larger model. Without a model that passes, the task or the "
            "test may be the problem.",
        )
    return "No model has been tested yet", "Test the cheaper options on the test set."
