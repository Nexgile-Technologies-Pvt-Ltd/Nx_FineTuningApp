"""What `fit` does. It follows ``nx_engine.contracts.fit.Fit``."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, datetime
from functools import cached_property

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute
from nx_engine.contracts.cost import Cost
from nx_engine.contracts.curation import Curation
from nx_engine.contracts.datasets import Datasets, DatasetVersion, RowKind, VersionState
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.fit import (
    CostBaseline,
    Fit,
    FitError,
    FitVerdict,
    Override,
    OverrideReason,
    RunKind,
    StartDecision,
)
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.pricing import PRICES_CHANGED, Pricing
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.router import Router
from nx_engine.contracts.security import Security
from nx_engine.core import db, events, host, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from . import gate
from .estimate.service import EstimateService
from .line import FitOfALine
from .options.prompts import Examples, PromptService
from .options.service import ComparisonService
from .overrides import Overrides
from .probe.service import ProbeService
from .review.service import ReviewService
from .rivals.service import RivalService
from .usage.service import UsageService
from .verdict.gather import Finder
from .verdict.page import Around, verdict_page
from .verdict.service import VerdictService
from .watch.baseline import BaselineService
from .watch.service import WatchService
from .watch.ticker import LOOK_EVERY, Ticker

#: The modules that an answer rests on. When one of them is a stand-in, the page says "sample data".
NEIGHBOURS = ("catalogue", "curation", "datasets", "evaluation", "pricing", "projects")


def create() -> FitService:
    """Return the implementation of this module's contract. The registry calls this once."""
    return FitService()


def start() -> None:
    """The engine calls this when the workspace is open."""
    fit = registry.get(Fit)
    if isinstance(fit, FitService):
        fit.start()


def stop() -> None:
    fit = registry.get(Fit)
    if isinstance(fit, FitService):
        fit.stop()


def _if_real[T](name: str, contract: type[T]) -> T | None:
    """A neighbour that is off or played by a stand-in measures nothing."""
    active = registry.current()
    return active.get(contract) if active.source(name) == "real" else None


