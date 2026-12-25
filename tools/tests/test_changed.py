"""Which parts `nx check` looks at."""

from pathlib import Path

import pytest
from nx_tasks import changed, check
from nx_tasks.changed import scope_of
from nx_tasks.shell import python_files


def test_a_change_in_one_module_checks_only_that_module() -> None:
    scope = scope_of(["engine/nx_engine/modules/hello/service.py"])
    assert scope.modules == {"hello"}
    assert not scope.engine
    assert not scope.web


def test_a_change_in_the_core_checks_the_whole_engine() -> None:
    assert scope_of(["engine/nx_engine/core/db.py"]).engine


def test_a_changed_contract_lists_and_checks_every_module_that_uses_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(changed, "users_of", lambda _name: ["cost", "router"])
    scope = scope_of(["engine/nx_engine/contracts/pricing.py"])
    assert scope.contract_users == {"pricing": ["cost", "router"]}
    assert scope.modules == {"pricing", "cost", "router"}


def test_the_users_of_a_contract_are_found_in_the_code() -> None:
    assert "hello" not in changed.users_of("hello")
    # Every module that changes something writes to the activity log, so somebody uses this one.
    assert changed.users_of("security")


def test_a_change_in_documents_only_checks_documents() -> None:
    assert scope_of(["docs/architecture.md", "README.md"]).empty


def test_a_screen_checks_only_its_own_tests() -> None:
    scope = scope_of(["apps/desktop/src/renderer/features/hello/HelloScreen.tsx"])
    assert scope.features == {"hello"}
    assert scope.screens
    assert not scope.web


def test_a_lockfile_checks_the_licences_and_everything_that_uses_it() -> None:
    scope = scope_of(["uv.lock"])
    assert scope.packages_changed
    assert scope.engine


def test_an_acceptance_scenario_checks_types_and_nothing_else() -> None:
    scope = scope_of(["tests/acceptance/scenario_07/rollout.scenario.ts"])
    assert scope.scenarios and scope.screens
    assert not (scope.web or scope.engine or scope.features)
    assert scope_of(["tests/acceptance/run.py"]).packages == {"tests/acceptance"}


@pytest.mark.parametrize(
    "file",
    [
        "pnpm-lock.yaml",
        "workers/trainer/uv.lock",
        "engine/nx_engine/modules/security/supply/decisions.toml",
    ],
)
def test_a_list_of_packages_is_checked_for_licences_and_known_holes(file: str) -> None:
    assert scope_of([file]).packages_changed


def test_the_folder_tests_comes_after_the_packages_with_that_name() -> None:
    scope = scope_of(["pyproject.toml"])
    paths = check._test_paths(scope)
    assert paths.index("workers/trainer") < paths.index("tests/api")


def test_a_change_in_one_module_also_runs_the_small_rules_for_all() -> None:
    paths = check._test_paths(scope_of(["engine/nx_engine/modules/sources/service.py"]))
    assert set(check.RULES_FOR_EVERY_MODULE) < set(paths)


def test_installed_packages_are_not_our_code(tmp_path: Path) -> None:
    for name in (".venv/lib/theirs.py", "nx_trainer/ours.py", "ours.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).touch()
    found = [file.relative_to(tmp_path).as_posix() for file in python_files(tmp_path)]
    assert found == ["ours.py", "nx_trainer/ours.py"]
