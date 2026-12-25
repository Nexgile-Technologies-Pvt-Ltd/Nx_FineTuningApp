"""Each changing route of the whole app leaves an entry in the activity log (#187, ADM-4)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from nx_engine.core.api import create_app
from nx_engine.core.modules import CORE, all_modules
from nx_engine.core.settings import Settings
from nx_engine.modules.security.audit.routes import (
    CHANGING,
    MARK,
    known_routes,
    leaves,
    texts_in,
    undeclared,
)


@pytest.fixture(scope="module")
def paths(tmp_path_factory: pytest.TempPathFactory) -> Mapping[str, Mapping[str, Any]]:
    """Every route of every module, also of those that are still hidden."""
    settings = Settings(
        data_dir=tmp_path_factory.mktemp("data"),
        enable_modules=frozenset(module.name for module in all_modules()),
    )
    found: Mapping[str, Mapping[str, Any]] = create_app(settings).openapi()["paths"]
    return found


def test_each_changing_route_names_its_entry(paths: Mapping[str, Mapping[str, Any]]) -> None:
    recorded = {module.name: texts_in(module.path) for module in (CORE, *all_modules())}
    problems = list(undeclared(paths, recorded, known_routes()))
    assert not problems, "\n" + "\n".join(problems)


KINDS = {
    "data reads": {"security": ["data.read"]},
    "generation calls": {"llm": ["llm.call_started", "llm.call_ended"]},
    "jobs": {"datasets": ["datasets.run_started"], "training": ["training.run_started"]},
    "tests": {"evaluation": ["evaluation.run_started", "evaluation.run_finished"]},
    "approvals": {"registry": ["registry.gate_approved", "registry.gate_decided"]},
    "deployments": {"serving": ["serving.switched"], "router": ["router.move_started"]},
    "policy changes": {"router": ["router.policy_activated"], "registry": ["registry.gate_set"]},
}
"""What ADM-4 asks for, and entries of today by the module that leaves them."""


@pytest.mark.parametrize("kind", list(KINDS))
def test_each_kind_of_action_of_the_requirement_has_its_entry(kind: str) -> None:
    recorded = {it.name: texts_in(it.path) for it in all_modules() if it.name in KINDS[kind]}
    declared = {f"/api/v1/{it}/made-up": {"post": {MARK: KINDS[kind][it]}} for it in recorded}
    assert len(declared) == len(KINDS[kind])
    assert list(undeclared(declared, recorded, {})) == []


def test_a_new_route_without_an_entry_is_found() -> None:
    texts = {"x": frozenset({"x.thing_added", "x.pack_", "installed", "thing_moved"})}

    def problems(declared: object) -> list[str]:
        route = {} if declared is None else {MARK: declared}
        return list(undeclared({"/api/v1/x/things": {"post": route, "get": {}}}, texts, {}))

    assert "does not say which entry" in problems(None)[0]
    assert "nothing in the module records" in problems(["x.other"])[0]
    assert "not the name of an action" in problems(["added"])[0]
    assert "empty" in problems([])[0]
    assert "reason is missing" in problems("no")[0]
    assert problems(["x.thing_added"]) == []
    assert problems(["x.pack_installed", "x.thing_moved"]) == []
    assert problems("Changes nothing: a preview.") == []


def test_routes_that_are_left_out_of_the_description(tmp_path: Path) -> None:
    """The list comes from the description of the API, so no route may be missing there."""
    for module in all_modules():
        for file in module.path.glob("*.py"):
            assert "include_in_schema=False" not in file.read_text(encoding="utf-8"), file


def test_the_kinds_of_routes() -> None:
    assert {"post", "put", "patch", "delete"} == CHANGING
    assert leaves("a.b") == {MARK: ["a.b"]}
