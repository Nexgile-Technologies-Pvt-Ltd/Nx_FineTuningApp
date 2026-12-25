"""A steady stream of requests while a line switches and goes back, with the real llama.cpp
and random mini models. See `real_pack.py` for how to run it."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from nx_engine.contracts.registry import FileRole, Version
from nx_engine.core.db import Database
from nx_engine.fakes.compute import workstation
from nx_engine.fakes.registry import SAMPLE_LINE_ID as LINE
from nx_engine.fakes.registry import sample_new_version

from .real_pack import NEEDS_PACK, RealPack, make_models
from .support import BASE, eventually
from .test_lines import Town, users

pytestmark = NEEDS_PACK


@pytest.fixture(scope="module")
def models(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_models(RealPack(), tmp_path_factory.mktemp("Modelle ä"))


@pytest.fixture
def town(workspace: Database, tmp_path: Path, models: Path) -> Iterator[Town]:
    pack = RealPack()
    pack.machine = replace(workstation(), gpus=())
    made = Town(workspace, tmp_path, pack)
    made.catalogue.put_local_files(BASE, models / "base")
    yield made
    made.serving.lines.close()
    made.close()


def released(town: Town, name: str, files: dict[Path, FileRole]) -> Version:
    made = tuple(town.file(p.name, p.read_bytes(), role) for p, role in files.items())
    version = town.add(name, replace(sample_new_version(name), files=made))
    town.registry.allow(version.id)
    return version


def test_no_request_fails_during_a_switch_and_a_rollback(town: Town, models: Path) -> None:
    folder = models / "adapter"
    adapter = {
        folder / "adapter_model.safetensors": FileRole.ADAPTER,
        folder / "adapter_config.json": FileRole.ADAPTER_CONFIG,
    }
    merged = {
        p: FileRole.WEIGHTS
        if p.suffix == ".safetensors"
        else FileRole.TOKENIZER
        if "token" in p.name
        else FileRole.CONFIG
        for p in sorted((models / "merged").iterdir())
    }
    first, second = released(town, "adapter", adapter), released(town, "merged", merged)
    town.live(first)
    with users(town, count=4, max_tokens=8, temperature=0) as seen:
        eventually(lambda: len(seen) > 100, 60)
        started = time.monotonic()
        town.live(second)
        switched = time.monotonic() - started
        count = len(seen)
        eventually(lambda: len(seen) > count + 200, 60)
        started = time.monotonic()
        town.done(town.serving.rollback(LINE))
        back = time.monotonic() - started
        count = len(seen)
        eventually(lambda: len(seen) > count + 200, 60)
    errors = Counter(one for one in seen if one.startswith("error"))
    print(f"{len(seen)} requests, errors: {dict(errors)}")
    print(f"The switch took {switched:.1f} s, the rollback {back:.2f} s")
    assert not errors
    assert back < 10
