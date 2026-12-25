"""E16.11: a run as files that open without the app. All texts are made up."""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any

import pytest

from nx_engine import __version__
from nx_engine.contracts.evaluation import EvaluationRun, TestSet, TestSetKind
from nx_engine.modules.evaluation import reports, safety
from nx_engine.modules.evaluation.cases import CaseText, GraderConfig, NewCase
from nx_engine.modules.evaluation.runs import RunNotFinishedError
from nx_engine.modules.evaluation.service import NothingToExportError
from nx_engine.modules.evaluation.tests.helpers import blind_case, open_case
from nx_engine.modules.evaluation.tests.world import (
    CANDIDATE,
    SafetyModels,
    World,
    few_safety_cases,
)

NASTY = '=HYPERLINK("https://example.com")<script>alert(1)</script>'


@dataclass
class Files:
    report: str
    table: list[dict[str, str]]
    totals: list[dict[str, str]]
    head: dict[str, Any]
    cases: list[dict[str, Any]]
    everything: str


def opened(content: bytes) -> Files:
    """Read with nothing of the app, as its receiver would."""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        assert archive.testzip() is None
        texts = {name: archive.read(name).decode("utf-8-sig") for name in archive.namelist()}
    assert set(texts) == {"report.html", "cases.csv", "totals.csv", "run.jsonl"}
    lines = [json.loads(line) for line in texts["run.jsonl"].splitlines()]
    return Files(
        report=texts["report.html"],
        table=list(csv.DictReader(io.StringIO(texts["cases.csv"]))),
        totals=list(csv.DictReader(io.StringIO(texts["totals.csv"]))),
        head=lines[0],
        cases=lines[1:],
        everything="\n".join(texts.values()),
    )


@pytest.fixture
def world() -> Iterator[World]:
    made = World()
    made.llm.reply_to = SafetyModels().reply
    made.llm.wrong[CANDIDATE] = {3}
    yield made
    made.sandbox.close()


@pytest.fixture
def done(world: World) -> tuple[TestSet, EvaluationRun]:
    cases = [open_case(n, critical=n < 5) for n in range(30)]
    test_set = world.test_set(
        [*cases, *(blind_case(n) for n in range(30, 40))],
        graders=[
            GraderConfig(id="same", kind="exact", name="Same text"),
            GraderConfig(id="code", kind="code"),
        ],
    )
    return test_set, world.run(test_set, include_blind=True)


def test_the_files_open_without_the_app_and_name_all_versions(
    world: World, done: tuple[TestSet, EvaluationRun]
) -> None:
    test_set, run = done
    files = opened(world.service.export_run(run.id))
    version = world.registry.get(CANDIDATE)

    for text in (files.report, json.dumps(files.head)):
        for name in (
            CANDIDATE,
            version.name,
            version.base.name,
            version.base.revision,
            test_set.id,
            run.id,
            "Same text",
            __version__,
        ):
            assert name in text, name
    assert files.head["test_set"]["version"] == test_set.version
    assert files.head["rules"]["policy_version"] == 1 and "Version 1" in files.report
    assert files.head["answered_by"]["subject"] == ["sample-1"]
    for row in (*files.table, *files.totals):
        assert row["Version of the test set"] == str(test_set.version)
        assert CANDIDATE in row["Tested version"] and row["Run"] == run.id
        assert row["Version of the app"] == __version__


def test_every_case_has_its_answers_scores_and_reasons(
    world: World, done: tuple[TestSet, EvaluationRun]
) -> None:
    _, run = done
    files = opened(world.service.export_run(run.id))
    assert len(files.cases) == files.head["cases_in_this_file"] == 30
    ours = [row for row in files.table if row["Model"] == "Tested model"]
    assert len(ours) == 30 and {row["Model"] for row in files.table} == {
        "Tested model",
        "Frontier model",
        "Live version",
    }
    [bad] = [row for row in ours if row["Result"] == "Not passed"]
    assert bad["Answer"] == "Something else" and bad["Reason"]
    assert bad["Same text: result"] == "Not passed" and bad["Same text: score"] == "0.0"
    assert bad["Same text: reason"] and bad["code: result"] == "Not passed"
    [same] = [case for case in files.cases if case["id"] == bad["Case"]]
    [answer] = same["models"][0]["answers"]
    assert (answer["text"], answer["result"]) == ("Something else", "failed")
    assert {grade["grader"] for grade in answer["grades"]} == {"Same text", "code"}
    assert "Something else" in files.report


