"""Find code that could open a connection by itself (#188).

Run it with `python -m nx_engine.modules.security.egress.architecture`. The tests of the
security module run it too, over the whole repository.

A library that has to open its own connection, such as one for SSH, is fine inside
`with security.egress.connection(...)`. Say so on the line of the import:

    import asyncssh  # egress: only inside egress.connection()
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

NETWORK_MODULES = frozenset(
    {
        "aiobotocore", "aiohttp", "asyncssh", "azure", "boto3", "botocore", "curl_cffi", "fabric",
        "ftplib", "google", "grpc", "httpcore", "imaplib", "minio", "nntplib", "paramiko",
        "poplib", "pycurl", "requests", "smbprotocol", "smtplib", "socks", "telnetlib", "tornado",
        "urllib3", "websocket", "websockets", "xmlrpc", "zmq",
    }
)  # fmt: skip
"""Whoever imports one of these can connect without the check."""

NETWORK_SUBMODULES = frozenset({"http.client", "urllib.request", "asyncio.streams"})

HTTPX_WAYS_OUT = frozenset(
    {
        "AsyncClient", "AsyncHTTPTransport", "Client", "HTTPTransport", "delete", "get", "head",
        "options", "patch", "post", "put", "request", "stream",
    }
)  # fmt: skip
"""`httpx` itself may be imported for its types and errors."""

ASYNCIO_WAYS_OUT = frozenset({"open_connection"})

SOCKET_WAYS_OUT = frozenset(
    {
        "connect", "connect_ex", "create_connection", "getaddrinfo", "gethostbyaddr",
        "gethostbyname", "gethostbyname_ex", "getnameinfo", "sendto",
    }
)  # fmt: skip
"""A module that only listens on 127.0.0.1 may import `socket`. In a file that does, each call
with one of these names counts."""

MODEL_HUBS = frozenset({"huggingface_hub"})

EXCEPTION_MARK = "# egress:"

KNOWN = {
    ("engine/nx_engine/modules/catalogue/check_sources.py", "“httpx.Client”"): (
        "a tool for developers. The app never runs it"
    ),
    ("engine/nx_engine/modules/compute/packs/build.py", "“urllib.request”"): (
        "a tool for developers. The app never runs it"
    ),
    ("gateway/nx_gateway/listener.py", "“probe.connect_ex”"): (
        "asks 127.0.0.1 whether another gateway already answers"
    ),
}
"""Places that somebody looked at, with the reason. A new one is better marked in its own file."""

_HERE = Path(__file__).resolve().parent


@dataclass(frozen=True, slots=True)
class Finding:
    path: Path
    line: int
    what: str

    def __str__(self) -> str:
        return (
            f"{self.path.as_posix()}:{self.line}: {self.what} can connect without the check. "
            "Use security.egress.client(...), or egress.connection(...) and say so with "
            f"“{EXCEPTION_MARK} <why>” on this line."
        )


def find(root: Path) -> Iterator[Finding]:
    # `sdk/` is not here: it runs in a script of the user, not in the app, and connects to the app.
    for folder in ("engine/nx_engine", "gateway", "workers", "server"):
        for path in _python_files(root / folder):
            if path.is_relative_to(_HERE) or path == root / "engine/nx_engine/fakes/security.py":
                continue  # the check itself, and a stand-in whose client connects to nothing
            place = path.relative_to(root)
            for finding in find_in(path.read_text(encoding="utf-8"), place):
                if (place.as_posix(), finding.what) not in KNOWN:
                    yield finding


def _python_files(folder: Path) -> Iterator[Path]:
    """Without the tests, and without walking through an environment of thousands of files."""
    for place, folders, names in folder.walk():
        folders[:] = sorted(set(folders) - {"tests", ".venv", "node_modules", "__pycache__"})
        yield from (place / name for name in sorted(names) if name.endswith(".py"))


def find_in(code: str, path: Path) -> Iterator[Finding]:
    lines = code.splitlines()
    tree = ast.parse(code)
    marked = {number for number, line in enumerate(lines, 1) if _has_reason(line)}
    # A mark on an import covers what the file does with that library.
    covered = {
        (alias.name if isinstance(node, ast.Import) else node.module or "").split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom) and node.lineno in marked
        for alias in node.names
    }
    for line, what in _ways_out(tree):
        if line not in marked and what.strip("“”").split(".")[0] not in covered:
            yield Finding(path, line, what)


def _has_reason(line: str) -> bool:
    return bool(line.partition(EXCEPTION_MARK)[2].strip())


def _ways_out(tree: ast.Module) -> Iterator[tuple[int, str]]:
    names: dict[str, str] = {}  # the name in this file, and what it stands for
    uses_socket = any(
        isinstance(node, ast.Import | ast.ImportFrom) and _names_socket(node)
        for node in ast.walk(tree)
    )
    for node in _without_types(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names[(alias.asname or alias.name).split(".")[0]] = (
                    alias.name if alias.asname else alias.name.split(".")[0]
                )
                if _is_network(alias.name):
                    yield node.lineno, f"“{alias.name}”"
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                whole = f"{node.module}.{alias.name}"
                names[alias.asname or alias.name] = whole
                if _is_network(node.module) or _is_network(whole) or _is_way_out(whole):
                    yield node.lineno, f"“{whole}”"
        elif uses_socket and isinstance(node, ast.Attribute) and node.attr in SOCKET_WAYS_OUT:
            yield node.lineno, f"“{ast.unparse(node)}”"
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            whole = f"{names.get(node.value.id, '')}.{node.attr}"
            if _is_way_out(whole) or whole in NETWORK_SUBMODULES:
                yield node.lineno, f"“{whole}”"


def _names_socket(node: ast.Import | ast.ImportFrom) -> bool:
    if isinstance(node, ast.ImportFrom):
        return node.module == "socket"
    return any(alias.name == "socket" for alias in node.names)


def _is_network(module: str) -> bool:
    first = module.split(".")[0]
    return (
        first in NETWORK_MODULES
        or first in MODEL_HUBS
        or any(module == name or module.startswith(f"{name}.") for name in NETWORK_SUBMODULES)
    )


def _is_way_out(whole: str) -> bool:
    module, _, name = whole.rpartition(".")
    return (module == "httpx" and name in HTTPX_WAYS_OUT) or (
        (module == "asyncio" and name in ASYNCIO_WAYS_OUT)
        or (module == "socket" and name in SOCKET_WAYS_OUT)
    )


def _without_types(tree: ast.Module) -> Iterator[ast.AST]:
    """In the order of the file, without what only a type checker reads."""
    waiting: list[ast.AST] = [tree]
    while waiting:
        node = waiting.pop(0)
        if isinstance(node, ast.If) and ast.unparse(node.test).endswith("TYPE_CHECKING"):
            waiting[:0] = node.orelse
            continue
        if isinstance(node, ast.TypeAlias) or (
            isinstance(node, ast.Subscript) and ast.unparse(node.value).endswith("Callable")
        ):
            continue
        yield node
        types = {getattr(node, "annotation", None), getattr(node, "returns", None)}
        waiting[:0] = [child for child in ast.iter_child_nodes(node) if child not in types]


def main() -> int:
    findings = list(find(Path(__file__).resolve().parents[5]))
    sys.stdout.writelines(f"{finding}\n" for finding in findings)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
