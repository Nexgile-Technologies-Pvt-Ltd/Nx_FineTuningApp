"""The table of controls and their proofs (#198). The controls in this file are made up."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nx_engine.modules.security.assurance import controls, report
from nx_engine.modules.security.assurance.__main__ import TABLE
from nx_engine.modules.security.assurance.controls import ByHand, Control, ControlsError
from nx_engine.modules.security.assurance.report import Run

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
DRAFTS = controls.FOLDER / "drafts"
TEST = "engine/sample/test_it.py"


def control(**other: Any) -> Control:
    values: dict[str, Any] = {"id": "X-1", "says": "Sample", "soc2": ("CC6.1",), "iso": ("A.8.24",)}
    return Control(**(values | other))


def ran(*, days: int = 0, **counts: int) -> dict[str, Run]:
    at = (NOW - timedelta(days=days)).isoformat()
    return {TEST: Run(at, "abc1234", "Sample system", **counts)}


# The real list


def test_each_control_has_a_proof_or_says_what_is_missing() -> None:
    _, found = controls.read()
    assert all(it.has_proof or it.missing for it in found)


def test_the_page_is_made_from_the_list() -> None:
    assert TABLE.read_text("utf-8") == report.table(*controls.read()), (
        "Run `uv run python -m nx_engine.modules.security.assurance table`."
    )


def test_no_text_says_that_the_product_is_certified() -> None:
    claims = re.compile(
        r"(?i)\b(?:is|are|we are|fully|now)\s+(?:soc ?2|iso ?27001)?[\s-]*(?:certified|compliant|attested)"
        r"|\b(?:soc ?2|iso(?:/iec)? ?27001)[\s-]+(?:certified|compliant)"
    )
    root = controls.ROOT
    screens = (root / "apps" / "desktop" / "src").rglob("*.ts*")
    texts = [root / "README.md", *(root / "docs").rglob("*.md"), *controls.FOLDER.glob("*.toml")]
    found = [
        f"{file.relative_to(root)}: {match[0]}"
        for file in (*texts, *screens)
        if (match := claims.search(file.read_text("utf-8")))
    ]
    assert found == []


def test_each_draft_says_that_it_is_a_draft() -> None:
    drafts = list(DRAFTS.glob("*.md"))
    assert len(drafts) == 3
    for file in drafts:
        start = file.read_text("utf-8")[:400]
        assert "DRAFT" in start.splitlines()[0]
        assert "counsel" in start or "Not agreed with anybody" in start


# What the list refuses


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ('id = "X-1"', "has no proof, and does not say what is missing"),
        ('id = "X-1"\nmissing = "All"', "nobody works on what is missing"),
        ('id = "X-1"\nfiles = ["none.md"]', "none.md does not exist"),
        ('id = "X-1"\ntests = ["none.py"]', "none.py does not exist"),
        ('id = "X-1"\ntests = ["test_a.py::test_b"]', "has no test test_b"),
        ('id = "X-1"\nfiles = ["test_a.py"]\nproof = "x"', "proof"),
    ],
)
def test_a_list_that_hides_a_gap_is_refused(tmp_path: Path, entry: str, message: str) -> None:
    (tmp_path / "test_a.py").write_text("def test_a(): ...", "utf-8")
    start = controls.CONTROLS.read_text("utf-8").partition("\n[[control]]\n")[0]
    every = f"soc2 = {list(controls.SOC2)}\niso = {list(controls.ISO)}"
    file = tmp_path / "controls.toml"
    file.write_text(f'{start}\n[[control]]\nsays = "Sample"\n{every}\n{entry}\n', "utf-8")
    with pytest.raises(ControlsError, match=re.escape(message)):
        controls.read(file, tmp_path)


def test_a_number_that_nobody_looked_at_is_named(tmp_path: Path) -> None:
    file = tmp_path / "controls.toml"
    whole = controls.CONTROLS.read_text("utf-8")
    file.write_text(whole.replace('"A.8.23", ', "").replace('"CC6.4", ', ""), "utf-8")
    with pytest.raises(ControlsError) as error:
        controls.read(file)
    assert "no control names CC6.4 of SOC 2" in str(error.value)
    assert "no control names A.8.23 of ISO 27001" in str(error.value)


# What the report says


@pytest.mark.parametrize(
    ("values", "runs", "state"),
    [
        ({"tests": (TEST,)}, ran(passed=3), "has a proof"),
        ({"tests": (TEST,)}, ran(passed=3, days=31), "too old"),
        ({"tests": (TEST,)}, ran(passed=3, failed=1), "FAILED"),
        ({"tests": (TEST,)}, ran(skipped=2), "not run"),
        ({"tests": (TEST,)}, {}, "not run"),
        ({"tests": (TEST,), "missing": "Half", "issue": 1}, ran(passed=3), "partly"),
        ({"missing": "All", "issue": 1}, {}, "missing"),
    ],
)
def test_the_state_of_a_control(values: dict[str, Any], runs: dict[str, Run], state: str) -> None:
    assert report.state(control(**values), runs, NOW) == state


@pytest.mark.parametrize(
    ("on", "state"), [((2026, 1, 1), "has a proof"), ((2025, 12, 1), "too old")]
)
def test_a_proof_made_by_a_person_ends(on: tuple[int, int, int], state: str) -> None:
    by_hand = ByHand(what="Sample test", link="#1", by="a test", on=date(*on), days=365)
    assert report.state(control(by_hand=(by_hand,)), {}, NOW) == state


def test_the_report_shows_the_age_the_editions_and_no_promise() -> None:
    editions, _ = controls.read()
    text = report.report(editions, [control(tests=(TEST,))], ran(passed=3, skipped=1, days=5), NOW)
    assert "3 tests passed, 1 not run, 5 days old, commit abc1234, Sample system" in text
    assert "ISO/IEC 27001:2022 with Amendment 1:2024" in text
    assert "Trust Services Criteria of 2017" in text
    assert "has no certificate" in text


def test_results_are_kept_for_the_next_report(tmp_path: Path) -> None:
    assert report.load(tmp_path / "none.json") == {}
    report.save(ran(passed=3), tmp_path / "new" / "runs.json")
    assert report.load(tmp_path / "new" / "runs.json") == ran(passed=3)


def test_tests_that_did_not_even_start_have_failed(tmp_path: Path) -> None:
    assert report._counts(tmp_path / "none.xml") == (0, 1, 0)
