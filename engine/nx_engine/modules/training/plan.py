"""What would happen, before anything starts.

The plan shows for each candidate whether it can start, what it needs and how long it takes,
and for all of them the order, the total time and whether the budget is enough (TRN-1).
Nothing is saved here.
"""

from __future__ import annotations

import heapq
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from nx_engine.contracts.catalogue import (
    Catalogue,
    CatalogueError,
    FetchEstimate,
    ModelEntry,
    ModelKind,
    ModelNotOnThisComputerError,
    ModelUse,
    Purpose,
)
from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    Compute,
    CostEstimate,
    Estimate,
    Gpu,
    GpuVendor,
    PackKind,
    PackState,
)
from nx_engine.contracts.compute import Target as ComputeTarget
from nx_engine.contracts.compute import TargetKind as ComputeTargetKind
from nx_engine.contracts.cost import Activity, Cost, CostScope
from nx_engine.contracts.datasets import (
    Datasets,
    DatasetsError,
    DatasetVersion,
    RowKind,
    Split,
    VersionState,
)
from nx_engine.contracts.fit import Fit, RunKind, StartDecision
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.training import (
    ON_A_SERVER,
    SMALL_VALIDATION_SET,
    AdapterType,
    Method,
    RunSpec,
    Target,
    TargetKind,
    TrainingError,
    dump_run_file,
    tuning_name,
)
from nx_engine.core import licence
from nx_engine.core.errors import AppError
from nx_engine.core.types import BigInt

from .apple import DPO, MLX_ADAPTER, ON_POLICY, REINFORCEMENT, check_mac, is_apple, mlx_problem
from .choices import CandidateChoice, LaunchChoices, Wish, build_spec, fill, given
from .data import contents_of, name_of
from .downloads import with_downloads
from .estimates import estimate
from .facts import Begin, DataShape, ModelShape, Part, first_method, listed
from .pairs import report_of, warnings_of
from .prepare import check_dataset
from .rules import FACTS, Recommendation, UnusualSetting, recommend, unusual
from .starts import FindStart, StartAdapter, check_start, require_adapter

_SMALL = 200_000_000
"""Parameters. Above this, training without a GPU would take days (proposed)."""

_TRIES = 8
"""Smaller models to look at when one does not fit (proposed)."""

TRAINABLE_KINDS = frozenset({ModelKind.OPEN_WEIGHTS, ModelKind.IMPORTED})
"""Models with weights on this computer or to download. An imported model is often the only one on
a computer without a network (#205)."""


class Answer(BaseModel):
    """Part of an answer of the API."""

    model_config = ConfigDict(frozen=True)


class PlanProblem(Answer):
    """Why something cannot start, and what to do."""

    code: str
    detail: str
    next_step: str


class MemoryPart(Answer):
    name: str
    label: str
    bytes: BigInt
    formula: str


class RunEstimate(Answer):
    """What a run was estimated to need when it started, kept with it (#14, dev168)."""

    memory: list[MemoryPart]
    memory_bytes: BigInt | None
    memory_limit_bytes: BigInt | None
    low_seconds: int | None
    high_seconds: int | None
    cost_low_micros: BigInt | None
    cost_high_micros: BigInt | None
    currency: str | None


def run_estimate(estimate: Estimate) -> RunEstimate:
    numbers = _numbers(estimate)
    return RunEstimate.model_validate({name: numbers[name] for name in RunEstimate.model_fields})


class SuggestedChange(Answer):
    text: str
    changes: Mapping[str, Any]
    """Field of the run file to its new value, such as `precision.weights_bits`."""


class WeightsChoice(Answer):
    """One row of the choice between 16, 8 and 4 bits (TRN-17)."""

    bits: int
    method_name: str
    weights_bytes: BigInt | None
    """None when nobody knows how large the model is."""
    saved_bytes: BigInt | None
    """Compared with 16 bits."""
    available: bool
    reason: str | None = None
    """Why it is not available here."""


