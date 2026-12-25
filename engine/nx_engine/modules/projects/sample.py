"""The practice project (WS-6). Everything in it is made up, and it is kept apart from real work.

The files are written here and not read from the disk, so that each row says itself that it is a
sample.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterator
from dataclasses import dataclass

from nx_engine.contracts.projects import ModelLine, Project, ProjectsError

from .service import LineDraft, ProjectDraft, ProjectsService

PROJECT = ProjectDraft(
    name="Practice: expense claims", business_unit="Sample unit", owner_name="Sample owner"
)
LINE = LineDraft(
    name="Sort expense claims",
    task_description="Say which kind of cost an expense claim is: travel, meals or equipment.",
    owner_name="Sample owner",
)

THINGS = (
    ("train ride", "travel"),
    ("hotel night", "travel"),
    ("taxi to the airport", "travel"),
    ("lunch with a customer", "meals"),
    ("dinner after a trade fair", "meals"),
    ("breakfast on a business trip", "meals"),
    ("laptop bag", "equipment"),
    ("computer mouse", "equipment"),
    ("desk lamp", "equipment"),
)
PLACES = ("Beton", "Cedarby", "Dorfheim", "Eastport", "Fallow", "Granby", "Hollmar", "Inselau")
"""Made-up towns."""

# So many that no screen says "too few": a tenth of the examples checks the training, which should
# be 50 rows or more, and a fifth of the cases is hidden, which leaves 48 for each kind of cost.
EXAMPLES = 540
CASES = 180


class SampleFileNotFoundError(ProjectsError):
    code = "projects.sample_file_not_found"
    next_step = "Open the practice project and save the file from the guide there."


@dataclass(frozen=True, slots=True, kw_only=True)
class SampleFile:
    name: str
    media_type: str
    content: str


def open_project(service: ProjectsService) -> ModelLine:
    """The line to practise on. It is made at the first call, and found again after that."""
    project = _project(service)
    lines = service.list_lines(project.id, include_archived=True)
    line = next((one for one in lines if one.name == LINE.name), None)
    if line is None:
        return service.create_line(project.id, LINE)
    return service.restore_line(line.id) if line.is_archived else line


def _project(service: ProjectsService) -> Project:
    known = [one for one in service.list_projects(include_archived=True) if one.is_sample]
    if not known:
        return service.create_project(PROJECT, is_sample=True)
    in_use = next((one for one in known if not one.is_archived), None)
    return in_use or service.restore_project(known[0].id)


def file_for(service: ProjectsService, line_id: str, name: str) -> SampleFile:
    """A file to practise with. A line with real work gets none, so nothing can be mixed up."""
    if not service.get(service.get_line(line_id).project_id).is_sample:
        raise SampleFileNotFoundError("Only the practice project has files to practise with.")
    makers = {"examples": _examples, "cases": _cases}
    if name not in makers:
        raise SampleFileNotFoundError(f"There is no practice file “{name}”.")
    return makers[name]()


def _claims(first: int, count: int) -> Iterator[tuple[str, str]]:
    """Different numbers mean different claims, so no test case is also an example."""
    for number in range(first, first + count):
        thing, kind = THINGS[number % len(THINGS)]
        place = PLACES[(number // len(THINGS)) % len(PLACES)]
        amount = 12 + number * 37 % 400
        yield (
            f"SAMPLE claim {number}: one {thing} in {place} for {amount} euros. Which kind is it?",
            kind,
        )


def _examples() -> SampleFile:
    rows = [
        {
            "messages": [
                {"role": "user", "content": question},
                {"role": "assistant", "content": answer},
            ]
        }
        for question, answer in _claims(1, EXAMPLES)
    ]
    return SampleFile(
        name="sample-claims.jsonl",
        media_type="application/x-ndjson",
        content="".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
    )


def _cases() -> SampleFile:
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(("question", "answer", "category"))
    writer.writerows((question, answer, answer) for question, answer in _claims(1001, CASES))
    return SampleFile(name="sample-cases.csv", media_type="text/csv", content=text.getvalue())
