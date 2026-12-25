"""Settings for every Python test, and the fixtures in `nx_engine.testing`."""

from __future__ import annotations

pytest_plugins = ["nx_engine.testing"]


def pytest_make_parametrize_id(val: object, argname: str) -> str | None:
    """Give file content a short name.

    Tests run in several processes, which must all find the same names. Content such as a zip file
    holds the current time, so its bytes differ from one process to the next.
    """
    return f"{argname}-{len(val)}-bytes" if isinstance(val, bytes) else None
