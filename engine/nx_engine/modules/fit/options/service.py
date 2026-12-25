"""Test the cheaper options on one version of one test set, and read what came out (FIT-8)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from sqlalchemy import select

from nx_engine.contracts.catalogue import (
    Catalogue,
    CatalogueError,
    ModelEntry,
    ModelKind,
    ModelUse,
)
from nx_engine.contracts.cost import Activity, BudgetDecision, Cost, CostScope
from nx_engine.contracts.curation import Curation
from nx_engine.contracts.evaluation import (
    Assessment,
    Evaluation,
    EvaluationError,
    EvaluationRun,
    RunState,
    Subject,
    TestSet,
)
from nx_engine.contracts.fit import FitError
from nx_engine.contracts.pricing import (
    Money,
    Pricing,
    TokenMix,
    TokenPrice,
    TokenUsage,
    blend,
    token_cost,
)
from nx_engine.contracts.projects import ModelLine, Projects
from nx_engine.contracts.security import Audit
from nx_engine.core import db

from ..models import ComparisonRow
from .compare import Finding, FitOptionKind, Measured, compare
from .passages import PassageSearch
from .prompts import Prompt, PromptService, plain_prompt

#: The longest answer, and the room that a hosted model gets for reasoning (contracts/llm.py).
MOST_OUTPUT = 1_024
MOST_REASONING = 4_096
#: A model up to this size counts as small in the list of what to download (proposed).
SMALL_PARAMETERS = 10_000_000_000
_USUAL_MIX = TokenMix("0.8", "0.2")
_MOST_DOWNLOADS = 5


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelChoice:
    """A stock model that can be tested."""

    id: str
    name: str
    here: bool
    """Its files are on this computer, so a test costs nothing at a provider."""
    price: TokenPrice | None
    per_million: Money | None
    """At 80% input and 20% output, to sort the list."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Download:
    id: str
    name: str
    bytes: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Setup:
    """What can be tested for a line."""

    test_sets: tuple[TestSet, ...]
    models: tuple[ModelChoice, ...]
    downloads: tuple[Download, ...]
    """Small models that could be tested without any provider, once they are here."""
    has_passages: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Request:
    line_id: str
    test_set_id: str
    model_id: str
    """The model that does this work today."""
    prompt_id: str | None = None
    improved_prompt_id: str | None = None
    small_models: tuple[str, ...] = ()
    off: Mapping[FitOptionKind, str] = field(default_factory=dict)
    """The options that the user switched off, each with a reason."""
    question_tokens: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Option:
    """One option of a comparison. Without a run, ``not_tested`` says why."""

    key: str
    kind: FitOptionKind
    label: str
    model_id: str | None = None
    prompt_id: str | None = None
    not_tested: str | None = None
    switched_off: bool = False
    broken: bool = False
    """It should have been tested, but its run could not start."""
    downloads: tuple[Download, ...] = ()
    run_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Plan:
    options: tuple[Option, ...]
    test_set: TestSet
    prompt: str
    starts_plain: bool
    """There is no current prompt, so the app starts from a plain one."""
    most_cost: Money | None
    """The most that the providers can ask for all answers. None means not known."""
    cost_note: str
    budget: BudgetDecision


@dataclass(frozen=True, slots=True, kw_only=True)
class OptionResult:
    option: Option
    run: EvaluationRun | None = None
    assessment: Assessment | None = None
    problem: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Comparison:
    id: str
    line_id: str
    project_id: str
    created_at: datetime
    test_set_id: str
    test_set_name: str
    test_set_version: int
    newer_test_set: int | None
    """The version of the test set that is in use now, when it is another one."""
    results: tuple[OptionResult, ...]
    finding: Finding
    cancelled_at: datetime | None

    @property
    def is_running(self) -> bool:
        return any(one.run is not None and not one.run.is_finished for one in self.results)