def test_of_the_blind_cases_only_totals_leave_the_app(
    world: World, done: tuple[TestSet, EvaluationRun]
) -> None:
    test_set, run = done
    files = opened(world.service.export_run(run.id))
    # `blind_case` writes this word into each question, passage and answer.
    assert "XYZZY" not in files.everything
    assert files.head["blind_cases"] and "only their totals" in files.report
    [blind] = [row for row in files.totals if row["Part"].startswith("Blind")]
    assert (blind["Cases"], blind["Passed"]) == ("10", "10")
    everything = next(row for row in files.totals if row["Part"] == "All cases")
    assert (everything["Cases"], everything["Passed"]) == ("40", "39")
    # Not even which cases there are.
    hidden = world.service.test_sets.hidden_cases(test_set.id, test_set.version)
    assert len(hidden) == 10 and not any(case_id in files.everything for case_id in hidden)


def test_texts_can_run_nothing_in_a_spreadsheet_or_a_browser(world: World) -> None:
    case = NewCase(text=CaseText(question=NASTY, reference=NASTY), slice="=1+1", critical=False)
    run = world.run(world.test_set([case, open_case(1)]))
    files = opened(world.service.export_run(run.id))
    row = next(row for row in files.table if "HYPERLINK" in row["Question"])
    assert row["Question"] == "'" + NASTY and row["Category"] == "'=1+1"
    assert "<script" not in files.report and "&lt;script&gt;" in files.report
    assert "default-src 'none'" in files.report
    assert not re.search(r"(src|href)=", files.report.replace(escaped(NASTY), ""))
    # A program gets the text as it is.
    assert next(c for c in files.cases if c["question"] == NASTY)


def escaped(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace('"', "&quot;")


def test_the_report_is_whole_html(world: World, done: tuple[TestSet, EvaluationRun]) -> None:
    still_open: list[str] = []

    class Tags(HTMLParser):
        def handle_starttag(self, tag: str, attrs: object) -> None:
            if tag != "meta":
                still_open.append(tag)

        def handle_endtag(self, tag: str) -> None:
            assert still_open.pop() == tag

    Tags().feed(opened(world.service.export_run(done[1].id)).report)
    assert still_open == []


def test_a_large_run_is_read_in_parts(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reports, "BATCH", 7)
    run = world.run(world.test_set(30))
    files = opened(world.service.export_run(run.id))
    numbers = [int(re.findall(r"\d+", case["question"])[-1]) for case in files.cases]
    assert numbers == list(range(30))


def test_a_safety_run_has_no_rules_and_compares_with_the_model_before(world: World) -> None:
    safe = world.test_set(
        few_safety_cases(2), kind=TestSetKind.SAFETY, graders=safety.SAFETY_GRADERS
    )
    files = opened(world.service.export_run(world.run(safe).id))
    assert files.head["rules"] is None and "applied to this run" not in files.report
    assert {row["Model"] for row in files.table} == {"Tested model", "Model before tuning"}


def test_a_run_without_a_result_or_about_leaks_is_not_exported(world: World) -> None:
    running = world.begin(world.test_set(3))
    with pytest.raises(RunNotFinishedError):
        world.service.export_run(running)
    leaks = world.test_set([open_case(1)], kind=TestSetKind.LEAKS, graders=[])
    with pytest.raises(NothingToExportError):
        world.service.export_run(world.begin(leaks))


def test_an_export_is_in_the_activity_log(
    world: World, done: tuple[TestSet, EvaluationRun]
) -> None:
    world.service.export_run(done[1].id)
    assert "evaluation.run_exported" in world.audit.actions()
