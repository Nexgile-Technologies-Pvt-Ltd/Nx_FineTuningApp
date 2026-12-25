"""What every test of this module has."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from nx_engine.modules.evaluation.tests.helpers import on_a_server


@pytest.fixture(autouse=True)
def _close_databases() -> Iterator[None]:
    yield
    on_a_server.close()