class CandidatePlan(Answer):
    model_id: str
    model_name: str
    order: int | None
    """Its place in the queue, counted from 1. None when it cannot start."""
    can_start: bool
    can_override: bool = False
    """True when only the memory estimate stands in the way."""
    problems: list[PlanProblem]
    warnings: list[str]
    unusual: list[UnusualSetting] = []
    """Values outside their safe range. The start needs a confirmation of each."""
    run_file: str | None
    digest: str | None
    """Send it back to start exactly this."""
    weights: list[WeightsChoice]
    weights_bits: int
    fit: str | None = None
    headline: str | None = None
    memory: list[MemoryPart] = []
    memory_bytes: BigInt | None = None
    memory_limit_bytes: BigInt | None = None
    suggestion: SuggestedChange | None = None
    low_seconds: int | None = None
    high_seconds: int | None = None
    time_basis: str = "unknown"
    cost_low_micros: BigInt | None = None
    cost_high_micros: BigInt | None = None
    currency: str | None = None
    cost_basis: str = "unknown"
    must_download: bool = False
    """The base model is not on this computer. Its download is the first step of the run."""
    download_bytes: BigInt | None = None
    """What is missing. None when nobody knows, or when nothing is missing."""
    download_seconds: int | None = None
    """None until this computer has loaded something large."""


class BudgetAdvice(Answer):
    enough_for: int
    """How many of the candidates, in their order, the budget covers."""
    of: int
    detail: str
    next_step: str


class LaunchPlan(Answer):
    candidates: list[CandidatePlan]
    can_start: bool
    blocked: PlanProblem | None
    """Why none of them may start: the fit check of this model line says no (FIT-5)."""
    target_name: str
    at_the_same_time: int
    """How many of them can train at the same moment on this target."""
    low_seconds: int | None
    high_seconds: int | None
    """From the first start to the last end. None when one of them is unknown."""
    budget: BudgetAdvice | None
    """None when the budget is enough, or there is none."""
    train_rows: int
    validation_rows: int
    warnings: list[str]
    sample: bool


def problem_of(error: Exception) -> PlanProblem | None:
    """Every module raises errors with a code, a sentence and a next step. Others are bugs."""
    code, detail = getattr(error, "code", None), getattr(error, "detail", None)
    if not isinstance(code, str) or not isinstance(detail, str):
        return None
    return PlanProblem(
        code=code, detail=detail, next_step=getattr(error, "next_step", None) or "Try again."
    )


@dataclass(frozen=True, slots=True)
class ModelChoice:
    model: ModelEntry
    weights: list[WeightsChoice]
    here: bool
    blocked_reason: str | None
    mlx_reason: str | None
    """Why it cannot train on a Mac. A GPU server can still train it."""


@dataclass(frozen=True, slots=True)
class Options:
    models: list[ModelChoice]
    suggested: list[str]
    datasets: list[tuple[DatasetVersion, str | None]]
    """With the reason why a version cannot be trained on."""

    @property
    def dataset_version_id(self) -> str | None:
        """The one to begin with."""
        return self.first_with(RowKind.CHAT)

    def first_with(self, kind: RowKind) -> str | None:
        """The newest that has such rows and can be used."""
        for version, reason in self.datasets:
            if reason is None and kind in version.kinds:
                return version.id
        return None


def shape_of(version: DatasetVersion, datasets: Datasets) -> DataShape:
    """What the rules look at in a version."""
    return DataShape(
        version_id=version.id,
        name=name_of(version),
        kinds=tuple(version.kinds),
        contents=contents_of(version, datasets),
    )