class ComparisonService:
    def __init__(
        self,
        *,
        projects: Projects,
        pricing: Pricing,
        catalogue: Catalogue,
        evaluation: Evaluation,
        curation: Curation,
        cost: Cost,
        audit: Audit,
        prompts: PromptService,
        now: Callable[[], datetime],
        new_id: Callable[[], str],
    ) -> None:
        self._projects = projects
        self._pricing = pricing
        self._catalogue = catalogue
        self._evaluation = evaluation
        self._curation = curation
        self._cost = cost
        self._audit = audit
        self._prompts = prompts
        self._searches: dict[str, PassageSearch] = {}
        self._now = now
        self._new_id = new_id

    def go_on(self) -> None:
        """After a restart: offer the passages again, and start what had not started yet."""
        with db.read_session() as session:
            rows = session.scalars(
                select(ComparisonRow).where(ComparisonRow.cancelled_at.is_(None))
            ).all()
        for row in rows:
            options = _read_options(row)
            if any(one.kind is FitOptionKind.RETRIEVAL and one.run_id for one in options):
                self._offer_passages(row.project_id)
            if any(one.run_id is None and one.not_tested is None for one in options):
                self._start_runs(row.id)

    # --- what can be tested

    def setup(self, line_id: str) -> Setup:
        line = self._projects.get_line(line_id)
        entries = [
            entry
            for entry in self._catalogue.list_models(project_id=line.project_id)
            if entry.use is ModelUse.CHAT
        ]
        models = [self._choice(entry) for entry in entries]
        usable = [one for one in models if one.here or one.price is not None]
        return Setup(
            test_sets=tuple(self._evaluation.list_test_sets(line_id)),
            models=tuple(
                sorted(usable, key=lambda one: one.per_million.micros if one.per_million else -1)
            ),
            downloads=self._downloads(entries, {one.id for one in models if one.here}),
            has_passages=not self._search(line.project_id).is_empty(),
        )

    def _choice(self, entry: ModelEntry) -> ModelChoice:
        price = self._price(entry)
        return ModelChoice(
            id=entry.id,
            name=entry.name,
            here=self._is_here(entry),
            price=price,
            per_million=blend(price, _USUAL_MIX).per_million if price else None,
        )

    def _is_here(self, entry: ModelEntry) -> bool:
        if entry.kind is ModelKind.HOSTED:
            return False
        try:
            self._catalogue.local_files(entry.id)
        except CatalogueError:
            return False
        return True

    def _price(self, entry: ModelEntry) -> TokenPrice | None:
        """The dearest way of buying, because the estimate says what it costs at most."""
        now = self._now()
        for name in (entry.id, *entry.aliases):
            paths = self._pricing.paths(name, now)
            if paths:
                return max(paths, key=lambda price: blend(price, _USUAL_MIX).exact_micros)
        return None

    @staticmethod
    def _downloads(entries: Sequence[ModelEntry], here: set[str]) -> tuple[Download, ...]:
        small = [
            entry
            for entry in entries
            if entry.kind is ModelKind.OPEN_WEIGHTS
            and entry.id not in here
            and entry.parameters.value is not None
            and entry.parameters.value <= SMALL_PARAMETERS
        ]
        small.sort(key=lambda entry: (entry.parameters.value or 0, entry.id))
        return tuple(
            Download(id=entry.id, name=entry.name, bytes=entry.download_bytes.value)
            for entry in small[:_MOST_DOWNLOADS]
        )

    # --- what a comparison would do

    def plan(self, wanted: Request) -> Plan:
        """Which options are tested, which are not and why, and what it costs at most."""
        line = self._projects.get_line(wanted.line_id)
        test_set = self._evaluation.get_test_set(wanted.test_set_id)
        if test_set.line_id != line.id:
            raise FitError(
                "test_set_of_another_line",
                f"The test set “{test_set.name}” belongs to another model line.",
                "Choose a test set of this model line.",
            )
        for kind, reason in wanted.off.items():
            if not reason.strip():
                raise FitError(
                    "option_reason_needed",
                    f"The option “{_NAMES[kind]}” is switched off without a reason.",
                    "Write why it is not tested.",
                )
        prompt = self._prompt_of(line, wanted.prompt_id)
        improved = self._prompt_of(line, wanted.improved_prompt_id)
        options = self._options(line, wanted, prompt, improved)
        if all(one.not_tested is not None for one in options):
            raise FitError(
                "nothing_to_test",
                "No option is left to test.",
                "Switch on at least one option.",
            )
        text = prompt.text if prompt else plain_prompt(line)
        texts = {one.id: one.text for one in (prompt, improved) if one is not None}
        most, note = self._most_cost(options, wanted, line, test_set, text, texts)
        return Plan(
            options=options,
            test_set=test_set,
            prompt=text,
            starts_plain=prompt is None,
            most_cost=most,
            cost_note=note,
            budget=self._cost.check_budget(
                CostScope(
                    activity=Activity.EVALUATION, project_id=line.project_id, line_id=line.id
                ),
                most,
            ),
        )

    def _prompt_of(self, line: ModelLine, prompt_id: str | None) -> Prompt | None:
        if prompt_id is None:
            return None
        prompt = self._prompts.get(prompt_id)
        if prompt.line_id != line.id:
            raise FitError(
                "prompt_of_another_line",
                "This prompt belongs to another model line.",
                "Choose a prompt of this model line.",
            )
        return prompt

    def _options(
        self, line: ModelLine, wanted: Request, prompt: Prompt | None, improved: Prompt | None
    ) -> tuple[Option, ...]:
        today = self._catalogue.get_model(wanted.model_id)
        best_prompt = improved or prompt
        prompt_id = prompt.id if prompt else None

        def option(kind: FitOptionKind, **more: Any) -> Option:
            values: dict[str, Any] = {
                "key": kind.value,
                "label": f"{today.name}, {_NAMES[kind].lower()}",
                "model_id": today.id,
                "prompt_id": prompt_id,
            }
            return Option(kind=kind, **(values | more))

        found: list[Option] = [option(FitOptionKind.CURRENT_PROMPT)]
        if improved is None:
            missing = "There is no improved prompt yet. Write one, or let the app improve the current one."
            found.append(option(FitOptionKind.IMPROVED_PROMPT, prompt_id=None, not_tested=missing))
        elif prompt is not None and improved.id == prompt.id:
            same = "The improved prompt is the same as the current one."
            found.append(option(FitOptionKind.IMPROVED_PROMPT, not_tested=same))
        else:
            found.append(option(FitOptionKind.IMPROVED_PROMPT, prompt_id=improved.id))
        for model_id in dict.fromkeys(wanted.small_models):
            entry = self._catalogue.get_model(model_id)
            if entry.id == today.id:
                raise FitError(
                    "small_model_is_todays",
                    f"{entry.name} already does this work today.",
                    "Choose a smaller or cheaper model.",
                )
            found.append(
                option(
                    FitOptionKind.SMALL_MODEL,
                    key=f"{FitOptionKind.SMALL_MODEL.value}:{entry.id}",
                    label=entry.name,
                    model_id=entry.id,
                    prompt_id=best_prompt.id if best_prompt else None,
                )
            )
        if not wanted.small_models:
            found.append(self._no_small_model(line))
        if self._search(line.project_id).is_empty():
            nothing = "There are no documents for retrieval. Add sources and cut them into chunks."
            found.append(option(FitOptionKind.RETRIEVAL, not_tested=nothing))
        else:
            found.append(option(FitOptionKind.RETRIEVAL))
        return tuple(
            replace(one, not_tested=wanted.off[one.kind].strip(), switched_off=True)
            if one.kind in wanted.off
            else one
            for one in found
        )

    def _no_small_model(self, line: ModelLine) -> Option:
        setup = self.setup(line.id)
        reason = "No smaller stock model was chosen."
        if not any(one.here for one in setup.models):
            reason += " None is on this computer. Download one to test it without a provider."
        return Option(
            key=FitOptionKind.SMALL_MODEL.value,
            kind=FitOptionKind.SMALL_MODEL,
            label=_NAMES[FitOptionKind.SMALL_MODEL],
            not_tested=reason,
            downloads=setup.downloads,
        )

    def _most_cost(
        self,
        options: Sequence[Option],
        wanted: Request,
        line: ModelLine,
        test_set: TestSet,
        text: str,
        texts: Mapping[str, str],
    ) -> tuple[Money | None, str]:
        """What the providers can ask at most. The budget holds the real cost of each call."""
        amounts: list[Money] = []
        for one in options:
            if one.not_tested is not None or one.model_id is None:
                continue
            entry = self._catalogue.get_model(one.model_id)
            if self._is_here(entry):
                continue
            price = self._price(entry)
            if price is None:
                return None, f"The price book has no price for {entry.name}."
            if wanted.question_tokens is None:
                return None, "Enter how long a question is, and the app works out the cost."
            prompt = texts.get(one.prompt_id or "", text)
            tokens = wanted.question_tokens + len(prompt)  # a token has at least one character
            if one.kind is FitOptionKind.RETRIEVAL:
                tokens += self._search(line.project_id).longest_tokens()
            cases = test_set.open_cases
            usage = TokenUsage(tokens * cases, (MOST_OUTPUT + MOST_REASONING) * cases, 0, 0, cases)
            amounts.append(token_cost(price, usage).amount.rounded())
        currencies = {amount.currency for amount in amounts}
        if len(currencies) > 1:
            return None, "The models are priced in different currencies, so there is no sum."
        if not amounts:
            return Money.zero("USD"), "Nothing is sent to a provider."
        total = amounts[0]
        for amount in amounts[1:]:
            total += amount
        note = (
            f"This is for {test_set.open_cases:,} cases and each option, if every answer has the "
            "full length. A model as judge costs extra."
        )
        return total, note

    # --- a comparison

    def start(self, wanted: Request, *, seen_cost: Money | None, cost_is_known: bool) -> Comparison:
        """Start one run for each option, all on the same version of the test set."""
        line = self._projects.require_writable(wanted.line_id)
        plan = self.plan(wanted)
        self._check_seen(plan, seen_cost, cost_is_known=cost_is_known)
        if not plan.budget.allowed:
            raise FitError(
                "budget", plan.budget.reason, plan.budget.next_step or "Ask for a higher budget."
            )
        prompt_id = wanted.prompt_id
        if prompt_id is None:
            prompt_id = self._prompts.plain(line.id).id
        options = [
            replace(one, prompt_id=prompt_id)
            if one.prompt_id is None and one.not_tested is None
            else one
            for one in plan.options
        ]
        comparison_id = self._new_id()
        tested = [one for one in options if one.not_tested is None]
        with db.session() as session:
            session.add(
                ComparisonRow(
                    id=comparison_id,
                    project_id=line.project_id,
                    line_id=line.id,
                    created_at=self._now(),
                    test_set_id=plan.test_set.id,
                    test_set_name=plan.test_set.name,
                    test_set_version=plan.test_set.version,
                    options=[_write_option(one) for one in options],
                )
            )
            self._audit.record(
                "fit.comparison_started",
                "fit_comparison",
                comparison_id,
                {
                    "line_id": line.id,
                    "test_set_id": plan.test_set.id,
                    "test_set_version": plan.test_set.version,
                    "tested": ", ".join(one.key for one in tested)[:300],
                    "switched_off": ", ".join(one.key for one in options if one.switched_off),
                },
                project_id=line.project_id,
                session=session,
            )
        self._start_runs(comparison_id)
        return self.get(comparison_id)

    @staticmethod
    def _check_seen(plan: Plan, seen_cost: Money | None, *, cost_is_known: bool) -> None:
        if plan.most_cost is None:
            if cost_is_known:
                raise FitError("cost_not_known", plan.cost_note, "Confirm it first.", status=409)
            return
        if plan.most_cost.total_picos and plan.most_cost != seen_cost:
            raise FitError(
                "cost_not_seen",
                f"This can cost {plan.most_cost.show()} at outside providers. {plan.cost_note}",
                "Look at the cost, then start the test again.",
                status=409,
            )

    def _start_runs(self, comparison_id: str) -> None:
        """Each run has a fixed key, so a second call never starts a second run."""
        row = self._row(comparison_id)
        options = _read_options(row)
        for place, one in enumerate(options):
            if one.run_id is not None or one.not_tested is not None:
                continue
            try:
                run = self._evaluation.run(
                    row.test_set_id,
                    self._subject(one, row.project_id),
                    test_set_version=row.test_set_version,
                    trigger="Fit check: test of the cheaper options",
                    idempotency_key=f"fit:{comparison_id}:{one.key}",
                )
                options[place] = replace(one, run_id=run.id)
            except (EvaluationError, CatalogueError, FitError) as problem:
                reason = f"It could not start. {problem.detail} {problem.next_step}"
                options[place] = replace(one, not_tested=reason, broken=True)
        with db.session() as session:
            saved = session.get(ComparisonRow, comparison_id)
            if saved is not None:
                saved.options = [_write_option(one) for one in options]

    def _subject(self, option: Option, project_id: str) -> Subject:
        entry = self._catalogue.get_model(option.model_id or "")
        prompt = self._prompts.get(option.prompt_id or "").text
        if option.kind is FitOptionKind.RETRIEVAL:
            provider = self._offer_passages(project_id)
            return Subject.with_retrieval(entry.id, provider, prompt=prompt, label=option.label)
        if option.kind is FitOptionKind.SMALL_MODEL:
            make = Subject.hosted_model if entry.kind is ModelKind.HOSTED else Subject.stock_model
            return replace(make(entry.id, label=option.label), prompt=prompt)
        return Subject.with_prompt(entry.id, prompt, label=option.label)

    def _search(self, project_id: str) -> PassageSearch:
        """One for each project, so that its index is made only once."""
        return self._searches.setdefault(project_id, PassageSearch(project_id, self._curation))

    def _offer_passages(self, project_id: str) -> str:
        name = f"fit:{project_id}"
        self._evaluation.register_passage_provider(name, self._search(project_id))
        return name

    # --- reading

    def get(self, comparison_id: str) -> Comparison:
        return self._read(self._row(comparison_id))

    def latest(self, line_id: str) -> Comparison | None:
        """The newest comparison. The verdict reads its results from here, without any step
        of a user in between."""
        found = self.of_line(line_id, limit=1)
        return found[0] if found else None

    def of_line(self, line_id: str, limit: int = 50) -> Sequence[Comparison]:
        query = select(ComparisonRow).where(ComparisonRow.line_id == line_id)
        with db.read_session() as session:
            rows = session.scalars(query.order_by(ComparisonRow.id.desc()).limit(limit)).all()
        return [self._read(row) for row in rows]

    def cancel(self, comparison_id: str) -> Comparison:
        """Stop what still runs. Finished options keep their results."""
        found = self.get(comparison_id)
        running = [one.run for one in found.results if one.run and not one.run.is_finished]
        if not running:
            return found
        with db.session() as session:
            row = session.get(ComparisonRow, comparison_id)
            if row is not None:
                row.cancelled_at = self._now()
            self._audit.record(
                "fit.comparison_cancelled",
                "fit_comparison",
                comparison_id,
                {"line_id": found.line_id, "stopped": len(running)},
                project_id=found.project_id,
                session=session,
            )
        for run in running:
            self._evaluation.cancel_run(run.id)
        return self.get(comparison_id)

    def _row(self, comparison_id: str) -> ComparisonRow:
        with db.read_session() as session:
            row = session.get(ComparisonRow, comparison_id)
        if row is None:
            raise FitError(
                "comparison_not_found",
                "This comparison does not exist.",
                "Open the fit check of the model line and choose one from the list.",
                status=404,
            )
        return row

    def _read(self, row: ComparisonRow) -> Comparison:
        results = tuple(self._result(option) for option in _read_options(row))
        try:
            version = self._evaluation.get_test_set(row.test_set_id).version
        except EvaluationError:  # it was deleted. The results stay
            version = row.test_set_version
        return Comparison(
            id=row.id,
            line_id=row.line_id,
            project_id=row.project_id,
            created_at=row.created_at,
            test_set_id=row.test_set_id,
            test_set_name=row.test_set_name,
            test_set_version=row.test_set_version,
            newer_test_set=version if version != row.test_set_version else None,
            results=results,
            finding=compare([tested for one in results if (tested := measured_of(one))]),
            cancelled_at=row.cancelled_at,
        )

    def _result(self, option: Option) -> OptionResult:
        if option.run_id is None:
            return OptionResult(option=option)
        try:
            run = self._evaluation.get_run(option.run_id)
        except EvaluationError as problem:
            return OptionResult(option=option, problem=problem.detail)
        if run.state is not RunState.SUCCEEDED:
            return OptionResult(option=option, run=run, problem=run.failure_reason)
        try:
            return OptionResult(
                option=option, run=run, assessment=self._evaluation.assess(option.run_id)
            )
        except EvaluationError as problem:
            return OptionResult(option=option, run=run, problem=problem.detail)


