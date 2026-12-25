"""Small tests that look at every module, hidden or not."""

import importlib

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from nx_engine.core.api import create_app
from nx_engine.core.modules import (
    ModuleFileError,
    ModuleInfo,
    all_modules,
    enabled_modules,
    read_module,
)
from nx_engine.core.settings import Settings
from nx_engine.testing import BASE_URL

# docs/architecture.md, "Repository layout and owners", plus the example module.
OWNERS = {
    "projects": "dev168",
    "fit": "dev6",
    "pricing": "dev6",
    "cost": "dev6",
    "sources": "dev170",
    "traces": "dev170",
    "curation": "dev18",
    "datasets": "dev24",
    "catalogue": "dev12",
    "llm": "dev12",
    "distill": "dev12",
    "training": "dev111",
    "compute": "dev223",
    "serving": "dev223",
    "evaluation": "dev172",
    "registry": "dev177",
    "monitoring": "dev177",
    "router": "dev149",
    "security": "dev200",
    "hello": "dev209",
    "publishing": "dev209",
    "desktop": "dev39",
    "api": "dev18",
}


def test_every_module_is_in_the_architecture() -> None:
    there = {module.name: module.owner for module in all_modules()}
    # Its owner adds the module `desktop` or `api` when it is ready, and the line above with it.
    assert there == OWNERS


@pytest.mark.parametrize("module", all_modules(), ids=lambda module: module.name)
def test_module_is_complete(module: ModuleInfo) -> None:
    api = importlib.import_module(f"{module.package}.api")
    models = importlib.import_module(f"{module.package}.models")
    service = importlib.import_module(f"{module.package}.service")
    assert isinstance(api.router, APIRouter)
    tables = models.Base.metadata.tables
    assert [name for name in tables if not name.startswith(f"{module.name}_")] == []
    if module.enabled:
        assert callable(service.create), "the registry calls create() to get the module"
    assert set(module.depends_on) <= set(OWNERS) - {module.name}


def test_the_app_starts_with_every_module(settings: Settings) -> None:
    everything = Settings(
        data_dir=settings.data_dir, token=settings.token, enable_modules=frozenset(OWNERS)
    )
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(create_app(everything), BASE_URL, headers=headers) as client:
        status = client.get("/api/v1/core/status").json()
    assert status["workspace_problem"] is None
    assert {module["source"] for module in status["modules"]} == {"real"}


def test_a_disabled_module_adds_no_route_table_or_menu_entry(settings: Settings) -> None:
    from nx_engine.core import db
    from sqlalchemy import inspect

    def look(disable_modules: frozenset[str] = frozenset()) -> tuple[bool, bool, bool]:
        folder = settings.data_dir / str(len(disable_modules))
        chosen = Settings(data_dir=folder, token="t", disable_modules=disable_modules)
        app = create_app(chosen)
        with TestClient(app, BASE_URL, headers={"Authorization": "Bearer t"}) as client:
            route = client.get("/api/v1/hello/greetings").status_code == 200
            table = "hello_greetings" in inspect(db.current().engine).get_table_names()
            modules = client.get("/api/v1/core/status").json()["modules"]
            # The app shows the menu entries and screens of the modules that are "real".
            shown = {"name": "hello", "title": "Hello", "source": "real"} in modules
        return route, table, shown

    assert look() == (True, True, True)
    assert look(disable_modules=frozenset({"hello"})) == (False, False, False)


def test_a_mistake_in_module_toml_is_named(tmp_path) -> None:
    file = tmp_path / "module.toml"
    file.write_text('title = "X"\nowner = "me"\nenabeld = true\n', encoding="utf-8")
    with pytest.raises(ModuleFileError, match="enabeld"):
        read_module(tmp_path)
    file.write_text('title = "X"\nowner = "me"\nenabled = "yes"\n', encoding="utf-8")
    with pytest.raises(ModuleFileError, match="`enabled` is missing or is not a bool"):
        read_module(tmp_path)


def test_an_unknown_module_name_is_refused() -> None:
    with pytest.raises(ModuleFileError, match="There is no module named nope"):
        enabled_modules(enable={"nope"})
