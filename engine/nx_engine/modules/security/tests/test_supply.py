"""The check of everything that we use from outside. No test needs a network."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from nx_tasks import licences as rules

from nx_engine.modules.security.supply import __main__ as command
from nx_engine.modules.security.supply import check as checks
from nx_engine.modules.security.supply import decisions as decided
from nx_engine.modules.security.supply.check import Stops
from nx_engine.modules.security.supply.decisions import DecisionError, Decisions
from nx_engine.modules.security.supply.parts import (
    ROOT,
    Kind,
    Part,
    Product,
    all_parts,
    bundled_python,
    npm_lock,
    pack_part,
    python_lock,
)
from nx_engine.modules.security.supply.severity import Level, level_of, score
from nx_engine.modules.security.supply.sources import NotChecked, Sources

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
OLD = NOW - timedelta(days=100)


def part(name: str = "made-up", version: str = "1.0", **other: Any) -> Part:
    values: dict[str, Any] = {
        "kind": Kind.PYPI,
        "digests": ("sha256:00",),
        "uploaded": OLD,
        "ships_in": frozenset({Product.APP}),
        "licence": "MIT",
        "listed_in": ("uv.lock",),
    }
    return Part(name=name, version=version, **(values | other))


def report(number: str, severity: str | None = "CRITICAL", **other: Any) -> dict[str, Any]:
    fixed = [{"introduced": "0"}, {"fixed": "2.0"}]
    affected = [{"package": {"name": "made-up"}, "ranges": [{"events": fixed}]}]
    data = {"id": number, "summary": "A made-up hole", "affected": affected}
    return data | {"database_specific": {"severity": severity}} | other


class Web:
    """Plays the database of holes and the registries."""

    def __init__(self, *reports: dict[str, Any], licence: str = "MIT", page: int = 100) -> None:
        self.reports = {item["id"]: item for item in reports}
        self.licence = licence
        self.page = page
        self.asked: list[str] = []
        self.fails: Callable[[httpx.Request], httpx.Response | None] = lambda _request: None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(str(request.url))
        if (answer := self.fails(request)) is not None:
            return answer
        path = request.url.path
        if path == "/v1/querybatch":
            queries = json.loads(request.content)["queries"]
            return httpx.Response(200, json={"results": [self._found(query) for query in queries]})
        if path.startswith("/v1/vulns/"):
            return httpx.Response(200, json=self.reports[path.rpartition("/")[2]])
        if request.url.host == "pypi.org":
            return httpx.Response(200, json={"info": {"license_expression": self.licence}})
        times = {"1.0": (NOW - timedelta(days=1)).isoformat()}
        return httpx.Response(200, json={"license": self.licence, "time": times})

    def _found(self, query: dict[str, Any]) -> dict[str, Any]:
        if query["package"]["name"] != "made-up":
            return {}
        start = int(query.get("page_token", 0))
        numbers = list(self.reports)
        result: dict[str, Any] = {
            "vulns": [{"id": it} for it in numbers[start : start + self.page]]
        }
        if start + self.page < len(numbers):
            result["next_page_token"] = str(start + self.page)
        return result

    def sources(self, cache: Path | None = None) -> Sources:
        return Sources(httpx.Client(transport=httpx.MockTransport(self)), cache, pause=0)


def run(web: Web, *parts: Part, known: tuple[Part, ...] = (), **chosen: Any) -> checks.Result:
    return checks.check(parts, web.sources(), rules, Decisions(**chosen), NOW, known)


def excused(until: date, **other: Any) -> decided.HoleException:
    values: dict[str, Any] = {
        "part": "pypi:made-up",
        "hole": "CVE-1",
        "until": until,
        "why": "No fix yet. We do not call this function",
        "by": "a test",
        "on": date(2026, 12, 1),
    }
    return decided.HoleException(**(values | other))


# Licences


@pytest.mark.parametrize(
    "licence", ["GPL-3.0-or-later", "AGPL-3.0", "Proprietary", "MIT AND GPL-2.0"]
)
def test_a_licence_that_is_not_allowed_stops_the_check(licence: str) -> None:
    result = run(Web(), part(licence=licence))
    assert not result.passes(release=False)
    assert licence in result.findings[0].text


def test_a_licence_on_main_already_does_not_stop_the_next_person() -> None:
    known = part(licence="GPL-3.0-only")
    result = run(Web(), known, known=(known,))
    assert result.passes(release=False)
    assert not result.passes(release=True)


@pytest.mark.parametrize("licence", ["MIT", "Apache-2.0 OR BSD-3-Clause", "(MIT OR CC0-1.0)"])
def test_an_allowed_licence_passes(licence: str) -> None:
    result = run(Web(), part(licence=licence))
    assert result.passes(release=True)
    assert result.findings == ()


def test_the_registry_is_asked_when_the_lockfile_names_no_licence(tmp_path: Path) -> None:
    web = Web(licence="GPL-3.0-only")
    sources = web.sources(tmp_path / "licences.json")
    parts = [part(licence=""), part("@scope/other", kind=Kind.NPM, licence="")]
    result = checks.check(parts, sources, rules, Decisions(), NOW)
    assert [it.stops for it in result.findings] == [Stops.PUSH, Stops.PUSH]
    assert "https://registry.npmjs.org/@scope%2Fother/1.0" in web.asked
    # A version never changes its licence, so the second time nobody is asked.
    web.asked.clear()
    checks.check(parts, web.sources(tmp_path / "licences.json"), rules, Decisions(), NOW)
    assert not [url for url in web.asked if "osv.dev" not in url]


def test_two_licences_of_which_one_is_not_allowed_need_a_decision() -> None:
    choice = part(licence="GPL-3.0-or-later OR MIT")
    result = run(Web(), choice)
    assert result.findings[0].stops is Stops.PUSH
    assert "GPL-3.0-or-later is not allowed" in result.findings[0].text
    decision = decided.LicenceDecision(
        part="pypi:made-up",
        says="GPL-3.0-or-later OR MIT",
        licence="MIT",
        source="https://example.com",
        why="The user may choose",
        by="a test",
        on=date(2026, 12, 1),
    )
    result = run(Web(), choice, licences=(decision,))
    assert result.findings == ()
    assert result.licences[choice] == "MIT"
    # A later version with other words needs a new look.
    assert run(Web(), part(licence="GPL-3.0-only"), licences=(decision,)).findings


def test_no_licence_needs_a_decision() -> None:
    result = run(Web(licence=""), part(licence=""))
    assert result.findings[0].stops is Stops.PUSH
    assert "names no licence" in result.findings[0].text


def test_a_question_to_aryan_stops_a_release_and_not_the_work() -> None:
    question = decided.LicenceQuestion(
        part="pypi:nvidia-*",
        says="Proprietary",
        issue=134,
        why="Needed for training",
        by="a test",
        on=date(2026, 12, 1),
    )
    result = run(Web(), part("nvidia-cudnn", licence="Proprietary"), questions=(question,))
    assert result.passes(release=False)
    assert not result.passes(release=True)


# Known holes


def test_a_known_critical_hole_stops_the_change_and_the_release() -> None:
    new = part()
    result = run(Web(report("CVE-1")), new)
    assert not result.passes(release=False)
    assert "CVE-1, critical: A made-up hole. Closed in 2.0." in result.findings[0].text
    # When it is found in a part that we have already, others can go on with their work.
    result = run(Web(report("CVE-1")), new, known=(new,))
    assert result.passes(release=False)
    assert not result.passes(release=True)


@pytest.mark.parametrize(
    ("severity", "ships", "stops"),
    [
        ("HIGH", True, Stops.PUSH),
        ("HIGH", False, Stops.NOTHING),
        ("CRITICAL", False, Stops.PUSH),
        ("MODERATE", True, Stops.NOTHING),
        (None, True, Stops.PUSH),
        (None, False, Stops.NOTHING),
    ],
)
def test_what_ships_has_stricter_rules(severity: str | None, ships: bool, stops: Stops) -> None:
    ships_in = frozenset({Product.APP}) if ships else frozenset()
    result = run(Web(report("CVE-1", severity)), part(ships_in=ships_in))
    assert [it.stops for it in result.findings] == [stops]


def test_an_exception_holds_until_its_date() -> None:
    web = Web(report("GHSA-1", aliases=["CVE-1"]))
    result = run(web, part(), holes=(excused(date(2026, 12, 25)),))
    assert result.passes(release=True)
    assert "Accepted until 25 December 2026: No fix yet" in result.findings[0].text
    result = run(web, part(), holes=(excused(date(2026, 12, 24)),))
    assert not result.passes(release=True)
    assert "The exception ended on 24 December 2026." in result.findings[0].text
    assert not run(web, part(), holes=(excused(date(2027, 1, 1), part="npm:other"),)).passes(
        release=True
    )


def test_one_hole_with_several_numbers_counts_once() -> None:
    web = Web(
        report("PYSEC-1", None, aliases=["CVE-1"]),
        report("GHSA-1", "HIGH", aliases=["CVE-1"]),
        report("GHSA-2", "CRITICAL", withdrawn="2026-01-01T00:00:00Z"),
    )
    [hole] = web.sources().holes([part()])
    assert hole.ids == ("CVE-1", "GHSA-1", "PYSEC-1")
    assert hole.level is Level.HIGH


def test_a_malicious_package_stops_everything() -> None:
    new = part(ships_in=frozenset())
    result = run(Web(report("MAL-2026-1", None)), new, known=(new,))
    assert result.findings[0].stops is Stops.PUSH
    assert "this package is an attack" in result.findings[0].text


def test_all_pages_of_an_answer_are_read() -> None:
    web = Web(*(report(f"CVE-{number}") for number in range(7)), page=3)
    assert len(web.sources().holes([part("other"), part()])) == 7


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(503),
        httpx.Response(429),
        httpx.Response(403),
        httpx.Response(200, text="<html>Sign in to the network</html>"),
        httpx.Response(200, json={"results": []}),
        httpx.Response(200, json=[]),
        None,
    ],
    ids=["down", "busy", "refused", "a sign-in page", "too few answers", "a list", "no network"],
)
def test_without_the_database_the_check_says_not_checked(answer: httpx.Response | None) -> None:
    def fail(request: httpx.Request) -> httpx.Response | None:
        if request.url.host != "api.osv.dev":
            return None
        if answer is None:
            raise httpx.ConnectError("no route")
        return answer

    web = Web()
    web.fails = fail
    result = run(web, part())
    assert result.not_checked
    assert result.not_checked[0].startswith("Known holes: ")
    assert not result.passes(release=False)


def test_the_command_says_not_checked_and_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    client = httpx.Client(transport=httpx.MockTransport(refuse))
    monkeypatch.setattr(command, "web_client", lambda: client)
    monkeypatch.setattr(command, "all_parts", lambda *_root: [part()])
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    assert command.main(["check"]) == command.NOT_CHECKED
    shown = capsys.readouterr().out
    assert "NOT CHECKED. Known holes: api.osv.dev cannot be reached" in shown
    assert "Passed" not in shown


# Packages that somebody took over


def test_a_new_version_waits_seven_days() -> None:
    young = part(uploaded=NOW - timedelta(days=6, hours=23))
    result = run(Web(), young)
    assert result.findings[0].stops is Stops.PUSH
    assert "It is old enough on 25 December 2026, 13:00 UTC." in result.findings[0].text
    assert run(Web(), part(uploaded=NOW - timedelta(days=7))).findings == ()
    assert run(Web(), young, known=(young,)).findings[0].stops is Stops.RELEASE


def test_the_registry_says_how_old_an_npm_version_is() -> None:
    young = part("made-up-too", kind=Kind.NPM, uploaded=None)
    assert "24 December 2026" in run(Web(), young).findings[0].text
    unknown = part("made-up-too", "3.0", kind=Kind.NPM, uploaded=None)
    assert "does not say when made-up-too 3.0 appeared" in run(Web(), unknown).not_checked[0]


def test_an_urgent_version_needs_a_written_reason() -> None:
    urgent = decided.NewVersionException(
        part="pypi:made-up",
        version="1.0",
        why="Closes CVE-1",
        by="a test",
        on=date(2026, 12, 25),
    )
    young = part(uploaded=NOW - timedelta(hours=2))
    assert run(Web(), young, new_versions=(urgent,)).findings == ()
    assert run(Web(), part(version="1.1", uploaded=NOW), new_versions=(urgent,)).findings


def test_a_part_without_a_digest_stops_the_check() -> None:
    result = run(Web(), part(digests=()))
    assert "holds no digest" in result.findings[0].text
    assert not result.passes(release=False)


# How bad a hole is


@pytest.mark.parametrize(
    ("vector", "expected"),
    [
        # Examples from https://www.first.org/cvss/v3.1/examples
        ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", 9.8),
        ("CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:U/C:L/I:L/A:N", 5.4),
        ("CVSS:3.0/AV:N/AC:L/PR:N/UI:R/S:C/C:L/I:L/A:N", 6.1),
        ("CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H", 7.8),
        ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N", 0.0),
        # Worked out with FIRST's own calculator, https://www.first.org/cvss/calculator/cvss_score.js
        ("CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:H/SI:H/SA:H", 10.0),
        ("CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:N/VI:N/VA:N/SC:N/SI:N/SA:N", 0.0),
        ("CVSS:2.0/AV:N", None),
        ("CVSS:3.1/AV:N", None),
        ("nonsense", None),
    ],
)
def test_the_score_of_a_vector(vector: str, expected: float | None) -> None:
    assert score(vector) == expected


def test_the_scores_agree_with_the_calculator_of_first() -> None:
    file = Path(__file__).with_name("cvss4_examples.json")
    for vector, expected in json.loads(file.read_text("utf-8"))["scores"].items():
        assert 0 <= round(score(vector) or 0, 1) - expected < 0.11, vector


def test_a_hole_without_a_rating_is_not_taken_for_harmless() -> None:
    assert level_of({"id": "PSF-1"}) is Level.UNKNOWN
    assert level_of({"severity": [{"type": "CVSS_V9", "score": "CVSS:9.0/X:Y"}]}) is Level.UNKNOWN
    vector = "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"
    assert level_of({"severity": [{"score": vector}]}) is Level.CRITICAL


# Where the parts come from


def test_the_real_lists_can_be_read() -> None:
    parts = all_parts(ROOT)
    found = {item.key: item for item in parts}
    assert Product.APP in found["pypi:fastapi"].ships_in
    assert Product.APP in found["npm:react"].ships_in
    assert Product.APP in found["npm:electron"].ships_in
    assert Product.TRAINING in found["pypi:transformers"].ships_in
    assert Product.MODEL_SERVER in found["git:https://github.com/ggml-org/llama.cpp"].ships_in
    assert not found["pypi:pytest"].ships_in
    assert not found["npm:vitest"].ships_in
    assert not [item for item in parts if item.name.startswith("nx-")]
    assert not [item for item in parts if not item.digests]


def test_the_stored_decisions_can_be_read() -> None:
    assert decided.read().licences


def test_what_our_packages_need_ships_and_the_rest_does_not(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text(
        """
