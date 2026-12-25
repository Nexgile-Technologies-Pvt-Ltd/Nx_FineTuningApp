"""Smaller builds of a version (SRV-8), and the form that each version keeps. The model servers
are stand-ins, the processes and the connections are real."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.compute import PackKind
from nx_engine.contracts.evaluation import GateStatus, Subject
from nx_engine.contracts.registry import Version, VersionOrigin
from nx_engine.contracts.serving import (
    Endpoint,
    Engine,
    ModelRef,
    NotEnoughMemoryError,
    NotReleasedError,
    Purpose,
    ServingError,
    StartFailedError,
    SwitchState,
)
from nx_engine.core.db import Database
from nx_engine.fakes.catalogue import make_model
from nx_engine.fakes.compute import FakeCompute, workstation
from nx_engine.fakes.registry import SAMPLE_LINE_ID as LINE
from nx_engine.modules.serving.builds import BuildError, Choice, Making, Step, form_with
from nx_engine.modules.serving.conversion import Precision
from nx_engine.modules.serving.forms import Form

from .support import BASE, GB, World, eventually
from .test_lines import Town

FULL, EIGHT, FOUR = (Form(Engine.LLAMA_CPP, p) for p in Precision)
TEST, CHAT = Purpose.EVALUATION, Purpose.TEST_CHAT


@pytest.fixture
def world(workspace: Database, tmp_path: Path) -> Iterator[World]:
    made = World(workspace, tmp_path)
    made.add_base("the base", parameters=8_000_000_000)
    yield made
    made.close()


@pytest.fixture
def town(workspace: Database, tmp_path: Path) -> Iterator[Town]:
    made = Town(workspace, tmp_path)
    yield made
    made.serving.lines.close()
    made.close()


@pytest.fixture
def small_town(workspace: Database, tmp_path: Path) -> Iterator[Town]:
    """A town whose computer can be changed."""
    packs = {PackKind.MODEL_SERVER: Path("/sample/packs/model_server")}
    made = Town(workspace, tmp_path, FakeCompute(packs=packs))
    made.add_base("the base", parameters=8_000_000_000)
    yield made
    made.serving.lines.close()
    made.close()


def precision(world: World, version: Version, purpose: Purpose = CHAT) -> str | None:
    """Load it once, and look."""
    endpoint = world.ready(world.controller.start(ModelRef.version(version.id), purpose))
    world.controller.stop(endpoint.id)
    return endpoint.precision


# --- a version keeps its form ---


def test_a_version_answers_in_the_form_of_its_first_load(world: World) -> None:
    one, two, three = (world.adapter(says) for says in ("one", "two", "three"))
    world.set_memory(total=64 * GB, free=60 * GB)
    assert precision(world, one, TEST) == "8 bit"
    world.set_memory(total=48 * GB, free=48 * GB, on_gpu=True)
    assert precision(world, two) == "16 bit"
    assert precision(world, one) == "8 bit"  # Its tests measured this one.
    world.set_memory(total=12 * GB, free=12 * GB)
    assert precision(world, three) == "4 bit"
    with pytest.raises(NotEnoughMemoryError, match="with 8 bit weights") as refused:
        world.controller.start(ModelRef.version(one.id), CHAT)
    assert "Make a smaller build" in refused.value.next_step


def test_two_forms_of_the_same_weights_never_share_a_server(world: World) -> None:
    one, two = world.adapter("one"), world.adapter("two")
    world.set_memory(total=64 * GB, free=60 * GB)
    precision(world, one)
    world.set_memory(total=48 * GB, free=48 * GB, on_gpu=True)
    found = [
        world.ready(world.controller.start(ref, CHAT))
        for ref in (ModelRef.version(one.id), ModelRef.version(two.id), ModelRef.base(BASE))
    ]
    assert [it.precision for it in found] == ["8 bit", "16 bit", "16 bit"]
    assert len(world.servers()) == 2
    assert [world.said(it) for it in found] == ["one", "two", "the base"]


def test_a_version_that_never_answered_has_no_form_yet(world: World) -> None:
    broken = world.adapter("breaks the server")
    world.set_memory(total=64 * GB, free=60 * GB)
    with pytest.raises(StartFailedError):
        world.ready(world.controller.start(ModelRef.version(broken.id), CHAT))
    assert world.forms.known(broken.id) is None


def test_nobody_else_sees_or_uses_a_trial(world: World) -> None:
    version = world.adapter("one")
    ref = ModelRef.version(version.id)
    world.set_memory(total=64 * GB, free=60 * GB)
    trial = world.ready(world.controller.try_out(ref, FOUR))
    assert trial.precision == "4 bit"
    assert world.controller.endpoints() == []
    assert [e.id for e in world.controller.endpoints(with_trials=True)] == [trial.id]
    assert world.forms.known(version.id) is None  # Its own form is still open.
    other = world.ready(world.controller.start(ref, TEST))
    assert other.id != trial.id
    assert other.precision == "8 bit"
    world.controller.stop(trial.id)
    assert world.said(other) == "one"


# --- a build ---


def make(town: Town, version: Version, form: Form = FOUR, *, with_tests: bool = True) -> Making:
    """What the job does."""
    job = town.builds.make(version.id, form, with_tests=with_tests)
    original, wanted, tests = town.asked[-1]
    town.builds.begin(job, original.id, wanted, with_tests=tests)
    making = town.builds.look(job)
    assert making is not None
    eventually(lambda: making.is_over, 30)
    town.builds.end(job)
    return making


def made(town: Town, version: Version, form: Form = FOUR) -> Version:
    making = make(town, version, form)
    assert making.problem is None, making.problem.detail
    assert making.version_id is not None
    town.catalogue.models[making.version_id] = make_model(making.version_id, base_model_id=BASE)
    return town.registry.get(making.version_id)


def ask_for(town: Town, version: Version, purpose: Purpose) -> Endpoint:
    return town.ready(town.serving.start(ModelRef.version(version.id), purpose))


@pytest.mark.parametrize("merged", [False, True])
def test_a_build_is_a_version_of_its_own_that_says_how_it_was_made(
    town: Town,
    merged: bool,
) -> None:
    original = town.released("one", merged=merged)
    build = made(town, original)
    assert build.origin is VersionOrigin.BUILD
    assert (build.parent_version_id, build.line_id) == (original.id, original.line_id)
    assert (build.files, build.base, build.datasets) == (
        original.files,
        original.base,
        original.datasets,
    )
    settings = dict(build.settings)
    assert settings.items() >= dict(original.settings).items()
    assert (settings["build_server"], settings["build_bits"]) == ("llama_cpp", 4)
    assert settings["build_method"] == "GGUF Q4_K_M"
    assert str(settings["build_tool"]).startswith("model_server ")
    made_files = ["build_model_sha256"] + ([] if merged else ["build_adapter_sha256"])
    assert all(len(str(settings[name])) == 64 for name in made_files)
    assert ("build_adapter_sha256" in settings) is not merged

    noted = town.security.audit.entries[-1]
    assert noted.details["original_version_id"] == original.id
    assert (noted.object_id, noted.details["method"]) == (build.id, "GGUF Q4_K_M")
    # Its tests and its users get exactly this build.
    assert ask_for(town, build, TEST).precision == "4 bit"
    assert ask_for(town, original, TEST).precision == "8 bit"


def test_a_build_serves_only_after_its_own_release(town: Town) -> None:
    original = town.released("one")
    town.live(original)
    build = made(town, original)
    with pytest.raises(NotReleasedError):
        town.serving.switch(LINE, build.id)
    route = town.serving.route(LINE)
    assert route and route.version_id == original.id
    town.registry.allow(build.id)
    town.live(build)
    route = town.serving.route(LINE)
    assert route and route.endpoint.precision == "4 bit"


def test_projects_gets_memory_and_speed_of_both(town: Town) -> None:
    original = town.released("one")
    assert town.serving.lines.builds(LINE) == []
    build = made(town, original)
    first, second = town.serving.lines.builds(LINE)
    assert (first.version_id, first.original_version_id) == (original.id, original.id)
    assert (second.version_id, second.original_version_id) == (build.id, original.id)
    assert (first.bits, second.bits) == (8, 4)
    assert (first.method, second.method) == ("GGUF Q8_0", "GGUF Q4_K_M")
    for one in (first, second):
        assert one.memory_bytes
        assert not one.memory_is_measured
        assert one.speed
        assert one.speed.tokens_per_second > 0
        assert one.speed.device == workstation().processor
    assert town.serving.lines.builds("another line") == []
    town.serving.lines.delete_line(LINE)
    assert town.serving.lines.builds(LINE) == []


def test_the_build_gets_the_same_tests_as_its_original(town: Town) -> None:
    original = town.released("one")
    first = town.evaluation.run(
        next(iter(town.evaluation.test_sets)), Subject.version(original.id), include_blind=True
    )
    gate = replace(
        town.evaluation.set_gate(original.id, GateStatus.PASSED),
        run_id=first.id,
        safety_run_id=None,
        general_run_id=None,
    )
    town.evaluation.gates[original.id] = gate
    making = make(town, original)
    assert making.no_tests is None
    (run,) = (town.evaluation.get_run(run_id) for run_id in making.tests)
    assert run.subject.version_id == making.version_id
    assert (run.test_set_id, run.test_set_version, run.included_blind) == (
        first.test_set_id,
        first.test_set_version,
        first.included_blind,
    )


def test_without_tests_of_the_original_it_says_so(town: Town) -> None:
    making = make(town, town.released("one"))
    assert making.version_id
    assert making.tests == ()
    assert making.no_tests == "v1 has no finished test that this build could repeat."


def test_only_the_wanted_tests_start(town: Town) -> None:
    original = town.released("one")
    town.evaluation.set_gate(original.id, GateStatus.PASSED)
    making = make(town, original, with_tests=False)
    assert (making.tests, making.no_tests) == ((), None)
    assert town.evaluation.runs == {}


# --- when it does not work ---


def nothing_changed(town: Town, original: Version) -> None:
    assert [v.id for v in town.registry.list_versions(LINE).items] == [original.id]
    assert town.serving.lines.builds(LINE) == []
    assert town.answer() == "one"
    assert len(town.servers()) == 1
    assert town.controller.endpoints(with_trials=True) == town.controller.endpoints()


def test_when_a_build_fails_the_original_stays_as_it_was(
    town: Town,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = town.released("one")
    town.live(original)
    behaviour = town.folder / "behaviour.txt"
    behaviour.write_text("made-up trouble in the converter")
    monkeypatch.setenv("NX_STAND_IN", str(behaviour))
    making = make(town, original)
    assert making.problem
    assert making.step is Step.BUILD
    nothing_changed(town, original)
    behaviour.write_text("")
    assert make(town, original).version_id  # The way is free for another try.


def test_a_build_that_calculates_with_broken_numbers_is_not_registered(
    town: Town,
) -> None:
    original = town.released("one")
    town.live(original)
    check = town.check

    def fails_for_the_build(client: Any, endpoint: Endpoint) -> None:
        if endpoint.precision == "4 bit":
            raise StartFailedError("Made up: broken numbers.")
        check(client, endpoint)

    town.check = fails_for_the_build
    making = make(town, original)
    assert making.problem
    assert making.problem.detail == "Made up: broken numbers."
    nothing_changed(town, original)


def test_a_cancelled_build_leaves_nothing_behind(town: Town) -> None:
    original = town.released("one")
    town.live(original)
    is_there, go_on = threading.Event(), threading.Event()

    def waits(client: Any, endpoint: Endpoint) -> None:
        if endpoint.precision == "4 bit":
            is_there.set()
            go_on.wait(20)

    town.check = waits
    town.builds.begin("job", original.id, FOUR, with_tests=True)
    making = town.builds.look("job")
    assert making
    assert is_there.wait(20)
    town.builds.end("job")
    go_on.set()
    eventually(lambda: making.is_over)
    assert (making.version_id, making.problem) == (None, None)
    assert town.builds.look("job") is None
    eventually(lambda: len(town.servers()) == 1)
    nothing_changed(town, original)


def test_a_restart_in_the_middle_makes_no_second_version(town: Town) -> None:
    original = town.released("one")
    build = made(town, original)
    town.builds.begin("again", original.id, FOUR, with_tests=True)
    making = town.builds.look("again")
    assert making
    eventually(lambda: making.is_over, 30)
    assert making.version_id == build.id


def test_what_cannot_be_made(town: Town) -> None:
    original = town.released("one")
    build = made(town, original)
    with pytest.raises(BuildError, match="v2 is this build already"):
        town.builds.make(original.id, FOUR, with_tests=True)
    with pytest.raises(BuildError, match="v1 has weights with 8 bits"):
        town.builds.make(original.id, EIGHT, with_tests=True)
    with pytest.raises(BuildError, match="cannot make this form"):
        town.builds.make(original.id, Form(Engine.VLLM, Precision.FULL), with_tests=True)
    with pytest.raises(BuildError):
        form_with("vllm", 4)
    with pytest.raises(ServingError):
        town.builds.make("nowhere", FOUR, with_tests=True)
    # A build of a build has the same files, so it belongs to the first version.
    town.builds.make(build.id, FULL, with_tests=True)
    assert town.asked[-1][0].id == original.id


def test_an_import_can_have_builds_and_they_never_pass_as_our_own_work(town: Town) -> None:
    version = town.adapter("one", origin=VersionOrigin.IMPORT)
    build = made(town, version)
    assert (build.origin, build.parent_version_id) == (VersionOrigin.BUILD, version.id)


def test_a_build_whose_files_were_deleted_can_be_made_again(town: Town) -> None:
    original = town.released("one")
    build = made(town, original)
    town.registry.delete_files(build.id, reason="Not needed.")
    again = made(town, original)
    assert again.id != build.id


# --- what a person can choose ---


def choices(town: Town, version: Version) -> dict[int, Choice]:
    return {it.form.bits: it for it in town.builds.choices(version.id).choices}


def test_the_choices_say_what_fits(small_town: Town) -> None:
    town = small_town
    version = town.released("one")
    town.set_memory(total=20 * GB, free=20 * GB, on_gpu=True)
    found = choices(town, version)
    assert list(found) == [16, 8, 4]
    assert [it.is_original for it in found.values()] == [True, False, False]
    assert all(it.blocked is None for it in found.values())
    assert found[16].memory_bytes > found[8].memory_bytes > found[4].memory_bytes
    precision(town, version)

    town.set_memory(total=12 * GB, free=12 * GB)
    found = choices(town, version)
    assert found[16].is_original  # Also on a computer that is too small for it.
    assert "too much" in (found[8].blocked or "")
    assert found[4].blocked is None
    with pytest.raises(BuildError, match="too much"):
        town.builds.make(version.id, EIGHT, with_tests=True)
    build = made(town, version)  # The original cannot be measured here, and that is fine.
    assert build.settings["build_bits"] == 4
    first, second = town.serving.lines.builds(LINE)
    assert first.speed is None
    assert second.speed


def test_without_the_add_on_pack_it_says_what_to_install(small_town: Town) -> None:
    version = small_town.released("one")
    small_town.set_memory(total=64 * GB, free=64 * GB)
    assert isinstance(small_town.compute, FakeCompute)
    small_town.compute.installed.clear()
    found = choices(small_town, version)
    assert "not installed" in (found[4].blocked or "")


# --- another device ---


def test_the_app_says_when_another_device_serves_than_the_one_that_tested(
    small_town: Town,
) -> None:
    town = small_town
    version = town.released("one")
    town.set_gpus(1, name="Sample GPU A", memory_total_bytes=48 * GB, memory_free_bytes=48 * GB)
    precision(town, version, TEST)
    switch = town.live(version)
    assert switch.state is SwitchState.DONE
    route = town.serving.route(LINE)
    assert route
    assert town.serving.unlike_tests(route.endpoint.id) is None
    town.serving.take_down(LINE)
    eventually(lambda: not town.servers())

    town.set_gpus(1, name="Sample GPU B", memory_total_bytes=24 * GB, memory_free_bytes=24 * GB)
    town.live(version)
    route = town.serving.route(LINE)
    assert route
    said = town.serving.unlike_tests(route.endpoint.id)
    assert said
    assert said.startswith("It was tested on Sample GPU A, 48 GB and runs on Sample GPU B, 24 GB.")
    assert town.projects.entries[-1].event.reason == said
    precision(town, version, TEST)  # New tests on this device settle it.
    assert town.serving.unlike_tests(route.endpoint.id) is None


def test_the_app_says_when_it_has_made_other_files_since_the_tests(town: Town) -> None:
    version = town.released("one")
    precision(town, version, TEST)

    def live() -> str | None:
        town.live(version)
        route = town.serving.route(LINE)
        assert route
        return town.serving.unlike_tests(route.endpoint.id)

    def make_the_files_again() -> None:
        town.serving.take_down(LINE)
        eventually(lambda: not town.controller._groups)  # Its files are locked now.
        for file in town.converter.folder.rglob("*"):
            if file.is_file():
                file.unlink()

    assert live() is None
    make_the_files_again()
    assert live() is None  # The same tool makes the same files.
    make_the_files_again()
    town.compute.commands = {
        **town.compute.commands,
        "python": [*town.compute.commands["python"], "newer"],
    }
    said = live()
    assert said
    assert said.startswith("The app has made its files again since its tests")
    precision(town, version, TEST)
    route = town.serving.route(LINE)
    assert route
    assert town.serving.unlike_tests(route.endpoint.id) is None