class Planner:
    def __init__(
        self,
        *,
        catalogue: Catalogue,
        compute: Compute,
        cost: Cost,
        datasets: Datasets,
        fit: Fit,
        find_start: FindStart,
        graders_passed: Callable[[RunSpec, str, str], None] | None = None,
    ) -> None:
        self._graders_passed = graders_passed
        """Raises when graders of reinforcement tuning have not passed their test."""
        self._catalogue = catalogue
        self._compute = compute
        self._cost = cost
        self._datasets = datasets
        self._fit = fit
        self._find_start = find_start

    def plan(self, choices: LaunchChoices) -> LaunchPlan:
        """Raises only for what stops every candidate, such as a dataset that is a draft."""
        versions = [
            self._datasets.require_trainable(stage.dataset_version_id) for stage in choices.stages
        ]
        target = self.target(choices.target_id)
        start = (
            require_adapter(self._find_start(choices.start_from)) if choices.start_from else None
        )
        choices = fill(choices, self._advice(choices, versions, target, start))
        plans = [
            self._candidate(choices, candidate, versions, target, start)
            for candidate in choices.candidates
        ]
        # Those that are here do not wait for a download.
        ready = sorted(
            (n for n, plan in enumerate(plans) if plan.can_start),
            key=lambda n: plans[n].must_download,
        )
        for place, number in enumerate(ready, start=1):
            plans[number] = plans[number].model_copy(update={"order": place})
        lanes = lanes_of(target)
        started = [plans[n] for n in ready]
        may_start = self._fit.may_start(choices.line_id, RunKind.TUNE)
        blocked = self._blocked(may_start, target)
        warnings = list(may_start.notes)
        warnings += [text for version in versions if (text := validation_warning(version))]
        if len({plan.model_id for plan in started}) > 1:
            warnings.append(
                "Each model cuts text into tokens in its own way, so their losses cannot be "
                "compared with each other. Compare the models with a test set."
            )
        if is_apple(target) and choices.adapter.type is AdapterType.DORA:
            warnings.append(MLX_ADAPTER)
        for stage, version in zip(choices.stages, versions, strict=True):
            if stage.method.compares:
                warnings += warnings_of(name_of(version), report_of(version, self._datasets))
        if any(stage.method is Method.CONTINUED_PRETRAINING for stage in choices.stages):
            warnings.append(FACTS)
        unknown = [p.model_name for p in started if p.must_download and p.download_seconds is None]
        if unknown:
            warnings.append(
                f"The time does not contain the download of {' and '.join(unknown)}. The app "
                "knows how long that takes once this computer has downloaded something large."
            )
        low, high = with_downloads(
            total_time([plan.low_seconds for plan in started], lanes),
            total_time([plan.high_seconds for plan in started], lanes),
            [(plan.low_seconds, plan.download_seconds) for plan in started],
        )
        return LaunchPlan(
            candidates=plans,
            can_start=bool(ready) and blocked is None,
            blocked=blocked,
            target_name=target.name,
            at_the_same_time=min(lanes, max(1, len(ready))),
            low_seconds=low,
            high_seconds=high,
            budget=self._budget(choices, started, target),
            train_rows=sum(
                contents_of(version, self._datasets).rows_for(stage.method)
                for stage, version in zip(choices.stages, versions, strict=True)
            ),
            validation_rows=sum(v.rows_by_split.get(Split.VALIDATION, 0) for v in versions),
            warnings=warnings,
            sample=any(version.sample_data for version in versions),
        )

    def _blocked(self, may_start: StartDecision, target: ComputeTarget) -> PlanProblem | None:
        """What stops every candidate: the fit check of the line, the licence of a team server,
        or the add-on pack of this computer. The start asks again, because the plan can be old."""
        if not may_start.allowed:
            return PlanProblem(
                code=f"fit.{may_start.code}",
                detail=may_start.reason,
                next_step=may_start.next_step,
            )
        try:
            licence.need()
        except AppError as error:  # LicenceEndedError, LicenceNotValidError or ClockError
            return PlanProblem(code=error.code, detail=error.detail, next_step=error.next_step)
        if target.id != LOCAL_TARGET_ID:
            return None  # A server and the cluster bring their own pack.
        kind = PackKind.TRAINER_MLX if is_apple(target) else PackKind.TRAINER
        pack = next((one for one in self._compute.packs() if one.kind is kind), None)
        # While a newer version is installed, the one that is there still trains.
        if pack is None or (pack.installed_versions and pack.state is not PackState.DAMAGED):
            return None
        return PlanProblem(
            code="compute.pack_missing",
            detail=pack.reason or f"The add-on pack “{pack.name}” is not installed.",
            next_step=pack.next_step or "Open Compute, choose Add-on packs and install it.",
        )

    def _advice(
        self,
        choices: LaunchChoices,
        versions: Sequence[DatasetVersion],
        target: ComputeTarget,
        start: StartAdapter | None,
    ) -> Recommendation:
        return self._recommend(
            [
                (stage.method, version)
                for stage, version in zip(choices.stages, versions, strict=True)
            ],
            [one.model_id for one in choices.candidates],
            target,
            given(choices),
            start,
            choices.adapter.type,
        )

    def recommend(self, wish: Wish) -> Recommendation:
        """The method and the settings that fit this data, these models and this computer."""
        first, pairs = (
            self._datasets.get_version(version_id) if version_id else None
            for version_id in (wish.dataset_version_id, wish.preference_version_id)
        )
        target = self.target(wish.target_id)
        start = require_adapter(self._find_start(wish.start_from)) if wish.start_from else None
        parts: list[tuple[Method, DatasetVersion | None]] = []
        if first is not None or (pairs is None and start is None):
            shape = shape_of(first, self._datasets) if first else None
            parts.append((wish.method or first_method(shape), first))
        if pairs is not None or start is not None:
            # Without a first part only a method that needs none fits.
            method = wish.preference_method or (Method.DPO if parts or start else Method.ORPO)
            parts.append((method, pairs))
        advice = self._recommend(
            parts,
            wish.model_ids,
            target,
            wish.changed,
            start,
            wish.adapter_type or AdapterType.LORA,
        )
        if pairs is not None or is_apple(target):
            return advice
        pairs = next(
            (
                version
                for version in self._datasets.list_versions(project_id=wish.project_id)
                if RowKind.PREFERENCE in version.kinds
                and version.state is VersionState.FROZEN
                and version.line_id in (None, wish.line_id)
            ),
            None,
        )
        if pairs is None or advice.missing is not None:
            return advice
        note = (
            f"“{pairs.dataset_name}, version {pairs.number}” has pairs of a better and a worse "
            "answer. A second part can learn from them, and it often makes the answers better."
        )
        return advice.model_copy(update={"notes": [*advice.notes, note]})

    def _recommend(
        self,
        parts: Sequence[tuple[Method, DatasetVersion | None]],
        model_ids: Sequence[str],
        target: ComputeTarget,
        changed: Mapping[str, Any],
        start: StartAdapter | None,
        tuning: AdapterType,
    ) -> Recommendation:
        models = []
        for model_id in model_ids:
            try:
                model = self._catalogue.get_model(model_id)
            except CatalogueError:
                continue  # The plan says it, for this candidate.
            models.append(
                ModelShape(
                    name=model.name,
                    parameters=model.parameters.value,
                    context_length=model.context_length.value,
                    weights_bytes=model.weights_bytes(16),
                )
            )
        gpu = best_gpu(target.gpus)
        return recommend(
            [
                Part(method, shape_of(version, self._datasets) if version else None)
                for method, version in parts
            ],
            models,
            # Not the free memory, because that is another one every minute.
            gpu_bytes=(gpu.memory_total_bytes or 0) if gpu else None,
            changed=changed,
            begin=Begin(start.run_name, start.adapter) if start else None,
            tuning=tuning,
            on_a_mac=is_apple(target),
        )

    def options(self, project_id: str, line_id: str) -> Options:
        """What a user can choose for this model line. Models that cannot be a candidate are
        in the list too, with the reason."""
        target = self.target(LOCAL_TARGET_ID)
        models = self._models(project_id, line_id, target)
        datasets: list[tuple[DatasetVersion, str | None]] = []
        for version in self._datasets.list_versions(project_id=project_id):
            if version.line_id not in (None, line_id):
                continue
            try:
                self._datasets.require_trainable(version.id)
            except DatasetsError as error:
                datasets.append((version, error.detail))
            else:
                datasets.append((version, None))
        return Options(models=models, suggested=suggest(models, target), datasets=datasets)

    def _models(self, project_id: str, line_id: str, target: ComputeTarget) -> list[ModelChoice]:
        models = []
        for model in self._catalogue.list_models(project_id=project_id):
            if model.kind not in TRAINABLE_KINDS or model.use is not ModelUse.CHAT:
                continue
            decision = self._catalogue.licence_check(
                model.id, Purpose.BASE, project_id=project_id, line_id=line_id, only_look=True
            )
            blocked = None if decision.allowed else decision.reason
            folder, missing = None, None
            try:
                folder, missing = self._files(model)
            except CatalogueError as error:
                blocked = blocked or error.detail
            models.append(
                ModelChoice(
                    model=model,
                    weights=weights_choices(model, target),
                    here=missing is None,
                    blocked_reason=blocked,
                    mlx_reason=mlx_problem(model, folder),
                )
            )
        return models

    def target(self, target_id: str) -> ComputeTarget:
        for target in self._compute.targets():
            if target.id == target_id:
                return target
        raise TrainingError(
            "The computer or server that was chosen is not in the list any more.",
            code="training.target_not_found",
            next_step="Choose another one.",
        )

    def spec(
        self,
        choices: LaunchChoices,
        candidate: CandidateChoice,
        versions: Sequence[DatasetVersion],
        target: ComputeTarget,
        start: StartAdapter | None = None,
    ) -> tuple[RunSpec, ModelEntry]:
        model = self._catalogue.get_model(candidate.model_id)
        spec = build_spec(choices, candidate, model, versions, self._target_of(target, model))
        if start is not None:
            check_start(spec, start, model.name, choices.project_id)
        for number, stage in enumerate(spec.stages):
            check_dataset(stage, number, self._datasets)
        return spec, model

    def estimate(self, spec: RunSpec, target_id: str) -> Estimate:
        """Memory, disk, time and cost, for every method."""
        return estimate(self._compute, self._datasets, spec, target_id)

    def _target_of(self, target: ComputeTarget, model: ModelEntry) -> Target:
        """What the run file says about the place. It has no names or addresses."""
        if target.kind is not ComputeTargetKind.LOCAL:
            return Target(kind=TargetKind.SSH, id=target.id)
        gpu = best_gpu(target.gpus)
        if gpu is not None:
            apple = gpu.vendor is GpuVendor.APPLE
            return Target(kind=TargetKind.LOCAL_APPLE if apple else TargetKind.LOCAL_NVIDIA)
        check_mac(self._compute.probe().machine)
        size = model.parameters.value
        if size is not None and size <= _SMALL:
            return Target(kind=TargetKind.LOCAL_CPU)
        problem = next((g for g in target.gpus if g.problem), None)
        raise TrainingError(
            problem.problem
            if problem and problem.problem
            else "This computer has no GPU that can train a model of this size.",
            code="training.no_gpu",
            next_step=(problem.next_step if problem else None)
            or "Add a GPU server under Compute, and choose it here.",
        )

    def _candidate(
        self,
        choices: LaunchChoices,
        candidate: CandidateChoice,
        versions: Sequence[DatasetVersion],
        target: ComputeTarget,
        start: StartAdapter | None,
    ) -> CandidatePlan:
        bits = (candidate.precision or choices.precision).weights_bits
        problems: list[PlanProblem] = []
        warnings: list[str] = []
        name, model, spec = candidate.model_id, None, None
        estimate: Estimate | None = None
        download: FetchEstimate | None = None
        try:
            model = self._catalogue.get_model(candidate.model_id)
            name = model.name
            folder, download = self._files(model)
            decision = self._catalogue.licence_check(
                model.id,
                Purpose.BASE,
                project_id=choices.project_id,
                line_id=choices.line_id,
                only_look=True,
            )
            warnings += decision.warnings
            if not decision.allowed:
                problems.append(
                    PlanProblem(
                        code=f"catalogue.{decision.code.value}",
                        detail=decision.reason,
                        next_step=decision.next_step,
                    )
                )
            spec, _ = self.spec(choices, candidate, versions, target, start)
            if self._graders_passed is not None:
                self._graders_passed(spec, choices.project_id, choices.line_id)
            check_target(spec, model, folder)
            check_length(spec, model)
            estimate = self.estimate(spec, choices.target_id)
        except Exception as error:
            found = problem_of(error)
            if found is None:
                raise
            problems.append(found)
        blocked = estimate is not None and estimate.is_blocked and not candidate.override_reason
        can_override = blocked and not problems
        if blocked and estimate is not None:
            step = estimate.suggestion.text if estimate.suggestion else "Choose a smaller model."
            # Another model cannot go on from this adapter.
            smaller = (
                self._smaller(model, choices, candidate, versions, target)
                if model and start is None
                else None
            )
            if smaller:
                step += f" {smaller.name} is smaller, and fits with these settings."
            problems.append(
                PlanProblem(code="compute.does_not_fit", detail=estimate.headline, next_step=step)
            )
        return CandidatePlan(
            model_id=candidate.model_id,
            model_name=name,
            order=None,
            can_start=not problems,
            can_override=can_override,
            problems=problems,
            warnings=warnings,
            unusual=unusual(spec) if spec else [],
            run_file=dump_run_file(spec) if spec else None,
            digest=spec.digest if spec else None,
            weights=weights_choices(model, target),
            weights_bits=bits,
            must_download=download is not None,
            download_bytes=download.missing_bytes if download else None,
            download_seconds=_whole(download.seconds) if download else None,
            **(_numbers(estimate) if estimate else {}),
        )

    def _files(self, model: ModelEntry) -> tuple[Path | None, FetchEstimate | None]:
        """The folder of the model, or what still has to be downloaded. Raises when the model
        lacks something that training needs."""
        try:
            return self._catalogue.local_files(model.id, to_train=True).folder, None
        except ModelNotOnThisComputerError:
            return None, self._catalogue.fetch_estimate(model.id)

    def _smaller(
        self,
        model: ModelEntry,
        choices: LaunchChoices,
        candidate: CandidateChoice,
        versions: Sequence[DatasetVersion],
        target: ComputeTarget,
    ) -> ModelEntry | None:
        """The largest smaller model that fits with the same settings. Only for the advice."""
        size = model.parameters.value
        if size is None:
            return None
        chosen = {one.model_id for one in choices.candidates}
        others = [
            choice.model
            for choice in self._models(choices.project_id, choices.line_id, target)
            if choice.blocked_reason is None
            and not (choice.mlx_reason and is_apple(target))
            and choice.model.id not in chosen
            and (choice.model.parameters.value or size) < size
        ]
        others.sort(key=lambda other: -(other.parameters.value or 0))
        # Each try takes an estimate, and models of nearly the same size rarely fit.
        for other in others[:_TRIES]:
            try:
                one = candidate.model_copy(update={"model_id": other.id})
                spec, _ = self.spec(choices, one, versions, target)
                found = self.estimate(spec, choices.target_id)
            except Exception as error:
                if problem_of(error) is None:
                    raise
                continue
            if not found.is_blocked:
                return other
        return None

    def _budget(
        self, choices: LaunchChoices, started: Sequence[CandidatePlan], target: ComputeTarget
    ) -> BudgetAdvice | None:
        """Looks how many candidates fit into the budget, one after the other. This only
        warns. The money is held when a run really starts."""
        scope = scope_of(choices.project_id, choices.line_id)
        spent: Money | None = None
        for number, plan in enumerate(started):
            amount = upper_amount(plan.cost_high_micros, plan.currency, target)
            if amount is not None and spent is not None and amount.currency == spent.currency:
                amount = spent + amount
            decision = self._cost.check_budget(scope, amount, model=plan.model_id)
            if not decision.allowed:
                return BudgetAdvice(
                    enough_for=number,
                    of=len(started),
                    detail=decision.reason,
                    next_step=decision.next_step,
                )
            spent = amount or spent
        return None


