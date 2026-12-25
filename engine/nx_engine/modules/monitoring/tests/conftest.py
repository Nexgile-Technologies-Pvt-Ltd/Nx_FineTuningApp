from __future__ import annotations

from dataclasses import replace

import pytest

from nx_engine.core.settings import Settings

PLAYED = frozenset({"projects", "registry", "evaluation", "router", "cost"})
"""The tests follow the made-up data of these stand-ins, also when the real module is there."""


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return replace(settings, disable_modules=settings.disable_modules | PLAYED)
