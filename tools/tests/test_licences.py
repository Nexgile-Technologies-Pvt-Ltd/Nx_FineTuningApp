"""Which licences are allowed."""

from typing import Any

import pytest
from nx_tasks import licences
from nx_tasks.licences import allowed


@pytest.mark.parametrize(
    "expression",
    [
        "MIT",
        "(MIT OR GPL-3.0-or-later)",
        "MIT AND (Apache-2.0 OR BSD-2-Clause)",
        "(MIT AND Zlib) OR AGPL-3.0-only",
        "Apache Software License",
    ],
)
def test_allowed(expression: str) -> None:
    assert allowed(expression)


@pytest.mark.parametrize(
    "expression", ["AGPL-3.0-only", "LGPL-3.0", "MIT AND GPL-3.0-only", "", "Proprietary"]
)
def test_refused(expression: str) -> None:
    assert not allowed(expression)


def test_a_licence_that_waits_is_refused_in_what_ships(monkeypatch: pytest.MonkeyPatch) -> None:
    waits = {"BlueOak-1.0.0": [{"name": "sax", "versions": ["1.8.1"]}]}
    shipped: dict[str, list[dict[str, Any]]] = {}
    monkeypatch.setattr(licences, "_packages", lambda *more: shipped if more else waits)
    assert list(licences._typescript()) == []
    shipped.update(waits)
    [problem] = licences._typescript()
    assert "sax 1.8.1 is under “BlueOak-1.0.0”" in problem
