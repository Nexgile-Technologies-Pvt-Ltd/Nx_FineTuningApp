"""Which parts `nx check` looks at."""

import pytest
from nx_tasks import changed
from nx_tasks.changed import scope_of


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