def check_target(spec: RunSpec, model: ModelEntry, folder: Path | None) -> None:
    """Raises when this kind of computer has no such method, or cannot load the model (DSK-7)."""
    reinforcement = any(stage.method is Method.GRPO for stage in spec.stages)
    if reinforcement and spec.target.kind in ON_A_SERVER:
        raise TrainingError(
            "Reinforcement tuning runs on this computer in this version: the graders answer the "
            "worker through its run folder, and a GPU server has its own.",
            code="training.reinforcement_needs_this_computer",
            next_step="Choose this computer as the target.",
        )
    if spec.target.kind is not TargetKind.LOCAL_APPLE:
        return
    if reinforcement:
        raise TrainingError(
            f"Reinforcement tuning does not work on a Mac. {REINFORCEMENT.reason}",
            code="training.reinforcement_needs_nvidia",
            next_step="Train on a computer with an NVIDIA GPU, or train only the supervised part "
            "here.",
        )
    comparing = [stage.method.short_name for stage in spec.stages if stage.method.compares]
    if comparing:
        raise TrainingError(
            f"{listed(comparing)} does not work on a Mac. {DPO.reason}",
            code="training.dpo_needs_gpu_server",
            next_step="Choose a GPU server as the target, or train only the supervised part here.",
        )
    if spec.teachers:
        raise TrainingError(
            f"{ON_POLICY.name} does not work on a Mac. {ON_POLICY.reason}",
            code="training.on_policy_needs_gpu_server",
            next_step="Choose a GPU server as the target, or learn from written answers here.",
        )
    problem = mlx_problem(model, folder)
    if problem is not None:
        raise TrainingError(
            problem,
            code="training.model_not_for_mlx",
            next_step="Choose another base model, or a GPU server as the target.",
        )


