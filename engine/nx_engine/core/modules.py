"""Finds the modules and reads each one's `module.toml`."""

from __future__ import annotations

import tomllib
from collections.abc import Collection
from dataclasses import dataclass
from functools import cache
from pathlib import Path

MODULES_DIR = Path(__file__).resolve().parent.parent / "modules"


@dataclass(frozen=True)
class ModuleInfo:
    """What `module.toml` says about a module."""

    name: str
    title: str
    owner: str
    enabled: bool
    depends_on: tuple[str, ...]
    path: Path

    @property
    def package(self) -> str:
        return "nx_engine.core" if self.name == "core" else f"nx_engine.modules.{self.name}"

    @property
    def migrations(self) -> Path:
        return self.path / "migrations"


CORE = ModuleInfo("core", "Core", "dev209", True, (), Path(__file__).resolve().parent)
"""The core itself. It has tables and migrations like a module, but no `module.toml`."""


class ModuleFileError(Exception):
    """A `module.toml` is missing something or has a wrong value."""


def read_module(folder: Path) -> ModuleInfo:
    """Read one `module.toml`."""
    file = folder / "module.toml"
    data = tomllib.loads(file.read_text(encoding="utf-8"))
    known = {"title", "owner", "enabled", "depends_on"}
    if unknown := sorted(set(data) - known):
        raise ModuleFileError(
            f"{file}: unknown setting {', '.join(unknown)}. Known: {', '.join(sorted(known))}"
        )
    for key, kind in (("title", str), ("owner", str), ("enabled", bool)):
        if not isinstance(data.get(key), kind):
            raise ModuleFileError(f"{file}: `{key}` is missing or is not a {kind.__name__}")
    return ModuleInfo(
        name=folder.name,
        title=data["title"],
        owner=data["owner"],
        enabled=data["enabled"],
        depends_on=tuple(data.get("depends_on", ())),
        path=folder,
    )


@cache
def all_modules() -> tuple[ModuleInfo, ...]:
    """Return every module, enabled or not, sorted by name."""
    return tuple(read_module(file.parent) for file in sorted(MODULES_DIR.glob("*/module.toml")))


def in_start_order(modules: Collection[ModuleInfo]) -> tuple[ModuleInfo, ...]:
    """Put each module after the modules it depends on. Modules that depend on each other stay by name."""
    by_name = {module.name: module for module in modules}
    ordered: dict[str, ModuleInfo] = {}

    def add(module: ModuleInfo, waiting: tuple[str, ...]) -> None:
        for need in module.depends_on:
            if need in by_name and need not in ordered and need not in waiting:
                add(by_name[need], (*waiting, need))
        ordered.setdefault(module.name, module)

    for module in sorted(modules, key=lambda module: module.name):
        add(module, (module.name,))
    return tuple(ordered.values())


def enabled_modules(
    enable: Collection[str] = frozenset(), disable: Collection[str] = frozenset()
) -> tuple[ModuleInfo, ...]:
    """Return the modules to start. `enable` and `disable` win over `module.toml`."""
    names = {module.name for module in all_modules()}
    if unknown := sorted((set(enable) | set(disable)) - names):
        raise ModuleFileError(
            f"There is no module named {', '.join(unknown)}. Known: {', '.join(sorted(names))}"
        )
    return tuple(
        module
        for module in all_modules()
        if module.name not in disable and (module.enabled or module.name in enable)
    )
