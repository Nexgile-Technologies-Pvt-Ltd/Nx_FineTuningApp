"""Settings for every Python test, and the fixtures in `nx_engine.testing`."""

from __future__ import annotations

import zlib

import pytest

pytest_plugins = ["nx_engine.testing"]


def pytest_addoption(parser: pytest.Parser) -> None:
    """`--part 2/4` runs the second quarter of the test files, so that four computers can share them."""
    parser.addoption("--part", help="run only this share of the test files, for example 2/4")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep the tests of this part. The name of a file decides, so every process comes to the same answer."""
    if not (part := config.getoption("--part")):
        return
    number, parts = (int(it) for it in part.split("/"))
    kept: list[pytest.Item] = []
    others: list[pytest.Item] = []
    for item in items:
        name = item.path.relative_to(config.rootpath).as_posix()
        here = zlib.crc32(name.encode()) % parts == number - 1
        (kept if here else others).append(item)
    config.hook.pytest_deselected(items=others)
    items[:] = kept


def pytest_make_parametrize_id(val: object, argname: str) -> str | None:
    """Give file content a short name.

    Tests run in several processes, which must all find the same names. Content such as a zip file
    holds the current time, so its bytes differ from one process to the next.
    """
    return f"{argname}-{len(val)}-bytes" if isinstance(val, bytes) else None
