"""Works out which parts of the repository a change touches."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .client import module_names
from .shell import ROOT, TaskError, run

ENGINE = "engine/nx_engine"
DEFAULT_BASE = "origin/main"

_CONTRACT = re.compile(rf"^{ENGINE}/(?:contracts|fakes)/(\w+)\.py$")
_MODULE = re.compile(rf"^{ENGINE}/modules/(\w+)/")
_FEATURE = re.compile(r"^apps/desktop/src/renderer/features/([\w-]+)/")
_PACKAGE = re.compile(r"^(gateway|workers/trainer|workers/mlx|sdk|server|tests/api)/")
_WEB = re.compile(r"^(apps/|packages/|package\.json$|pnpm-|tsconfig|biome\.json$)")
_PYTHON_ROOT = re.compile(r"^(engine/|conftest\.py$|pyproject\.toml$|uv\.lock$|\.python-version$)")


@dataclass
class Scope:
    """What to check."""

    modules: set[str] = field(default_factory=set)
    """Engine modules to check."""
    engine: bool = False
    """Check the whole engine, because something shared changed."""
    packages: set[str] = field(default_factory=set)
    """Other Python folders to check."""
    features: set[str] = field(default_factory=set)
    """Screens to test."""
    web: bool = False
    """Test all of the TypeScript code, because something shared changed."""
    packages_changed: bool = False
    """Check the licences, because a lockfile changed."""
    slow: bool = False
    """Also run the tests marked `slow`."""
    contract_users: dict[str, list[str]] = field(default_factory=dict)
    """For each changed contract: the modules that call it."""

    @property
    def python(self) -> bool:
        return bool(self.engine or self.modules or self.packages)

    @property
    def screens(self) -> bool:
        """The screens depend on the engine's API, so an engine change also needs their type check."""
        return bool(self.web or self.features or self.engine or self.modules)

    @property
    def empty(self) -> bool:
        return not (self.python or self.screens)


def everything() -> Scope:
    """Return the scope of `nx check --all`."""
    packages = ("gateway", "workers/trainer", "workers/mlx", "sdk", "tests/api", "tools")
    return Scope(
        engine=True,
        web=True,
        packages_changed=True,
        slow=True,
        packages={name for name in packages if has_python(name)},
    )


def changed_files(base: str | None) -> list[str]:
    """Return the files that differ from the base commit, including ones you have not committed yet."""
    base = base or DEFAULT_BASE
    start = run(["git", "merge-base", base, "HEAD"])
    if start.returncode != 0:
        raise TaskError(
            f"git does not know `{base}`. Run `git fetch origin main`, or use `uv run nx check --all`."
        )
    commit = start.stdout.strip()
    # -z keeps spaces and accents in file names as they are.
    listed = run(["git", "diff", "--name-only", "-z", "--no-renames", commit]).stdout
    untracked = run(["git", "ls-files", "--others", "--exclude-standard", "-z"]).stdout
    return sorted({name for name in (listed + untracked).split("\0") if name})


def scope_of(files: Iterable[str]) -> Scope:
    """Turn a list of changed files into the parts to check."""
    scope = Scope()
    known = set(module_names())
    for file in files:
        if file in ("uv.lock", "pnpm-lock.yaml"):
            scope.packages_changed = True
        if file.endswith("__init__.py") and "/modules/" not in file and file.startswith(ENGINE):
            scope.engine = True
        elif match := _CONTRACT.match(file):
            name = match.group(1)
            users = users_of(name)
            scope.modules.update({name, *users} & known)
            if "/contracts/" in file:
                scope.contract_users[name] = users
        elif (match := _MODULE.match(file)) and match.group(1) in known:
            scope.modules.add(match.group(1))
        elif match := _FEATURE.match(file):
            scope.features.add(match.group(1))
        elif match := _PACKAGE.match(file):
            if has_python(match.group(1)):
                scope.packages.add(match.group(1))
        elif file.startswith("tools/"):
            scope.packages.add("tools")
        elif _WEB.match(file):
            scope.web = True
        elif _PYTHON_ROOT.match(file):
            scope.engine = True
            if not file.startswith("engine/"):
                scope.packages.update(everything().packages)
    return scope


def users_of(contract: str) -> list[str]:
    """Return the modules, other than the owner, that import a contract."""
    pattern = re.compile(
        rf"nx_engine\.contracts\.{contract}\b|from nx_engine\.contracts import [^\n]*\b{contract}\b"
    )
    users = set()
    for file in (ROOT / ENGINE).glob("modules/*/**/*.py"):
        name = file.relative_to(ROOT / ENGINE / "modules").parts[0]
        if name != contract and pattern.search(file.read_text(encoding="utf-8")):
            users.add(name)
    return sorted(users)


def has_python(folder: str) -> bool:
    """Say whether a folder holds any Python file."""
    path: Path = ROOT / folder
    return any(path.rglob("*.py"))