_NAMES = {
    FitOptionKind.CURRENT_PROMPT: "Current prompt",
    FitOptionKind.IMPROVED_PROMPT: "Improved prompt",
    FitOptionKind.SMALL_MODEL: "Smaller stock model",
    FitOptionKind.RETRIEVAL: "With retrieval",
}


def measured_of(result: OptionResult) -> Measured | None:
    """The numbers of a finished option. None while there is no result."""
    run = result.run
    if run is None or run.state is not RunState.SUCCEEDED or run.score is None:
        return None
    score, performance = run.score, run.performance
    cost = None
    if performance.cost_per_1000_cases_micros is not None and performance.currency is not None:
        cost = Money(performance.cost_per_1000_cases_micros, performance.currency)
    return Measured(
        key=result.option.key,
        kind=result.option.kind,
        label=result.option.label,
        cases=score.cases,
        passed=score.passed,
        errors=score.errors,
        rate=score.rate,
        low=score.interval.low if score.interval else None,
        high=score.interval.high if score.interval else None,
        passes=result.assessment.passed if result.assessment else None,
        cost=cost,
    )


def _write_option(option: Option) -> dict[str, Any]:
    return {
        "key": option.key,
        "kind": option.kind.value,
        "label": option.label,
        "model_id": option.model_id,
        "prompt_id": option.prompt_id,
        "not_tested": option.not_tested,
        "switched_off": option.switched_off,
        "broken": option.broken,
        "downloads": [[one.id, one.name, one.bytes] for one in option.downloads],
        "run_id": option.run_id,
    }


def _read_options(row: ComparisonRow) -> list[Option]:
    return [
        Option(
            key=saved["key"],
            kind=FitOptionKind(saved["kind"]),
            label=saved["label"],
            model_id=saved["model_id"],
            prompt_id=saved["prompt_id"],
            not_tested=saved["not_tested"],
            switched_off=saved["switched_off"],
            broken=saved.get("broken", False),
            downloads=tuple(
                Download(id=place[0], name=place[1], bytes=place[2]) for place in saved["downloads"]
            ),
            run_id=saved["run_id"],
        )
        for saved in row.options
    ]
