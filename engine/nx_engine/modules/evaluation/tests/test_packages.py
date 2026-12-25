"""E16.11: graders that a customer wrote, as packages. The packages here are made up."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Iterator, Mapping
from dataclasses import replace

import pytest

from nx_engine.contracts.evaluation import EvaluationRun, GateStatus, Rule, RuleStatus, RunState
from nx_engine.modules.evaluation.cases import GraderConfig, GraderRule
from nx_engine.modules.evaluation.graders import GraderInput, GraderSettingsError, GradeStatus
from nx_engine.modules.evaluation.graders.package import (
    PREFIX,
    GraderPackageError,
    check_package,
    read_package,
    sample,
)
from nx_engine.modules.evaluation.graders.sandbox import Sandbox
from nx_engine.modules.evaluation.packages import (
    PackageInUseError,
    PackageNotFoundError,
    StoredPackage,
)
from nx_engine.modules.evaluation.plan import SideName
from nx_engine.modules.evaluation.tests.helpers import LINE, open_case
from nx_engine.modules.evaluation.tests.world import CANDIDATE, LIVE, World

EASY = """
def grade(question, answer, reference):
    return {"passed": answer == reference, "reason": "Sample rule 1."}
"""
STRICT = """
def grade(question, answer, reference, settings, data, passages):
    number = int(answer.split()[-1]) if answer.split()[-1].isdigit() else -1
    return {
        "passed": answer == reference and number >= settings["lowest"],
        "reason": "Sample rule 2, for " + data["about"]["what"] + ".",
    }