def check_length(spec: RunSpec, model: ModelEntry) -> None:
    """Raises when a row could be longer than what the model can read."""
    most = model.context_length.value
    longest = max(stage.settings.max_length for stage in spec.stages)
    if most is not None and longest > most:
        raise TrainingError(
            f"The longest row may have {longest:,} tokens, and {model.name} reads at most "
            f"{most:,} at once.",
            code="training.longer_than_the_model",
            next_step=f"Set the longest row to {most:,} tokens or less, or choose another model.",
        )


def scope_of(project_id: str, line_id: str, run_id: str | None = None) -> CostScope:
    return CostScope(
        activity=Activity.TRAINING, project_id=project_id, line_id=line_id, job_id=run_id
    )


def upper_amount(micros: int | None, currency: str | None, target: ComputeTarget) -> Money | None:
    """The amount to hold. None means unknown, and then a budget refuses it. A GPU in this
    computer without a price costs nothing."""
    if micros is not None and currency is not None:
        return Money(micros, currency)
    return Money.zero("USD") if target.id == LOCAL_TARGET_ID else None


def validation_warning(version: DatasetVersion) -> str | None:
    """What a run cannot do, or not well, with these rows to check with."""
    name = f"“{version.dataset_name}, version {version.number}”"
    rows = version.rows_by_split.get(Split.VALIDATION, 0)
    if rows == 0:
        return (
            f"{name} has no validation rows. So early stopping is off, the app cannot see when a "
            "model starts to learn the rows by heart, and the last checkpoint is the result."
        )
    if rows < SMALL_VALIDATION_SET:
        return (
            f"{name} has only {rows} validation row{'' if rows == 1 else 's'}. The validation loss "
            f"can jump by chance, so a run can stop too early or too late. {SMALL_VALIDATION_SET} "
            "or more are better."
        )
    return None


