"""A made-up model line with documents, a confirmed concept map, pairs, a finished training and a test set."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from typing import Any, cast

from nx_engine.contracts.datasets import (
    Datasets,
    DatasetVersion,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
    Split,
    TeacherRecord,
)
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.training import DatasetRef, Run, RunSpec, Training
from nx_engine.core import jobs, registry
from nx_engine.fakes.datasets import SAMPLE_LINE_ID, SAMPLE_PROJECT_ID, FakeDatasets
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID, FakeEvaluation
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.registry import FakeRegistry, sample_new_version
from nx_engine.fakes.training import FakeTraining, sample_spec
from nx_engine.modules.curation.coverage import Wanted
from nx_engine.modules.curation.service import CurationService, stop

from .conftest import PROJECT, AddDocument
from .test_chunks import chunks_of, cut_all, heading, sort_all

LINE = SAMPLE_LINE_ID
TEST_SET = CLAIMS_TEST_SET_ID
TEACHER = TeacherRecord(
    model_id="sample/teacher",
    provider="Sample Provider",
    terms_version="sample-1",
    prompt_version="qa-1",
    approver="Sample Owner",
)

EXCESS = [f"The excess in case {it} is {it * 100} euros for each damage." for it in range(1, 5)]
RIDER = [f"Rider {it} changes the contract from day {it} on." for it in range(1, 4)]
OTHER = [
    f"The office in street {it} opens at {it + 6} o'clock in the morning." for it in range(1, 9)
]


class Cases(FakeEvaluation):
    """Gives out the cases of a test, and those that somebody added."""

    texts: tuple[tuple[str, str], ...] = (
        ("How high is the excess for a broken window?", "100 euros"),
        ("Who opens the office?", "The caretaker"),
    )
    blind = 3

    def export_test_set(self, test_set_id: str, version: int | None = None) -> Iterator[str]:
        self.get_test_set(test_set_id, version=version)
        added = [
            (it.key, it.question, it.reference)
            for it in self.sourced.values()
            if it.test_set_id == test_set_id and not it.passages
        ]
        cases = [(f"case-{n}", *it) for n, it in enumerate(self.texts, 1)] + added
        lines: list[dict[str, Any]] = [{"blind_cases_left_out": self.blind}]
        lines += [{"key": key, "question": q, "reference": a} for key, q, a in cases]
        return (json.dumps(it) for it in lines)


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


class ALine:
    def __init__(self, service: CurationService, add: AddDocument) -> None:
        self.service = service
        self.clock = Clock()
        self.datasets = FakeDatasets()
        self.datasets.versions.clear()
        self.evaluation = Cases()
        self.evaluation.test_sets = {TEST_SET: self.evaluation.test_sets[TEST_SET]}
        self.training = FakeTraining(speed=1.0, clock=self.clock)
        self.registry = FakeRegistry()
        active = registry.current()
        active.provide(Datasets, self.datasets)
        active.provide(Evaluation, self.evaluation)
        active.provide(Training, self.training)
        active.provide(Registry, self.registry)
        projects = cast(FakeProjects, registry.get(Projects))
        self.line = replace(projects.get_line(LINE), project_id=PROJECT)
        home = replace(projects.get(SAMPLE_PROJECT_ID), id=PROJECT)
        projects.projects[PROJECT], projects.lines[LINE] = home, self.line
        stop()  # Each test turns the clockwork by hand.

        ids = [
            add(
                name,
                *(part for it, text in enumerate(texts) for part in (heading(f"Part {it}"), text)),
            ).id
            for name, texts in (
                ("Excess.pdf", EXCESS),
                ("Riders.pdf", RIDER),
                ("Office.pdf", OTHER),
            )
        ]
        sort_all(service, ids)
        cut_all(service, size=60, overlap=0, smallest=0)
        self.chunks = {it.id: it for it in chunks_of(service)}
        self.datasets.passages = dict(self.chunks)
        here = service.concept_map
        self.terms = {
            name: here.add_term(PROJECT, name, f"What people call {name}")
            for name in ("excess", "rider", "office")
        }
        here.add_synonym(PROJECT, self.terms["excess"], "deductible")

    # ---- What a line has -----------------------------------------------------------------

    def pairs(self, *texts: str, split: Split = Split.TRAIN) -> list[NewRow]:
        return [
            NewRow(
                kind=RowKind.CHAT,
                messages=(
                    Message(role="system", content="You know the excess."),
                    Message(role="user", content=f"What about this: {text}"),
                    Message(role="assistant", content=f"Sample answer {number}."),
                ),
                origin=RowOrigin.TEACHER,
                teacher=TEACHER,
                split=split,
            )
            for number, text in enumerate(texts, 1)
        ]

    def dataset(self, *rows: NewRow, name: str = "Sample pairs") -> DatasetVersion:
        draft = self.datasets.create_draft(project_id=PROJECT, name=name, line_id=LINE)
        self.datasets.add_rows(draft.id, rows)
        return self.datasets.freeze(draft.id)

    def trained(self, version: DatasetVersion, spec: RunSpec | None = None) -> Run:
        """A finished training with a registered version."""
        spec = spec or sample_spec()
        ref = DatasetRef(version_id=version.id, digest=version.digest or "")
        stages = tuple(it.model_copy(update={"dataset": ref}) for it in spec.stages)
        run = self.training.launch(
            spec.model_copy(update={"stages": stages}), project_id=PROJECT, line_id=LINE
        )
        self.clock.now += 10_000
        self.register(run.id)
        return self.training.get_run(run.id)

    def register(self, run_id: str) -> str:
        return self.registry.register(sample_new_version(run_id, LINE)).id

    def ready(self) -> DatasetVersion:
        """Six pairs about the office, one about a rider, none about the excess."""
        version = self.dataset(
            *self.pairs(*OTHER[:6], RIDER[0]), *self.pairs("excess", split=Split.TEST)
        )
        self.trained(version)
        self.count()
        return version

    # ---- What the app does ---------------------------------------------------------------

    def count(self) -> dict[str, int]:
        return self.want(Wanted.COUNT)

    def want(self, *what: Wanted, version_id: str | None = None) -> dict[str, int]:
        job = jobs.wait(self.service.lines.want(LINE, what, version_id))
        assert job.state is jobs.JobState.SUCCEEDED, job.reason
        return dict(job.result or {})

    def numbers(self) -> dict[str, tuple[int, int]]:
        return {it.term.label: (it.pairs, it.cases) for it in self.service.lines.view(LINE).terms}
