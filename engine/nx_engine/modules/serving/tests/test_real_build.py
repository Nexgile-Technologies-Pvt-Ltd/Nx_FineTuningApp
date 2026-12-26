"""Smaller builds with the real llama.cpp and random mini models: converted, loaded, asked and
measured. See `real_pack.py` for how to run it. It says nothing about the quality or the speed
of any real model."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from nx_engine.contracts.serving import Engine, ModelRef, Purpose
from nx_engine.core.db import Database
from nx_engine.fakes.catalogue import make_model
from nx_engine.fakes.compute import workstation
from nx_engine.fakes.registry import SAMPLE_LINE_ID as LINE
from nx_engine.modules.serving.conversion import Precision
from nx_engine.modules.serving.forms import Form

from .real_pack import NEEDS_PACK, PATIENCE, RealPack, make_models
from .support import BASE, eventually
from .test_lines import Town
from .test_real_server import merged, tuned

pytestmark = NEEDS_PACK


@pytest.fixture(scope="module")
def models(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_models(RealPack(), tmp_path_factory.mktemp("Modelle ä"))


@pytest.fixture
def town(workspace: Database, tmp_path: Path, models: Path) -> Iterator[Town]:
    pack = RealPack()
    pack.machine = replace(workstation(), gpus=())
    made = Town(workspace, tmp_path, pack)
    made.patience = PATIENCE
    made.catalogue.put_local_files(BASE, models / "base")
    yield made
    made.serving.lines.close()
    made.close()


def test_every_form_loads_answers_and_is_measured(town: Town, models: Path) -> None:
    original = tuned(town, models)
    ends = {}
    for precision in (Precision.FULL, Precision.Q4):
        town.builds.make(original.id, Form(Engine.LLAMA_CPP, precision), with_tests=False)
        town.builds.begin(precision, original.id, town.asked[-1][1], with_tests=False)
        making = town.builds.look(precision)
        assert making
        eventually(lambda making=making: making.is_over, 120)  # type: ignore[misc]
        assert making.version_id, making.problem
        ends[precision] = town.registry.get(making.version_id)

    found = {one.version_id: one for one in town.serving.lines.builds(LINE)}
    assert [one.bits for one in found.values()] == [8, 16, 4]
    for one in found.values():
        assert one.speed
        print(f"{one.bits} bits, {one.method}: {one.speed.tokens_per_second} tokens per second")
    for version in ends.values():
        town.catalogue.models[version.id] = make_model(version.id, base_model_id=BASE)
        endpoint = town.ready(town.serving.start(ModelRef.version(version.id), Purpose.EVALUATION))
        assert town.ask(endpoint).status_code == 200
        placed = town.controller.placed(endpoint.id)
        assert placed
        # What runs is what the version says about itself.
        files = {hashlib.sha256(p.read_bytes()).hexdigest() for p in town.trained()}
        files |= {
            hashlib.sha256(p.read_bytes()).hexdigest() for p in town.converter.folder.glob("*.gguf")
        }
        assert version.settings["build_model_sha256"] == placed.made["model_sha256"]
        assert version.settings["build_adapter_sha256"] == placed.made["adapter_sha256"]
        assert set(placed.made.values()) - {placed.made["tool"]} <= files
    assert len({v.settings["build_model_sha256"] for v in ends.values()}) == 2


def test_the_same_pack_makes_the_same_files_again(town: Town, models: Path) -> None:
    for version in (tuned(town, models), merged(town, models)):
        found = []
        for _ in range(2):
            endpoint = town.controller.try_out(
                ModelRef.version(version.id), Form(Engine.LLAMA_CPP, Precision.Q4)
            )
            town.ready(endpoint)
            placed = town.controller.placed(endpoint.id)
            assert placed
            found.append(placed.files)
            town.controller.stop(endpoint.id)
            eventually(lambda: not town.controller._groups)  # Its files are locked now.
            for file in town.converter.folder.rglob("*"):
                if file.is_file():
                    file.unlink()
        assert found[0] and found[0] == found[1]
