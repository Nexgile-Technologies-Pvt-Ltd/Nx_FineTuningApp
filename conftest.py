"""Settings for every Python test, and the fixtures in `nx_engine.testing`."""

from __future__ import annotations

import http.server
import socketserver
import urllib.request
import zlib
from collections.abc import Iterator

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


@pytest.fixture(autouse=True, scope="session")
def _no_proxy() -> Iterator[None]:
    """Tests do not see the proxy of this computer, so they give the same result here and on GitHub.

    Behind a proxy the app does not ask who `models.example` is. Without one it does, and nobody knows the name.
    A test can still set a proxy of its own, and programs that a test starts still find the one of the computer.
    """
    look, ours = urllib.request.getproxies, urllib.request.getproxies()

    def of_the_test() -> dict[str, str]:
        return {kind: where for kind, where in look().items() if ours.get(kind) != where}

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(urllib.request, "getproxies", of_the_test)
        yield


@pytest.fixture(autouse=True, scope="session")
def _no_search_for_the_own_name() -> Iterator[None]:
    """A small server of a test opens at once.

    Python asks for the name of the computer each time one opens. On the Mac of GitHub this takes 35 seconds, and
    nobody reads the name. See `HTTPServer.server_bind` in https://github.com/python/cpython/blob/3.12/Lib/http/server.py
    """

    def bind(server: http.server.HTTPServer) -> None:
        socketserver.TCPServer.server_bind(server)
        server.server_name, server.server_port = "localhost", server.server_address[1]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(http.server.HTTPServer, "server_bind", bind)
        yield


def pytest_make_parametrize_id(val: object, argname: str) -> str | None:
    """Give file content a short name.

    Tests run in several processes, which must all find the same names. Content such as a zip file
    holds the current time, so its bytes differ from one process to the next.
    """
    return f"{argname}-{len(val)}-bytes" if isinstance(val, bytes) else None