[[package]]
name = "nx-engine"
version = "0.1.0"
source = { editable = "engine" }
dependencies = [{ name = "a", extra = ["fast"] }]
[[package]]
name = "a"
version = "1.0"
source = { registry = "https://pypi.org/simple" }
wheels = [{ url = "u", hash = "sha256:1", upload-time = "2026-01-02T00:00:00Z" }]
[package.optional-dependencies]
fast = [{ name = "b", version = "2.0" }]
slow = [{ name = "c" }]
[[package]]
name = "b"
version = "1.0"
source = { registry = "https://pypi.org/simple" }
[[package]]
name = "b"
version = "2.0"
source = { git = "https://example.com/b" }
[[package]]
name = "c"
version = "1.0"
source = { registry = "https://pypi.org/simple" }
""",
        encoding="utf-8",
    )
    parts = python_lock(tmp_path, Path("uv.lock"), {"nx-engine": Product.APP})
    ships = {str(item): bool(item.ships_in) for item in parts}
    assert ships == {"a 1.0": True, "b 1.0": False, "b 2.0": True, "c 1.0": False}


def test_the_npm_lockfile_follows_links_and_aliases(tmp_path: Path) -> None:
    lock = {
        "importers": {
            "apps/desktop": {
                "dependencies": {"@nx/ui": {"version": "link:../../packages/ui"}},
                "devDependencies": {
                    "electron": {"version": "1.0.0"},
                    "vite": {"version": "1.0.0"},
                },
            },
            "packages/ui": {"dependencies": {"a": {"version": "1.0.0(b@2.0.0)"}}},
        },
        "packages": {
            name: {"resolution": {"integrity": "sha512-x"}}
            for name in ("a@1.0.0", "b@2.0.0", "electron@1.0.0", "vite@1.0.0", "tool@1.0.0")
        },
        "snapshots": {
            "a@1.0.0(b@2.0.0)": {"dependencies": {"alias": "b@2.0.0"}},
            "b@2.0.0": {},
            "electron@1.0.0": {"dependencies": {"tool": "1.0.0"}},
            "tool@1.0.0": {},
            "vite@1.0.0": {},
        },
    }
    (tmp_path / "pnpm-lock.yaml").write_text(json.dumps(lock), encoding="utf-8")
    ships = {str(item): bool(item.ships_in) for item in npm_lock(tmp_path)}
    assert ships == {
        "a 1.0.0": True,
        "b 2.0.0": True,
        "electron 1.0.0": True,
        "vite 1.0.0": False,
        "tool 1.0.0": False,
    }


def test_parts_of_packs_get_the_name_under_which_holes_are_listed() -> None:
    wheel = {"name": "Nvidia_ml.py-13.6-py3-none-any.whl", "homepage": "", "url": "", "sha256": ""}
    assert pack_part(wheel) == (Kind.PYPI, "nvidia-ml-py", "13.6")
    [python] = bundled_python(ROOT)
    assert python.purl.startswith("pkg:github/python/cpython@v3.12.")


def test_an_unknown_commit_makes_everything_new() -> None:
    assert command.parts_of("0" * 40) == []


def test_an_earlier_commit_is_read_from_git() -> None:
    known = subprocess.run(["git", "cat-file", "-e", "HEAD:uv.lock"], cwd=ROOT, capture_output=True)
    if known.returncode:
        pytest.skip("this copy of the source has no history")
    assert len(command.parts_of("HEAD")) > 100


# The file with the decisions


HOLE = """
[[hole]]
part = "npm:tar"
hole = "CVE-1"
until = {until}
why = "{why}"
by = "a test"
on = 2026-12-25
"""


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("[[hole", "cannot be read"),
        ("[[holes]]\n", "is not one of"),
        ("[[hole]]\npart = 'npm:tar'\n", "missing or unknown"),
        (HOLE.format(until="2027-12-25", why="x"), "1 to 90 days"),
        (HOLE.format(until="2026-12-25", why="x"), "1 to 90 days"),
        (HOLE.format(until='"soon"', why="x"), "has to be a date"),
        (HOLE.format(until="2027-01-25", why=""), "“why” has to be"),
    ],
)
def test_an_incomplete_decision_is_refused(tmp_path: Path, text: str, problem: str) -> None:
    file = tmp_path / "decisions.toml"
    file.write_text(text, encoding="utf-8")
    with pytest.raises(DecisionError, match=problem):
        decided.read(file)


def test_a_complete_exception_is_read(tmp_path: Path) -> None:
    file = tmp_path / "decisions.toml"
    file.write_text(HOLE.format(until="2027-01-25", why="No fix yet"), encoding="utf-8")
    assert decided.read(file).holes[0].until == date(2027, 1, 25)


def test_an_answer_with_an_error_status_is_not_checked() -> None:
    web = Web()
    web.fails = lambda _request: httpx.Response(404)
    with pytest.raises(NotChecked, match="status 404"):
        web.sources().licences([part(licence="")])
