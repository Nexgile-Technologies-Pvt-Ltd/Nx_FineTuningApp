"""Stand-ins that a distillation needs, for the tests and for the screens. ALL MODELS, PRICES AND
DOCUMENTS HERE ARE MADE UP."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields, replace
from datetime import date
from pathlib import Path
from typing import Any

from nx_engine.contracts.curation import Chunk
from nx_engine.contracts.evaluation import EvaluationRun, SliceResult, TestSet
from nx_engine.contracts.pricing import PurchasePath, TokenPrice, TokenRates
from nx_engine.contracts.registry import BaseModel, FileRole, Method, NewVersion, VersionFile
from nx_engine.contracts.training import Run
from nx_engine.core import jobs
from nx_engine.core.errors import AppError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.fakes.catalogue import LOCKED_TEACHER_ID, FakeCatalogue
from nx_engine.fakes.curation import make_chunk
from nx_engine.fakes.evaluation import FakeEvaluation, make_score
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.testing import run_job

#: A hosted teacher. In these tests it has a made-up approval and a made-up price.
HOSTED_ID = LOCKED_TEACHER_ID
_READ_ON = date(2026, 12, 1)


def made_up_price(
    model_id: str = HOSTED_ID, *, path: str = "direct:sample-provider", currency: str = "USD"
) -> TokenPrice:
    """1.00 for a million tokens in, 10.00 for a million tokens out."""
    return TokenPrice(
        id="01900000-0000-7000-8000-0000000006d1",
        path=PurchasePath.parse(path),
        currency=currency,
        starts_on=_READ_ON,
        read_on=_READ_ON,
        source_url="https://example.com/made-up-prices",
        source_note="Made-up sample price",
        model=model_id,
        rates=(TokenRates(1_000_000, 10_000_000),),
    )


def sample_passages(count: int = 6) -> list[Chunk]:
    return [
        make_chunk(
            f"Sample passage {number}: a claim of kind {number} is checked in {number + 2} days.",
            project_id=CLAIMS_PROJECT_ID,
            document_id=f"sample-document-{number % 2}",
            document_name=f"Sample guide {number % 2}.pdf",
            ordinal=number,
            category_id="sample-motor" if number % 2 else None,
            category_name="Sample: Motor" if number % 2 else None,
            heading_path=("Sample rules", f"Kind {number}"),
        )
        for number in range(count)
    ]


def catalogue_with_files(folder: Path) -> FakeCatalogue:
    """The made-up models, as if all of them had been downloaded."""
    catalogue = FakeCatalogue()
    for model in catalogue.models.values():
        place = folder / model.id
        place.mkdir(parents=True, exist_ok=True)
        (place / "model.safetensors").write_bytes(b"sample")
        catalogue.put_local_files(model.id, place)
    return catalogue


def version_of(run: Run) -> NewVersion:
    """What the registry makes of a training that has succeeded."""
    return NewVersion(
        line_id=CLAIMS_LINE_ID,
        run_id=run.id,
        base=BaseModel(
            model_id=run.spec.base_model.id,
            name="Sample Open Student 4B",
            revision=run.spec.base_model.commit,
            digest="2" * 64,
        ),
        method=Method.SFT_QLORA,
        datasets=[],
        files=[
            VersionFile(
                name="adapter_model.safetensors",
                digest="3" * 64,
                size_bytes=1000,
                role=FileRole.ADAPTER,
            )
        ],
        owner_name="Sample person",
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class JudgedTestSet(TestSet):
    """With the field that `evaluation` will have (#16)."""

    __test__ = False

    judge_model_ids: Sequence[str] = ()


class SampleEvaluation(FakeEvaluation):
    """Gives a result for each category too, and can say who the judges are."""

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self.by_category: dict[str, Mapping[str, tuple[int, int]]] = {}
        """Model or version to category to how many cases passed, of how many."""

    def set_categories(self, model_id: str, parts: Mapping[str, tuple[int, int]]) -> None:
        self.by_category[model_id] = parts
        passed, cases = (sum(part[place] for part in parts.values()) for place in (0, 1))
        self.set_result(model_id, passed=passed, cases=cases)

    def judge_with(self, test_set_id: str, *model_ids: str) -> None:
        old = self.test_sets[test_set_id]
        values = {one.name: getattr(old, one.name) for one in fields(TestSet)}
        self.test_sets[test_set_id] = JudgedTestSet(**values, judge_model_ids=model_ids)

    def _finished(self, run: EvaluationRun) -> EvaluationRun:
        done = super()._finished(run)
        parts = self.by_category.get(run.subject.version_id or run.subject.model_id or "")
        if parts is None:
            return done
        return replace(
            done,
            slices=tuple(
                SliceResult(name=name, score=make_score(*counts), enough_cases=counts[1] >= 30)
                for name, counts in parts.items()
            ),
        )


class HeldJobs:
    """Takes the place of `core.jobs` in this module. Nothing runs until a test says so, and then
    in this process, so that a test sees every step. `test_real_jobs.py` uses the real ones."""

    def __init__(self) -> None:
        self.all: dict[str, jobs.Job] = {}

    def __getattr__(self, name: str) -> Any:
        return getattr(jobs, name)

    def submit(
        self,
        kind: str,
        payload: Mapping[str, object],
        project_id: str | None = None,
        *,
        title: str = "",
        screen_path: str | None = None,
    ) -> str:
        now = utc_now()
        job = jobs.Job(
            id=new_id(),
            kind=kind,
            title=title,
            state=jobs.JobState.QUEUED,
            project_id=project_id,
            screen_path=screen_path,
            payload=dict(payload),
            attempt=0,
            done=None,
            total=None,
            note=None,
            checkpoint=None,
            result=None,
            code=None,
            reason=None,
            next_step=None,
            seconds=0,
            created_at=now,
            started_at=None,
            finished_at=None,
            changed_at=now,
        )
        self.all[job.id] = job
        return job.id

    def get(self, job_id: str) -> jobs.Job:
        return self.all[job_id]

    def pause(self, job_id: str) -> jobs.Job:
        return self._change(job_id, jobs.JobState.PAUSED)

    def resume(self, job_id: str) -> jobs.Job:
        return self._change(job_id, jobs.JobState.QUEUED)

    def cancel(self, job_id: str) -> jobs.Job:
        return self._end(job_id, jobs.JobState.CANCELLED)

    @property
    def waiting(self) -> list[jobs.Job]:
        return [job for job in self.all.values() if job.state is jobs.JobState.QUEUED]

    def run_next(self) -> jobs.Job:
        job = self.waiting[0]
        self._change(job.id, jobs.JobState.RUNNING)
        try:
            result, _ = run_job(job.kind, job.payload)
        except AppError as error:
            return self._end(
                job.id, jobs.JobState.FAILED, reason=error.detail, next_step=error.next_step
            )
        return self._end(job.id, jobs.JobState.SUCCEEDED, result=result)

    def run_all(self) -> None:
        while self.waiting:
            self.run_next()

    def _change(self, job_id: str, state: jobs.JobState, **values: Any) -> jobs.Job:
        self.all[job_id] = replace(self.all[job_id], state=state, **values)
        return self.all[job_id]

    def _end(self, job_id: str, state: jobs.JobState, **values: Any) -> jobs.Job:
        job = self._change(job_id, state, **values)
        kind = jobs.find_kind(job.kind)
        assert kind is not None and kind.on_end is not None
        kind.on_end(job)
        return job
