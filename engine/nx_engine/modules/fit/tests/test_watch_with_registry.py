"""What the fit check says about a live version of the real model registry (#66). Everything is made up."""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO
from typing import Any

import pytest

from nx_engine.contracts.evaluation import Evaluation, GateStatus
from nx_engine.contracts.registry import NewVersion, Registry, VersionStatus
from nx_engine.core import artifacts, registry
from nx_engine.core.settings import Settings
from nx_engine.fakes.evaluation import FakeEvaluation
from nx_engine.fakes.projects import CLAIMS_LINE_ID
from nx_engine.fakes.registry import sample_new_version
from nx_engine.modules.fit.tests.test_watch import Watched, worth_tuning
from nx_engine.modules.fit.tests.world import Options


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """The same, with the real registry in place of its stand-in."""
    return replace(
        settings,
        enable_modules=settings.enable_modules | {"registry"},
        disable_modules=settings.disable_modules - {"registry"},
    )


def with_files(new: NewVersion) -> NewVersion:
    """Its files are in the store of the app, because a version without files cannot go live."""
    files = []
    for file in new.files:
        content = f"Made up: {file.name}".encode()
        digest = artifacts.put(BytesIO(content), "sample")
        files.append(replace(file, digest=digest, size_bytes=len(content)))
    return replace(new, files=tuple(files))


def test_the_real_registry_says_which_version_is_live(options: Options) -> None:
    line = worth_tuning(Watched(options))
    active = registry.current()
    assert active.source("registry") == "real"
    evaluation = FakeEvaluation()
    active.provide(Evaluation, evaluation)
    versions: Any = active.get(Registry)
    version = versions.register(with_files(sample_new_version("sample-run", CLAIMS_LINE_ID)))
    line.service.watch._versions = lambda: versions
    line.price("1.00")
    assert line.look()[0]["advice"] is None  # a version without traffic costs nothing yet

    evaluation.set_gate(version.id, GateStatus.PASSED)
    gate = versions.ask_release(version.id)
    versions.gates.decide(gate.id, seen=gate.request.digest, approve=True, reason="Made up.")
    versions.set_status(version.id, VersionStatus.LIVE, reason="Made up.")
    line.price("0.50")
    advice = line.look()[0]["advice"]
    assert (advice["outcome"], advice["version_id"]) == ("retire", version.id)
    assert versions.live(CLAIMS_LINE_ID).id == version.id
