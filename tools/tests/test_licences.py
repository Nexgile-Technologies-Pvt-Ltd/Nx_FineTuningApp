"""Which licences are allowed."""

import pytest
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
