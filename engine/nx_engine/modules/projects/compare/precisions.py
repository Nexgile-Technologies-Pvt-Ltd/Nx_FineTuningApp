"""The same model in 16, 8 and 4 bits: memory, speed and score (VIS-4).

`serving` says which builds there are, what memory they need and how fast they are. `evaluation`
says how good they are. Only scores for exactly the same cases stand beside each other.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from nx_engine.contracts.evaluation import (
    Evaluation,
    EvaluationError,
    EvaluationRun,
    PairedComparison,
    RunComparison,
    RunState,
    Score,
    TestSetKind,
)
from nx_engine.contracts.projects import Build, ProjectsError
from nx_engine.contracts.registry import Registry, RegistryError
from nx_engine.core import registry

from ..service import ProjectsService
from .views import (
    BuildColumn,
    BuildSlice,
    BuildSpeed,
    BuildState,
    Missing,
    Original,
    Precisions,
    Share,
    TestUsed,
)

log = logging.getLogger(__name__)

NEWEST = 50
"""So many tests of a version are looked at. An older one does not say how it is now."""


class BuildNotFoundError(ProjectsError):
    code = "projects.build_not_found"
    status = 404
    next_step = "Load the page again. The build may have been deleted."


type Cases = tuple[str, int, bool]
"""Test set, its version, and whether the blind part was used. The same three mean the same cases."""


def cases_of(run: EvaluationRun) -> Cases:
    return run.test_set_id, run.test_set_version, run.included_blind


def share_of(score: Score) -> Share:
    return Share(
        cases=score.cases,
        passed=score.passed,
        rate=score.rate,
        low=score.interval.low if score.interval else None,
        high=score.interval.high if score.interval else None,
    )


def read(service: ProjectsService, line_id: str, version_id: str | None) -> Precisions:
    line = service.get_line(line_id)
    builders = service.builders()
    if not builders:
        return _nothing(line_id, "This version of the app does not make smaller builds yet.", None)
    families: dict[str, list[Build]] = {}
    for builder in builders:
        for build in builder.builds(line.id):
            families.setdefault(build.original_version_id, []).append(build)
    families = {key: family for key, family in families.items() if len(family) > 1}
    names = _names(build.version_id for family in families.values() for build in family)
    if not families:
        return _nothing(
            line_id,
            "No version of this model line has a smaller build.",
            "Make a build in 8 or 4 bits of a version. It needs less memory, and it is tested "
            "before it serves.",
        )
    originals = [
        Original(version_id=key, name=names[key][1], builds=len(families[key]) - 1)
        for key in sorted(families, key=lambda key: names[key], reverse=True)
    ]
    wanted = version_id or originals[0].version_id
    # A link can name one of the smaller builds too.
    chosen = next(
        (key for key, family in families.items() if wanted in {it.version_id for it in family}),
        None,
    )
    if chosen is None:
        raise BuildNotFoundError("This version has no smaller build.")
    family = sorted(families[chosen], key=lambda it: (it.version_id != chosen, -it.bits))
    tests = _Tests(registry.get(Evaluation), line_id, family)
    return Precisions(
        line_id=line_id,
        originals=originals,
        version_id=chosen,
        test=tests.used(),
        builds=[_column(build, names[build.version_id][1], tests) for build in family],
        nothing=None,
        is_sample_data=any(
            registry.current().source(name) == "fake" for name in ("evaluation", "registry")
        ),
    )


def _nothing(line_id: str, reason: str, next_step: str | None) -> Precisions:
    return Precisions(
        line_id=line_id,
        originals=[],
        version_id=None,
        test=None,
        builds=[],
        nothing=Missing(reason=reason, next_step=next_step),
        is_sample_data=False,
    )


class _Names(dict[str, tuple[int, str]]):
    def __missing__(self, key: str) -> tuple[int, str]:
        return 0, "a deleted version"


def _names(version_ids: Iterable[str]) -> _Names:
    known = registry.get(Registry)
    names = _Names()
    for version_id in set(version_ids):
        try:
            version = known.get(version_id)
        except RegistryError:
            continue
        names[version_id] = version.number, version.name
    return names


@dataclass(slots=True)
class _Found:
    """The tests of one build, for the cases that all of them answered."""

    done: EvaluationRun | None = None
    running: EvaluationRun | None = None
    failed: EvaluationRun | None = None
    elsewhere: EvaluationRun | None = None


class _Tests:
    """The original decides which cases count: those of its newest test. When it has none, those
    of the build with the most bits."""

    def __init__(self, evaluation: Evaluation, line_id: str, family: Sequence[Build]) -> None:
        self._evaluation = evaluation
        self._runs = {
            build.version_id: self._quality_runs(line_id, build.version_id) for build in family
        }
        finished = (
            run
            for build in family
            for run in self._runs[build.version_id]
            if run.state is RunState.SUCCEEDED
        )
        self._deciding = next(finished, None)
        self.found = {key: self._sort(runs) for key, runs in self._runs.items()}
        self.original = self.found[family[0].version_id].done

    def _quality_runs(self, line_id: str, version_id: str) -> list[EvaluationRun]:
        """Without tests about safety and general skills, which say nothing about right answers."""
        runs = self._evaluation.list_runs(line_id, version_id=version_id, limit=NEWEST)
        return [
            run
            for run in runs
            if run.subject.prompt is None and self._kind(run) is TestSetKind.QUALITY
        ]

    def _kind(self, run: EvaluationRun) -> TestSetKind | None:
        try:
            return self._evaluation.get_test_set(run.test_set_id, version=run.test_set_version).kind
        except EvaluationError:
            return None

    def _sort(self, runs: Sequence[EvaluationRun]) -> _Found:
        found = _Found()
        for run in runs:  # The newest first.
            same = self._deciding is None or cases_of(run) == cases_of(self._deciding)
            if not run.is_finished:
                found.running = found.running or (run if same else None)
            elif run.state is RunState.SUCCEEDED and same:
                found.done = found.done or run
            elif run.state is RunState.SUCCEEDED:
                found.elsewhere = found.elsewhere or run
            elif run.state is RunState.FAILED and same and found.done is None:
                found.failed = found.failed or run
        return found

    def used(self) -> TestUsed | None:
        if self._deciding is None:
            return None
        return TestUsed(
            id=self._deciding.test_set_id,
            name=self.name_of(self._deciding),
            version=self._deciding.test_set_version,
            included_blind=self._deciding.included_blind,
        )

    def name_of(self, run: EvaluationRun) -> str:
        return self._evaluation.get_test_set(run.test_set_id, version=run.test_set_version).name

    def words_of(self, run: EvaluationRun) -> str:
        blind = "with" if run.included_blind else "without"
        return f"version {run.test_set_version} of “{self.name_of(run)}”, {blind} the blind part"

    def deciding_words(self) -> str:
        return self.words_of(self._deciding) if self._deciding else ""

    def against_original(self, run: EvaluationRun) -> RunComparison | None:
        if self.original is None or self.original.id == run.id:
            return None
        return self._evaluation.compare_runs(run.id, self.original.id)


def _column(build: Build, name: str, tests: _Tests) -> BuildColumn:
    found = tests.found[build.version_id]
    state, reason, run = _state(found, tests)
    is_original = build.version_id == build.original_version_id
    done = run if state is BuildState.TESTED else None
    compared = tests.against_original(done) if done and not is_original else None
    overall = compared.overall if compared else None
    return BuildColumn(
        version_id=build.version_id,
        name=name,
        bits=build.bits,
        method=build.method,
        is_original=is_original,
        state=state,
        reason=reason,
        run_id=run.id if run else None,
        tested_at=done.finished_at if done else None,
        score=share_of(done.score) if done and done.score else None,
        difference=overall.difference if overall else None,
        change=overall.change if overall else None,
        slices=_slices(done, compared) if done else [],
        memory_bytes=build.memory_bytes,
        memory_is_measured=build.memory_is_measured,
        speed=BuildSpeed(
            tokens_per_second=build.speed.tokens_per_second,
            device=build.speed.device,
            measured_at=build.speed.measured_at,
        )
        if build.speed
        else None,
    )


def _state(found: _Found, tests: _Tests) -> tuple[BuildState, str | None, EvaluationRun | None]:
    if found.done:
        return BuildState.TESTED, None, found.done
    if run := found.running:
        return (
            BuildState.TESTING,
            f"It is tested now: {run.cases_done} of {run.cases_total} cases are done.",
            run,
        )
    if run := found.failed:
        return BuildState.FAILED, run.failure_reason or "The last test failed.", run
    if run := found.elsewhere:
        return (
            BuildState.OTHER_TEST,
            f"It was tested with {tests.words_of(run)}. The others answered "
            f"{tests.deciding_words()}, so the scores cannot be compared.",
            run,
        )
    return BuildState.NOT_TESTED, "It has not been tested.", None


def _slices(run: EvaluationRun, compared: RunComparison | None) -> list[BuildSlice]:
    pairs: dict[str, PairedComparison] = dict(compared.slices) if compared else {}
    return [
        BuildSlice(
            name=part.name,
            score=share_of(part.score),
            enough_cases=part.enough_cases,
            change=pairs[part.name].change if part.name in pairs else None,
            difference=pairs[part.name].difference if part.name in pairs else None,
        )
        for part in run.slices
    ]
