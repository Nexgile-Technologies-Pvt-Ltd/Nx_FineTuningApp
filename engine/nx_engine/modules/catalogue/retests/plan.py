"""What can be tested for a model line, and what that costs. Nothing starts here."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from itertools import chain
from typing import Protocol

from nx_engine.contracts.catalogue import (
    CatalogueError,
    FetchEstimate,
    LicenceDecision,
    LocalModel,
    ModelEntry,
    ModelKind,
    ModelUse,
    Purpose,
    RunsHere,
    RunsHereAnswer,
)
from nx_engine.contracts.compute import LOCAL_TARGET_ID, Compute, ComputeError
from nx_engine.contracts.cost import Cost, CostFilter, GroupBy
from nx_engine.contracts.datasets import DatasetRow, Datasets, DatasetsError
from nx_engine.contracts.evaluation import (
    AnswersNotGradedError,
    Evaluation,
    EvaluationRun,
    RunState,
    TestSet,
    TestSetKind,
)
from nx_engine.contracts.fit import Fit
from nx_engine.contracts.registry import Registry, Version, trained_version
from nx_engine.contracts.training import RunSpec, Training
from nx_engine.core.errors import AppError, ConflictError, NotFoundError
from nx_engine.core.types import Money
from nx_engine.modules.catalogue.weights.loads import Load

from .lengths import NotCountedError, count
from .records import RetestCost, RetestModel, RetestStep, RetestTokens, RetestTraining
from .same_training import NotRepeatableError, longest_limit, rows_of, stages_of, with_base


class RetestNotPossibleError(ConflictError):
    code = "catalogue.retest_not_possible"


class RetestNotFoundError(NotFoundError):
    code = "catalogue.retest_not_found"

    def __init__(self) -> None:
        super().__init__(
            "There is no such test.", next_step="Open the model line, and choose a test."
        )


class Models(Protocol):
    """What this part needs from the catalogue around it."""

    def get_model(self, model_id: str) -> ModelEntry: ...

    def all_models(
        self, *, project_id: str | None = None
    ) -> list[tuple[ModelEntry, str | None]]: ...

    def preview_check(
        self,
        model_id: str,
        purpose: Purpose,
        *,
        project_id: str | None = None,
        line_id: str | None = None,
    ) -> LicenceDecision: ...

    def runs_here(self, model_id: str) -> RunsHereAnswer: ...

    def local_files(self, model_id: str, *, to_train: bool = False) -> LocalModel: ...

    def fetch_estimate(self, model_id: str) -> FetchEstimate: ...

    def check_download(self, model_id: str) -> None: ...

    def start_download(self, model_id: str) -> Load: ...

    def download(self, load_id: str) -> Load: ...

    def cancel_download(self, load_id: str) -> Load: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class Neighbours:
    """The other modules. They use the catalogue themselves, so they are asked for only when they
    are needed."""

    registry: Callable[[], Registry]
    evaluation: Callable[[], Evaluation]
    training: Callable[[], Training]
    datasets: Callable[[], Datasets]
    compute: Callable[[], Compute]
    cost: Callable[[], Cost]
    fit: Callable[[], Fit]


@dataclass(frozen=True, slots=True, kw_only=True)
class Subject:
    """The model line as it is now."""

    live: Version
    test_set: TestSet

    @property
    def base_id(self) -> str:
        return self.live.base.model_id


class Planner:
    def __init__(self, models: Models, others: Neighbours) -> None:
        self._models = models
        self._others = others

    # --- the model line --------------------------------------------------------

    def subject(self, line_id: str) -> Subject:
        """The live version and the test set that decides about its releases."""
        live = self._others.registry().live(line_id)
        if live is None:
            raise RetestNotPossibleError(
                "No version of this model line answers real users, so there is nothing to compare.",
                next_step="Release a version first.",
            )
        test_set = self._deciding(line_id, live)
        if test_set is None:
            raise RetestNotPossibleError(
                "This model line has no test set, so nobody can say which model is better.",
                next_step="Make a test set in “Evaluation”.",
            )
        return Subject(live=live, test_set=test_set)

    def _deciding(self, line_id: str, live: Version) -> TestSet | None:
        evaluation = self._others.evaluation()
        decided = evaluation.gate(live.id).test_set_id
        sets = [
            one for one in evaluation.list_test_sets(line_id) if one.kind is TestSetKind.QUALITY
        ]
        return next((one for one in sets if one.id == decided), sets[0] if sets else None)

    # --- the models --------------------------------------------------------------

    def offered(self, subject: Subject) -> tuple[list[ModelEntry], int]:
        """New base models that this line may use, and how many are left out because their terms
        or a rule say no."""
        found, left_out = [], 0
        old = self._names_of(subject.base_id)
        for entry, blocked in self._models.all_models(project_id=subject.live.project_id):
            if entry.kind not in (ModelKind.OPEN_WEIGHTS, ModelKind.IMPORTED):
                continue
            if entry.use is ModelUse.EMBEDDING or entry.id in old:
                continue
            if blocked is None and self._may_use(entry.id, subject):
                found.append(entry)
            else:
                left_out += 1
        return sorted(found, key=lambda one: one.name.casefold()), left_out

    def _names_of(self, model_id: str) -> set[str]:
        try:
            entry = self._models.get_model(model_id)
        except CatalogueError:
            return {model_id}
        return {model_id, entry.id, *entry.aliases}

    def name_of(self, model_id: str) -> str:
        try:
            return self._models.get_model(model_id).name
        except CatalogueError:
            return model_id

    def size_of(self, model_id: str) -> int | None:
        try:
            return self._models.get_model(model_id).parameters.value
        except CatalogueError:
            return None

    def _may_use(self, model_id: str, subject: Subject) -> bool:
        live = subject.live
        return self._models.preview_check(
            model_id, Purpose.BASE, project_id=live.project_id, line_id=live.line_id
        ).allowed

    def prepare(self, subject: Subject, model_id: str, *, tune: bool) -> RetestModel:
        """One model as it goes into a test. What cannot be tested says so from the start."""
        offered, _ = self.offered(subject)
        entry = next((one for one in offered if one.id == model_id), None)
        if entry is None:
            raise RetestNotPossibleError(
                f"The model “{model_id}” is not offered for this model line.",
                next_step="Choose models from the list. It leaves out what the terms do not allow.",
            )
        if reason := self._why_not_here(entry):
            return RetestModel(
                model_id=entry.id,
                model_name=entry.name,
                step=RetestStep.DONE,
                not_tested=reason,
                not_tuned=reason if tune else None,
            )
        found = RetestModel(model_id=entry.id, model_name=entry.name)
        if entry.use is ModelUse.PRETRAINED:
            found = found.model_copy(update={"not_tested": NOT_FOR_CHAT})
        return self.with_training(subject, found) if tune else found

    def _why_not_here(self, entry: ModelEntry) -> str | None:
        """Too large for this computer, or its files cannot be loaded now."""
        here = self._models.runs_here(entry.id)
        if here.result is RunsHere.NO:
            return here.reason
        try:
            self._models.check_download(entry.id)
        except (CatalogueError, AppError) as error:
            return f"{error.detail} {error.next_step}".strip()
        return None

    # --- the training ------------------------------------------------------------

    def with_training(self, subject: Subject, model: RetestModel) -> RetestModel:
        """The same training with this model: its length limit, its memory, its time, its cost. It
        is worked out again when the files are here, because only then its tokenizer is known."""
        try:
            tokens, spec = self.spec(subject, model.model_id)
        except NotRepeatableError as error:
            return model.model_copy(update={"not_tuned": str(error), "training": None})
        try:
            found = self._others.compute().estimate(
                spec.model_dump(mode="json", by_alias=True), spec.target.id or LOCAL_TARGET_ID
            )
        except ComputeError as error:
            reason = f"{error.detail} {error.next_step}".strip()
            return model.model_copy(update={"not_tuned": reason, "tokens": tokens})
        cost, currency = found.cost, found.cost.currency
        training = RetestTraining(
            fit=found.fit,
            headline=found.headline,
            low=_money(cost.low_micros, currency),
            high=_money(cost.high_micros, currency),
            low_seconds=found.time.low_seconds,
            high_seconds=found.time.high_seconds,
        )
        refusal = None
        if found.is_blocked:
            refusal = found.headline
            if found.suggestion is not None:
                refusal = f"{refusal} {found.suggestion.text}"
        return model.model_copy(
            update={"tokens": tokens, "training": training, "not_tuned": refusal}
        )

    def spec(self, subject: Subject, model_id: str) -> tuple[RetestTokens | None, RunSpec]:
        """The run file for this model. The first is None while its tokens cannot be counted."""
        trained = trained_version(subject.live, self._others.registry().get)
        was, stages = stages_of(trained, self._others.training())
        entry = self._models.get_model(model_id)
        new, old = self._files(model_id), self._files(subject.base_id)
        limit, tokens = longest_limit(stages), None
        if new is not None:
            try:
                tokens = count(self._rows(rows_of(stages)), new=new, old=old, limit=limit)
            except NotCountedError as error:
                raise NotRepeatableError(f"{entry.name} cannot be tuned. {error}") from error
            limit = tokens.limit
        room = entry.context_length.value
        if room is not None and limit > room:
            raise NotRepeatableError(
                f"The longest rows need {limit:,} tokens with {entry.name}, and it reads at most "
                f"{room:,}."
            )
        commit = new.revision if new is not None else entry.revision
        if commit is None:
            raise NotRepeatableError(f"Nobody knows the exact version of {entry.name}.")
        name = f"{subject.live.name} again, on {entry.name}"
        spec = with_base(was, stages, model_id=entry.id, commit=commit, limit=limit, name=name)
        return tokens, spec

    def is_here(self, model_id: str) -> bool:
        return self._files(model_id) is not None

    def _files(self, model_id: str) -> LocalModel | None:
        try:
            return self._models.local_files(model_id)
        except CatalogueError:
            return None

    def _rows(self, version_ids: Sequence[str]) -> Iterator[DatasetRow]:
        datasets = self._others.datasets()
        try:
            yield from chain.from_iterable(datasets.iter_rows(one) for one in version_ids)
        except DatasetsError as error:
            raise NotRepeatableError(
                f"The rows of the live version cannot be read. {error.detail}"
            ) from error

    # --- the cost ----------------------------------------------------------------

    def cost(self, subject: Subject, models: Sequence[RetestModel]) -> RetestCost:
        """From what the last test with this test set cost, and what `compute` says about the
        training. A part that nobody knows is named."""
        tests = sum(one.not_tested is None for one in models)
        tests += sum(one.training is not None and one.not_tuned is None for one in models)
        notes: list[str] = []
        each, seconds, note = self._one_test(subject)
        notes.append(note)
        low, high, complete = (
            _times(each, tests),
            _times(each, tests),
            each is not None or not tests,
        )
        low_seconds = high_seconds = None if seconds is None else seconds * tests
        for one in models:
            training = one.training
            if training is None or one.not_tuned is not None:
                continue
            low, high = _plus(low, training.low), _plus(high, training.high)
            if training.high is None:
                complete = False
                notes.append(f"Nobody knows yet what the training with {one.model_name} costs.")
            if low_seconds is not None and training.low_seconds is not None:
                low_seconds += training.low_seconds
            if high_seconds is not None:
                high_seconds = (
                    None if training.high_seconds is None else high_seconds + training.high_seconds
                )
        loads = [self._missing_bytes(one) for one in models if one.step is not RetestStep.DONE]
        known = [one for one in loads if one is not None]
        if len(known) < len(loads):
            notes.append("The size of a model that has to be loaded is not known.")
        return RetestCost(
            low=low,
            high=high,
            is_complete=complete and low is not None,
            notes=notes,
            download_bytes=sum(known) if len(known) == len(loads) else None,
            low_seconds=low_seconds,
            high_seconds=high_seconds,
        )

    def _missing_bytes(self, one: RetestModel) -> int | None:
        try:
            return self._models.fetch_estimate(one.model_id).missing_bytes
        except CatalogueError:
            return None

    def _one_test(self, subject: Subject) -> tuple[Money | None, int | None, str]:
        """The cost and the time of one test run, and where these come from."""
        test_set = subject.test_set
        cases = test_set.open_cases + test_set.blind_cases
        last = self._last_test(subject)
        if last is not None:
            done = last.cases_total or 1
            seconds = None
            if last.started_at and last.finished_at:
                spent = (last.finished_at - last.started_at).total_seconds()
                seconds = round(spent * cases / done)
            money = self._spent(last)
            if money is not None:
                amount = -(-money.amount_micros * cases // done)
                day = last.created_at.date().isoformat()
                return (
                    Money(amount_micros=amount, currency=money.currency),
                    seconds,
                    f"One test is counted as the test of {day} with the same cases.",
                )
        else:
            seconds = None
        try:
            judges = self._others.evaluation().judge_models(test_set.id)
        except AnswersNotGradedError as error:
            return None, seconds, f"The answers cannot be graded now. {error.detail}"
        paid = [one for one in judges if self._is_hosted(one)]
        if paid:
            return (
                None,
                seconds,
                (
                    "A judge at a provider grades the answers, and no test has shown yet what that "
                    "costs."
                ),
            )
        return (
            Money(amount_micros=0, currency="USD"),
            seconds,
            ("The tests run on this computer, and no judge has to be paid."),
        )

    def _last_test(self, subject: Subject) -> EvaluationRun | None:
        runs = self._others.evaluation().list_runs(subject.live.line_id)
        return next(
            (
                run
                for run in runs
                if run.state is RunState.SUCCEEDED
                and run.test_set_id == subject.test_set.id
                and run.cases_total
            ),
            None,
        )

    def _spent(self, run: EvaluationRun) -> Money | None:
        """What the ledger has for a run. None when it has nothing, or an entry without a price."""
        if run.job_id is None:
            return None
        found = self._others.cost().totals(GroupBy.NOTHING, CostFilter(job_id=run.job_id)).total
        if not found.entries or found.open_entries or len(found.amounts) > 1:
            return None
        if not found.amounts:
            return Money(amount_micros=0, currency="USD")
        money = found.amounts[0]
        return Money(amount_micros=-(-money.total_picos // 1_000_000), currency=money.currency)

    def _is_hosted(self, model_id: str) -> bool:
        try:
            return self._models.get_model(model_id).kind is ModelKind.HOSTED
        except CatalogueError:
            return True


NOT_FOR_CHAT = "It cannot chat before somebody tunes it, so only the tuned candidate is tested."


def _money(micros: int | None, currency: str | None) -> Money | None:
    if micros is None or currency is None:
        return None
    return Money(amount_micros=micros, currency=currency)


def _times(money: Money | None, count: int) -> Money | None:
    if money is None:
        return None
    return Money(amount_micros=money.amount_micros * count, currency=money.currency)


def _plus(one: Money | None, two: Money | None) -> Money | None:
    """None when a part is not known, or when the two are in different currencies."""
    if one is None or two is None:
        return None
    if one.amount_micros == 0:
        return two
    if two.amount_micros == 0:
        return one
    if one.currency != two.currency:
        return None
    return Money(amount_micros=one.amount_micros + two.amount_micros, currency=one.currency)