def best_gpu(gpus: Sequence[Gpu]) -> Gpu | None:
    """The one that a run uses: the largest that can train."""
    able = [gpu for gpu in gpus if gpu.can_train]
    return max(able, key=lambda gpu: gpu.memory_total_bytes or 0, default=None)


def suggest(models: Sequence[ModelChoice], target: ComputeTarget) -> list[str]:
    """Three candidates to begin with: the largest ones whose weights take at most half of the
    GPU, from three different publishers when possible. Models that are already here come first.
    The plan then says for each of them whether it really fits (proposed)."""
    gpu, apple = best_gpu(target.gpus), is_apple(target)
    room = (gpu.memory_free_bytes or gpu.memory_total_bytes or 0) // 2 if gpu else 0

    def fits(choice: ModelChoice) -> bool:
        size = choice.weights[0].weights_bytes
        if apple and choice.mlx_reason:
            return False
        return size is not None and (size <= room or (gpu is None and size <= 2 * _SMALL))

    able = sorted(
        (choice for choice in models if choice.blocked_reason is None and fits(choice)),
        key=lambda choice: (not choice.here, -(choice.model.parameters.value or 0)),
    )
    picked: list[ModelChoice] = []
    for other_publisher in (True, False):
        for choice in able:
            publishers = {one.model.publisher.value for one in picked}
            if len(picked) == 3 or choice in picked:
                continue
            if not other_publisher or choice.model.publisher.value not in publishers:
                picked.append(choice)
    return [choice.model.id for choice in picked]