class FitService:
    is_sample_data = False

    def __init__(
        self,
        now: Callable[[], datetime] = utc_now,
        new_id: Callable[[], str] = new_id,
        in_background: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self._now = now
        self._new_id = new_id
        self._in_background = in_background
        self._stop: list[Callable[[], None]] = []

    def start(self) -> None:
        """Take part when a line is deleted, go on with the tests that the end of the app interrupted,
        and look for prices, volumes and models that have changed."""
        registry.get(Projects).register(FitOfALine(self.comparisons))
        self.comparisons.go_on()
        self.probes.go_on()
        ticker = Ticker(self._look, LOOK_EVERY)
        self._stop = [
            events.subscribe([PRICES_CHANGED], lambda _: ticker.wake()),
            ticker.close,
            self.probes.close,
        ]
        ticker.start()

    def _look(self) -> None:
        """A new answer ends the case of the one before it, so the answers are compared first."""
        self.watch.look()
        self.reviews.look()

    def stop(self) -> None:
        while self._stop:
            self._stop.pop(0)()

    @cached_property
    def usage(self) -> UsageService:
        """The imports of token use."""
        service = UsageService(
            registry.get(Pricing),
            registry.get(Projects),
            registry.get(Security).audit,
            # Asked for with each upload: a workspace without encryption still has all the rest.
            lambda: registry.get(Security).files,
            self._now,
            self._new_id,
            copies=lambda: host.workspace().folder / "fit-usage-copies",
            in_background=self._in_background,
        )
        service.clean_up()
        return service

    @cached_property
    def estimates(self) -> EstimateService:
        """What tuning costs, and when it pays back."""
        return EstimateService(
            pricing=registry.get(Pricing),
            projects=registry.get(Projects),
            datasets=registry.get(Datasets),
            compute=registry.get(Compute),
            catalogue=registry.get(Catalogue),
            audit=registry.get(Security).audit,
            usage=self.usage,
            now=self._now,
            new_id=self._new_id,
        )

    @cached_property
    def rivals(self) -> RivalService:
        """Every model that passes the test, against own GPUs."""

        def current_use(line_id: str, task: str | None) -> tuple[int | None, str]:
            found = self.estimates.propose(line_id, task).inputs
            return found.volume, found.volume_note

        return RivalService(
            projects=registry.get(Projects),
            evaluation=registry.get(Evaluation),
            catalogue=registry.get(Catalogue),
            pricing=registry.get(Pricing),
            calculator=self.estimates.calculator,
            latest_comparison=self.comparisons.latest,
            current_use=current_use,
            now=self._now,
        )

    @cached_property
    def prompts(self) -> PromptService:
        """The prompts of the lines, as versions."""
        datasets, evaluation = registry.get(Datasets), registry.get(Evaluation)
        return PromptService(
            projects=registry.get(Projects),
            examples=Examples(datasets, evaluation.hidden_dataset_rows),
            model=registry.get(Llm),
            audit=registry.get(Security).audit,
            now=self._now,
            new_id=self._new_id,
        )

    @cached_property
    def comparisons(self) -> ComparisonService:
        """The tests of the cheaper options."""
        return ComparisonService(
            projects=registry.get(Projects),
            pricing=registry.get(Pricing),
            catalogue=registry.get(Catalogue),
            evaluation=registry.get(Evaluation),
            curation=registry.get(Curation),
            cost=registry.get(Cost),
            audit=registry.get(Security).audit,
            prompts=self.prompts,
            now=self._now,
            new_id=self._new_id,
        )

    @cached_property
    def probes(self) -> ProbeService:
        """What a base model already knows about the questions in the training data."""
        return ProbeService(
            projects=registry.get(Projects),
            datasets=registry.get(Datasets),
            evaluation=registry.get(Evaluation),
            catalogue=registry.get(Catalogue),
            pricing=registry.get(Pricing),
            llm=registry.get(Llm),
            cost=registry.get(Cost),
            security=registry.get(Security),
            now=self._now,
            new_id=self._new_id,
            in_background=self._in_background,
        )

    @cached_property
    def _finder(self) -> Finder:
        return Finder(
            projects=registry.get(Projects),
            datasets=registry.get(Datasets),
            evaluation=registry.get(Evaluation),
            catalogue=registry.get(Catalogue),
            estimates=self.estimates,
            comparisons=self.comparisons,
            prompts=self.prompts,
            rivals=self.rivals,
            probes=self.probes,
        )

    @cached_property
    def baselines_service(self) -> BaselineService:
        """What the work cost before, frozen with its date."""
        return BaselineService(
            projects=registry.get(Projects),
            pricing=registry.get(Pricing),
            catalogue=registry.get(Catalogue),
            security=registry.get(Security),
            estimates=self.estimates,
            now=self._now,
            new_id=self._new_id,
        )

    @cached_property
    def watch(self) -> WatchService:
        """Works out the answers again when what they rest on has changed."""
        return WatchService(
            projects=registry.get(Projects),
            security=registry.get(Security),
            usage=self.usage,
            estimates=self.estimates,
            rivals=self.rivals,
            finder=self._finder,
            verdicts=self.verdict_service,
            overrides=self._overrides,
            versions=lambda: _if_real("registry", Registry),
            gateway=lambda: _if_real("router", Router),
            now=self._now,
            new_id=self._new_id,
        )

    @cached_property
    def reviews(self) -> ReviewService:
        """How often the answers were right."""
        return ReviewService(
            projects=registry.get(Projects),
            security=registry.get(Security),
            evaluation=registry.get(Evaluation),
            estimates=self.estimates,
            comparisons=self.comparisons,
            finder=self._finder,
            verdicts=self.verdict_service,
            overrides=self._overrides,
            volume_of=self.watch.volume_between,
            cost=lambda: _if_real("cost", Cost),
            versions=lambda: _if_real("registry", Registry),
            now=self._now,
            new_id=self._new_id,
        )

    def datasets_of(self, line_id: str) -> Sequence[DatasetVersion]:
        """The frozen versions of a line that hold questions with answers."""
        return [
            version
            for version in registry.get(Datasets).list_versions(line_id=line_id)
            if version.state is VersionState.FROZEN and RowKind.CHAT in version.kinds
        ]

    @cached_property
    def _overrides(self) -> Overrides:
        return Overrides(registry.get(Security).audit, self._now, self._new_id)

    @cached_property
    def verdict_service(self) -> VerdictService:
        """The answers of the fit check, and the limits of its rules."""
        return VerdictService(
            projects=registry.get(Projects),
            audit=registry.get(Security).audit,
            finder=self._finder,
            estimates=self.estimates,
            overrides=self._overrides,
            now=self._now,
            new_id=self._new_id,
        )

    # may a run start?

    def may_start(self, line_id: str, kind: RunKind) -> StartDecision:
        answer = self._answer(line_id)
        if isinstance(answer, StartDecision):
            return answer
        return gate.with_override(answer, line_id, self._overrides)

    def _answer(self, line_id: str) -> StartDecision | gate.No:
        """The newest verdict decides. A newer estimate without a saving stops a run as well."""
        verdict = self.latest_verdict(line_id)
        return gate.from_verdict(verdict, self.estimates.latest(line_id))

    # overrides

    def overrule(
        self, line_id: str, *, approver: str, kind: OverrideReason, reason: str, ends_on: date
    ) -> Override:
        """Let a named person go on in spite of the "no" that this line has now."""
        line = registry.get(Projects).require_writable(line_id)
        answer = self._answer(line_id)
        if isinstance(answer, StartDecision):
            raise FitError(
                "nothing_to_overrule",
                "This model line has no “no” that could be overruled.",
                answer.next_step or "A run may start without an override.",
                status=409,
            )
        return self._overrides.record(
            project_id=line.project_id,
            line_id=line_id,
            overrules=answer.verdict,
            verdict_id=answer.decision.verdict_id,
            estimate_id=answer.decision.estimate_id,
            approver=approver,
            kind=kind,
            reason=reason,
            ends_on=ends_on,
        )

    def end_override(self, override_id: str, because: str) -> Override:
        return self._overrides.close(override_id, because)

    def close_outdated(self, line_id: str) -> None:
        """A newer estimate can turn the "no" into a "yes". Then the override is over, and it stays on
        the record."""
        active = self._overrides.active(line_id)
        if active is None:
            return
        answer = self._answer(line_id)
        if isinstance(answer, StartDecision) or answer.verdict is not active.overrules:
            reason = answer.reason if isinstance(answer, StartDecision) else answer.decision.reason
            with db.session() as session:
                self._overrides.close_answered(session, line_id, reason)

    def active_override(self, line_id: str) -> Override | None:
        return self._overrides.active(line_id)

    def active_overrides(self, project_id: str) -> dict[str, Override]:
        """Those that count now, by the ID of their line."""
        return self._overrides.active_in(project_id)

    def overrides(self, line_id: str) -> tuple[Override, ...]:
        return self._overrides.of_line(line_id)

    # verdicts

    def page(self, verdict_id: str) -> tuple[str, str]:
        """One answer as a web page file, and a name for the file."""
        saved = self.verdict_service.get(verdict_id)
        verdict = saved.verdict
        projects = registry.get(Projects)
        line, project = projects.get_line(verdict.line_id), projects.get(saved.project_id)
        latest = self.latest_verdict(verdict.line_id)
        is_latest = latest is None or latest.id == verdict.id
        content = verdict_page(
            saved,
            Around(
                line=line.name,
                project=project.name,
                made_at=self._now(),
                overrides=[
                    one for one in self.overrides(verdict.line_id) if one.verdict_id == verdict.id
                ],
                active=self.active_override(verdict.line_id) if is_latest else None,
                newer=None if is_latest or latest is None else latest.decided_at,
                made_up=any(registry.current().source(name) == "fake" for name in NEIGHBOURS),
            ),
        )
        return f"Fit check {line.name} {verdict.decided_at:%Y-%m-%d}.html", content

    def latest_verdict(self, line_id: str) -> FitVerdict | None:
        found = self.verdict_service.latest(line_id)
        return found.verdict if found else None

    def check_again(self, line_id: str, *, because: str) -> FitVerdict | None:
        check = self.watch.check_again(line_id, because)
        if check is None or check.verdict_id is None:
            return None
        return self.latest_verdict(line_id)

    def verdicts(self, line_id: str) -> tuple[FitVerdict, ...]:
        return tuple(one.verdict for one in self.verdict_service.of_line(line_id))

    # what the work cost before

    def baseline(self, line_id: str) -> CostBaseline | None:
        return next(iter(self.baselines(line_id)), None)

    def baselines(self, line_id: str) -> tuple[CostBaseline, ...]:
        return self.baselines_service.contracts(line_id)
