"""Who answers behind a contract: the real module, its stand-in, or nobody."""

import logging
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.hello import Hello
from nx_engine.contracts.projects import Projects
from nx_engine.core import registry
from nx_engine.core.api import create_app
from nx_engine.core.db import Database
from nx_engine.core.modules import ModuleInfo, all_modules, in_start_order
from nx_engine.core.settings import Settings
from nx_engine.fakes.hello import FakeHello
from nx_engine.testing import BASE_URL


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    others = frozenset(module.name for module in all_modules()) - {"hello"}
    app = create_app(replace(settings, disable_modules=others))

    @app.get("/api/v1/test/projects")
    def uses_projects() -> str:
        return str(registry.get(Projects).list_lines("x"))

    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(app, BASE_URL, headers=headers, raise_server_exceptions=False) as opened:
        yield opened


def test_a_mix_of_real_and_made_up_parts_is_shown_as_sample_data(client: TestClient) -> None:
    before = client.get("/api/v1/core/status").json()
    assert before["sample_data_from"] == []
    registry.get(Projects)
    after = client.get("/api/v1/core/status").json()
    assert after["sample_data_from"] == ["projects"]
    source = {module["name"]: module["source"] for module in after["modules"]}
    assert (source["hello"], source["projects"]) == ("real", "fake")


def test_a_call_to_a_part_that_is_switched_off_gives_a_clear_error(settings: Settings) -> None:
    release = replace(settings, allow_fakes=False, disable_modules=frozenset({"projects"}))
    app = create_app(release)

    @app.get("/api/v1/test/projects")
    def uses_projects() -> str:
        return str(registry.get(Projects))

    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(app, BASE_URL, headers=headers) as client:
        answer = client.get("/api/v1/test/projects")
    assert answer.status_code == 503
    assert answer.json()["code"] == "core.module_not_available"
    title = next(module.title for module in all_modules() if module.name == "projects")
    assert title in answer.json()["detail"]
    assert answer.json()["next_step"]


def test_a_test_can_give_its_own_implementation(workspace: Database) -> None:
    mine = FakeHello()
    registry.current().provide(Hello, mine)
    assert registry.get(Hello) is mine


def test_something_that_is_not_a_contract_is_refused() -> None:
    with pytest.raises(TypeError, match="not a contract"):
        registry.get(FakeHello)


def info(name: str, *needs: str) -> ModuleInfo:
    here = all_modules()[0].path
    return ModuleInfo(name, name.title(), "dev209", True, needs, here)


def test_a_module_starts_after_the_ones_it_depends_on() -> None:
    modules = [info("a", "c"), info("b"), info("c", "b", "missing")]
    assert [module.name for module in in_start_order(modules)] == ["b", "c", "a"]


def test_modules_that_depend_on_each_other_still_start() -> None:
    modules = [info("a", "b"), info("b", "a"), info("c", "a")]
    assert {module.name for module in in_start_order(modules)} == {"a", "b", "c"}


def test_every_module_starts_and_stops_and_one_that_fails_does_not_stop_the_others(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from nx_engine.core import host

    calls: list[str] = []

    def service_of(module: ModuleInfo) -> object:
        def start() -> None:
            calls.append(f"start {module.name}")
            if module.name == "projects":
                raise RuntimeError("broken")

        return SimpleNamespace(start=start, stop=lambda: calls.append(f"stop {module.name}"))

    monkeypatch.setattr(host, "_service_of", service_of)
    chosen = Settings(
        data_dir=settings.data_dir, token="t", enable_modules=frozenset({"projects", "hello"})
    )
    with (
        caplog.at_level(logging.ERROR),
        TestClient(create_app(chosen), BASE_URL, headers={"Authorization": "Bearer t"}) as client,
    ):
        assert client.get("/api/v1/hello/greetings").status_code == 200
    ours = sorted(call for call in calls if call.split()[1] in ("projects", "hello"))
    assert ours == ["start hello", "start projects", "stop hello"]
    assert "`projects` could not start" in caplog.text


def test_a_part_that_a_test_has_replaced_is_stopped_too(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise its threads go on, and the closed workspace stays in memory until the last test."""
    from nx_engine.core import host

    stopped: list[object] = []

    def service_of(module: ModuleInfo) -> object:
        if module.name != "hello":
            return SimpleNamespace()
        return SimpleNamespace(stop=lambda: stopped.append(registry.get(Hello)))

    monkeypatch.setattr(host, "_service_of", service_of)
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(create_app(settings), BASE_URL, headers=headers):
        real, *stand_ins = registry.get(Hello), FakeHello(), FakeHello()
        for stand_in in stand_ins:
            registry.current().provide(Hello, stand_in)
    assert stopped == [stand_ins[-1], real]
