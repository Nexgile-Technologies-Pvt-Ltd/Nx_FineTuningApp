"""The result of scenario 12 says what went wrong."""

import pytest

from tests.acceptance.scenario_12.on_this_computer import last_line


@pytest.mark.parametrize(
    ("output", "line"),
    [
        ("Traceback\nValueError: no such file: a\n", "ValueError: no such file: a"),
        (
            "AssertionError [ERR_ASSERTION]: the engine stopped\n{\n  code: 'x'\n}\n\nNode.js v22.24.0\n",
            "AssertionError [ERR_ASSERTION]: the engine stopped",
        ),
        (
            "Error: the project is not there\nError Context: a/b.md\n",
            "Error: the project is not there",
        ),
        ("one\ntwo\n\n", "two"),
        ("", "it ended without a message"),
    ],
)
def test_the_reason_is_the_line_that_names_the_error(output: str, line: str) -> None:
    assert last_line(output) == line