def _whole(seconds: float | None) -> int | None:
    return None if seconds is None else round(seconds)


def lanes_of(target: ComputeTarget) -> int:
    """One run uses one GPU."""
    return max(1, sum(gpu.can_train for gpu in target.gpus))


def total_time(seconds: Sequence[int | None], lanes: int) -> int | None:
    """When each run takes the next free GPU, in this order."""
    if not seconds or any(value is None for value in seconds):
        return None
    ends = [0] * lanes
    for value in seconds:
        heapq.heapreplace(ends, ends[0] + (value or 0))
    return max(ends)


def weights_choices(model: ModelEntry | None, target: ComputeTarget) -> list[WeightsChoice]:
    gpu = best_gpu(target.gpus)
    size: Callable[[int], int | None] = model.weights_bytes if model else lambda _bits: None
    full = size(16)
    choices = []
    for bits in (16, 8, 4):
        here = size(bits)
        choices.append(
            WeightsChoice(
                bits=bits,
                method_name=tuning_name(AdapterType.LORA, bits),
                weights_bytes=here,
                saved_bytes=None if here is None or full is None else full - here,
                available=bits == 16 or gpu is not None,
                reason=None
                if bits == 16 or gpu is not None
                else f"Loading weights in {bits} bits needs an NVIDIA GPU or Apple Silicon.",
            )
        )
    return choices


def _numbers(estimate: Estimate) -> dict[str, Any]:
    cost: CostEstimate = estimate.cost
    suggestion = estimate.suggestion
    return {
        "fit": estimate.fit.value,
        "headline": estimate.headline,
        "memory": [
            MemoryPart(name=part.name, label=part.label, bytes=part.bytes, formula=part.formula)
            for part in estimate.memory
        ],
        "memory_bytes": estimate.memory_bytes,
        "memory_limit_bytes": estimate.memory_limit_bytes,
        "suggestion": SuggestedChange(text=suggestion.text, changes=suggestion.changes)
        if suggestion
        else None,
        "low_seconds": estimate.time.low_seconds,
        "high_seconds": estimate.time.high_seconds,
        "time_basis": estimate.time.basis,
        "cost_low_micros": cost.low_micros,
        "cost_high_micros": cost.high_micros,
        "currency": cost.currency,
        "cost_basis": cost.basis,
    }