"""
EXAMPLES = [
    {"answer": "Sample answer 50", "reference": "Sample answer 50", "passed": True},
    {"answer": "Something else", "reference": "Sample answer 50", "passed": False},
]


def manifest(**changes: object) -> dict[str, object]:
    first = {"format": "nx-grader/1", "name": "sample-rule", "version": "1.0", "title": "Rule"}
    return {**first, **changes}


def package(
    code: str = EASY,
    *,
    about: Mapping[str, object] | None = None,
    examples: list[dict[str, object]] | None = None,
    more: Mapping[str, str] | None = None,
    without: str = "",
    folder: str = "",
) -> bytes:
    files = {
        "grader.json": json.dumps(about if about is not None else manifest()),
        "grader.py": code,
        "examples.jsonl": "\n".join(map(json.dumps, EXAMPLES if examples is None else examples)),
        **(more or {}),
    }
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            if name != without:
                archive.writestr(folder + name, text)
    return made.getvalue()


SECOND = package(
    STRICT,
    about=manifest(
        version="2.0",
        settings=[{"name": "lowest", "label": "Lowest", "kind": "number", "default": 5}],
    ),
    more={"data/about.json": '{"what": "claims"}'},
)


@pytest.fixture(scope="module")
def box() -> Iterator[Sandbox]:
    with Sandbox() as made:
        yield made


@pytest.fixture
def world() -> Iterator[World]:
    made = World()
    yield made
    made.sandbox.close()


def project(world: World) -> str:
    return world.projects.get_line(LINE).project_id


def add(world: World, content: bytes) -> StoredPackage:
    return world.service.packages.add(project(world), content)


def using(added: StoredPackage, **settings: object) -> list[GraderConfig]:
    return [GraderConfig(id="own", kind=f"{PREFIX}{added.id}", settings=settings)]


# --- The file ---


def test_the_sample_package_works_and_shows_every_part(box: Sandbox) -> None:
    found, examples = read_package(sample())
    check_package(found, examples, box)
    assert (found.name, found.version, found.examples) == ("right-department", "1.0.0", 6)
    assert found.settings and found.data and "Sample" in found.description
    assert sample() == sample()


def test_the_folder_itself_may_be_in_the_file_and_other_programs_leave_things() -> None:
    plain, _ = read_package(package())
    junk = {"__MACOSX/._grader.py": "x", ".DS_Store": "x", "README.md": "How to use it"}
    packed, _ = read_package(package(folder="My grader ü/", more=junk))
    assert packed == plain


@pytest.mark.parametrize(
    ("content", "says"),
    [
        (b"no file", "A package is a ZIP file"),
        (package()[:-60], "A package is a ZIP file"),
        (package(without="grader.py"), "no file “grader.py”"),
        (package(without="examples.jsonl"), "no file “examples.jsonl”"),
        (package(more={"helper.py": "x = 1"}), "“helper.py” does not belong"),
        (package(more={"../../evil.json": "{}"}), "does not belong"),
        (package(more={"data/list.json": "{broken"}), "“data/list.json” is not valid JSON"),
        (package(about={}), "“grader.json” is not right. “format”"),
        (package(about=manifest(version="")), "“version”"),
        (package(about=manifest(name="Not a name")), "“name”"),
        (package(about=manifest(runs="rm -rf /")), "“runs”"),
        (package(examples=EXAMPLES[:1]), "one answer that passes and one that fails"),
        (package(examples=[{"answer": 3}]), "Example 1 in “examples.jsonl” is not right"),
        (package(more={"data/big.json": json.dumps("a" * 5_000_000)}), "larger than 4 MB"),
        (package(more={f"data/d{n}.json": "1" for n in range(60)}), "more than 50 files"),
    ],
)
def test_a_wrong_package_is_refused_and_the_part_is_named(content: bytes, says: str) -> None:
    with pytest.raises(GraderPackageError) as refused:
        read_package(content)
    assert says in refused.value.detail


@pytest.mark.parametrize(
    ("code", "says"),
    [
        ("def grade(question, answer, reference):\n    return True\n", "Example 2 has to fail"),
        ("def other():\n    return True\n", "no function “grade"),
        ("def grade(question, answer, reference):\n  return (\n", "syntax error"),
        ("def grade(q, a, r, network):\n    return True\n", "asks for “network”"),
        ("def grade(q, a, r):\n    return open('/etc/passwd').read()\n", "Example 1 does not work"),
        ("import socket\ndef grade(q, a, r):\n    return True\n", "Example 1 does not work"),
        ("import os\ndef grade(q, a, r):\n    return os.environ\n", "Example 1 does not work"),
        ("def grade(q, a, r):\n    while True:\n        pass\n", "longer than"),
        ("def grade(q, a, r):\n    return 'yes'\n", "Example 1 does not work"),
    ],
)
def test_a_package_that_does_not_do_what_it_says_is_not_added(
    world: World, code: str, says: str
) -> None:
    with pytest.raises(GraderPackageError) as refused:
        add(world, package(code))
    assert says in refused.value.detail
    assert world.service.packages.of_project(project(world)) == []


def test_a_default_that_does_not_fit_its_setting_is_refused(world: World) -> None:
    setting = {"name": "lowest", "label": "Lowest", "kind": "number", "default": "five"}
    with pytest.raises(GraderPackageError, match="Lowest"):
        add(world, package(about=manifest(settings=[setting])))


# --- In a project ---


def test_the_same_package_is_added_once_and_a_changed_one_needs_a_new_version(
    world: World,
) -> None:
    first = add(world, package())
    assert add(world, package(folder="again/")).id == first.id
    with pytest.raises(GraderPackageError, match="has another package") as refused:
        add(world, package(EASY + "\n# changed\n"))
    assert "new version" in refused.value.next_step
    second = add(world, SECOND)
    listed = world.service.packages.of_project(project(world))
    assert [(one.id, one.version, one.newest) for one in listed] == [
        (second.id, "2.0", True),
        (first.id, "1.0", False),
    ]
    kinds = {one.kind: one.newer_kind for one in world.service.grader_kinds(LINE)}
    assert kinds[f"{PREFIX}{first.id}"] == f"{PREFIX}{second.id}"
    assert world.audit.actions().count("evaluation.grader_package_added") == 2


def test_an_own_grader_is_one_more_kind_for_the_lines_of_its_project(world: World) -> None:
    added = add(world, SECOND)
    [kind] = [one for one in world.service.grader_kinds(LINE) if one.kind.startswith(PREFIX)]
    assert (kind.kind, kind.label) == (f"{PREFIX}{added.id}", "Rule 2.0")
    assert [setting.name for setting in kind.settings] == ["lowest"]
    assert kind.newer_kind is None
    assert not any(one.kind.startswith(PREFIX) for one in world.service.grader_kinds(None))


def test_a_package_of_another_project_is_refused(world: World) -> None:
    others = next(p.id for p in world.projects.list_projects() if p.id != project(world))
    foreign = world.service.packages.add(others, package())
    with pytest.raises(PackageNotFoundError):
        world.service.usable_graders(LINE, using(foreign))
    answers = [GraderInput(question="", answer="a", reference="a")]
    for line_id in (LINE, None):
        with pytest.raises(PackageNotFoundError):
            world.service.try_graders(using(foreign), GraderRule.ALL, answers, line_id=line_id)


def test_wrong_settings_are_refused_before_a_test_set_has_them(world: World) -> None:
    added = add(world, SECOND)
    with pytest.raises(GraderSettingsError, match="Lowest"):
        world.service.usable_graders(LINE, using(added, lowest="many"))
    with pytest.raises(GraderSettingsError, match="no setting"):
        world.service.usable_graders(LINE, using(added, highest=3))


def test_a_version_in_use_cannot_be_removed(world: World) -> None:
    used, free = add(world, package()), add(world, SECOND)
    graders = world.service.usable_graders(LINE, using(used))
    world.test_set(5, graders=graders)
    with pytest.raises(PackageInUseError, match="Sample claims"):
        world.service.packages.remove(used.id)
    world.service.packages.remove(free.id)
    [left] = world.service.packages.of_project(project(world))
    assert (left.id, left.used_by) == (used.id, ("Sample claims",))
    with pytest.raises(PackageNotFoundError):
        world.service.packages.remove(free.id)


def test_an_exported_test_set_brings_its_own_graders_along(world: World) -> None:
    added = add(world, SECOND)
    own = GraderConfig(id="own", kind=f"{PREFIX}{added.id}", settings={"lowest": 50})
    test_set = world.test_set([open_case(n) for n in range(3)], graders=[own])
    lines = list(world.service.export_test_set(test_set.id))

    other = World()
    try:
        moved = other.service.import_test_set(LINE, lines, note="Sample")
        info = other.service.test_sets.info(moved.id)
        [stored] = other.service.packages.of_project(project(other))
        assert stored.digest == added.digest
        assert info.graders == (replace(own, kind=f"{PREFIX}{stored.id}", name="Rule 2.0"),)
        assert other.run(moved).state is RunState.SUCCEEDED
        # Once more adds nothing, because the same package is there.
        other.service.import_test_set(LINE, lines, note="Sample")
        assert len(other.service.packages.of_project(project(other))) == 1
        # Without its package, the grader is an unknown one.
        head = json.loads(lines[0]) | {"own_graders": {}}
        with pytest.raises(PackageNotFoundError):
            other.service.import_test_set(LINE, [json.dumps(head), *lines[1:]], note="Sample")
    finally:
        other.sandbox.close()


def test_the_packages_go_with_their_project(world: World) -> None:
    add(world, package())
    participant = world.service.line
    [holding] = participant.project_holdings(project(world))
    assert (holding.kind, holding.count) == ("own graders", 1)
    participant.delete_project(project(world))
    assert world.service.packages.of_project(project(world)) == []


# --- In runs, in the gate and in comparisons ---


def failed(run: EvaluationRun, world: World) -> int:
    return sum(not case.passed for case in world.service.runs.subject_cases(run.id))


def test_an_own_grader_works_in_a_run_in_a_comparison_and_in_the_gate(world: World) -> None:
    added = add(world, SECOND)
    graders = world.service.usable_graders(LINE, using(added, lowest=10))
    test_set = world.test_set([open_case(n, critical=n < 3) for n in range(100)], graders=graders)
    world.llm.wrong[LIVE] = set(range(20, 30))
    run = world.run(test_set)

    # The run: the grader lets nothing below 10 pass, although all answers are right.
    assert run.score is not None and (run.score.passed, run.score.cases) == (90, 100)

    # The comparison: the same grader judged the live version, on the same cases.
    assert run.against_live is not None and run.against_live.comparison is not None
    assert (run.against_live.comparison.fixed, run.against_live.comparison.broken) == (10, 0)

    # The gate: three critical cases fail, only because of this grader.
    gate = world.service.gate(CANDIDATE)
    assert gate.status is GateStatus.NOT_PASSED
    critical = next(rule for rule in gate.rules if rule.rule is Rule.CRITICAL_CASES)
    assert critical.status is RuleStatus.FAILED


def test_a_new_version_of_a_grader_leaves_old_results_as_they_are(world: World) -> None:
    first = add(world, package())
    graders = world.service.usable_graders(LINE, using(first))
    test_set = world.test_set([open_case(n) for n in range(40)], graders=graders)
    old = world.run(test_set)
    assert failed(old, world) == 0

    second = add(world, SECOND)
    # Nothing changes by itself.
    assert failed(world.run(test_set), world) == 0
    changed = world.service.change_test_set(
        test_set.id,
        base_version=test_set.version,
        reason="Use the stricter rule",
        add=[],
        update=[],
        remove=[],
        allow=[],
        drop_blind=False,
        graders=using(second),
        grader_rule=None,
        system_prompt=...,
        put_in_use=True,
    )
    new = world.run(changed)
    assert failed(new, world) == 5
    assert failed(world.service.get_run(old.id), world) == 0
    names = [world.service.grader_names(world.service.get_run(run.id)) for run in (old, new)]
    assert names == [{"own": "Rule 1.0"}, {"own": "Rule 2.0"}]


def test_a_grader_that_breaks_later_is_an_error_and_never_a_pass(world: World) -> None:
    code = "def grade(q, a, r):\n    return a == r and 1 / (int(a.split()[-1]) - 7) != 0\n"
    added = add(world, package(code))
    test_set = world.test_set(10, graders=world.service.usable_graders(LINE, using(added)))
    run = world.run(test_set)
    assert run.score is not None and (run.score.passed, run.score.errors) == (9, 1)
    [entry] = [one for one in world.service.runs.subject_cases(run.id) if not one.passed]
    detail = world.service.reports.case(run.id, entry.case_id)
    subject = next(side for side in detail.sides if side.side is SideName.SUBJECT)
    assert GradeStatus.ERROR.value in repr(subject)
