"""Checks the rules in docs/architecture.md that keep the parts of the app separate."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

from .shell import ROOT

ENGINE = ROOT / "engine" / "nx_engine"
FEATURES = ROOT / "apps" / "desktop" / "src" / "renderer" / "features"
RULES = "docs/architecture.md, “Rules that keep the parts separate”"


def check() -> str:
    """Return every broken rule, one for each line, or an empty text."""
    problems = [*_python_problems(), *_feature_problems()]
    return "\n".join(problems)


def _python_problems() -> Iterator[str]:
    for kind in ("modules", "contracts", "fakes", "core"):
        for file in sorted((ENGINE / kind).rglob("*.py")):
            place = file.relative_to(ENGINE)
            owner = place.parts[1].removesuffix(".py") if kind != "core" else "core"
            yield from _check_file(file, kind, owner)
    for folder in ("gateway", "workers"):
        for file in sorted((ROOT / folder).rglob("*.py")):
            yield from _check_outside(file)


def _check_file(file: Path, kind: str, owner: str) -> Iterator[str]:
    where = file.relative_to(ROOT).as_posix()
    tree = ast.parse(file.read_text(encoding="utf-8"), filename=str(file))
    for line, name in _imports(tree, file):
        parts = name.split(".")
        if (
            parts[:2] == ["nx_engine", "modules"]
            and len(parts) > 2
            and (kind in ("contracts", "core") or parts[2] != owner)
        ):
            yield (
                f"{where}:{line}: imports `{name}`. Rule 1: import another module only from "
                f"`nx_engine.contracts.{parts[2]}`. See {RULES}."
            )
        if kind == "core" and parts[:2] in (["nx_engine", "contracts"], ["nx_engine", "fakes"]):
            yield f"{where}:{line}: imports `{name}`. The core may not depend on a module. See {RULES}."
        if kind == "modules" and parts[1:2] == ["fakes"] and "tests" not in file.parts:
            yield (
                f"{where}:{line}: imports `{name}`. Ask `registry.get()` for the contract instead, so that the "
                f"app can say when data is made up. See {RULES}."
            )
    if kind == "modules":
        for line, table in _foreign_keys(tree):
            if not table.startswith(f"{owner}_"):
                yield (
                    f"{where}:{line}: a foreign key to `{table}`, which is not a table of `{owner}`. "
                    f"Rule 3: no foreign keys between modules, store the other object's ID. See {RULES}."
                )


def _check_outside(file: Path) -> Iterator[str]:
    where = file.relative_to(ROOT).as_posix()
    for line, name in _imports(ast.parse(file.read_text(encoding="utf-8")), None):
        if name.startswith(("nx_engine.core.db", "nx_engine.modules")):
            yield (
                f"{where}:{line}: imports `{name}`. Rule 4: workers and the gateway never touch the database, "
                f"they send events to the engine. See {RULES}."
            )


def _imports(tree: ast.Module, file: Path | None) -> Iterator[tuple[int, str]]:
    """Yield each imported name in full, also for relative imports."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level and file:
                package = file.relative_to(ENGINE.parent).with_suffix("").parts[: -node.level]
                base = ".".join([*package, *([base] if base else [])])
            for alias in node.names:
                yield node.lineno, f"{base}.{alias.name}"


def _foreign_keys(tree: ast.Module) -> Iterator[tuple[int, str]]:
    """Yield the table that each `ForeignKey("table.column")` points to, also inside migrations."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = (
            node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        )
        if name == "ForeignKey":
            targets = [node.args[0]] if node.args else []
        elif name == "ForeignKeyConstraint" and len(node.args) > 1:
            targets = list(getattr(node.args[1], "elts", []))
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Constant) and isinstance(target.value, str):
                yield node.lineno, target.value.split(".")[0]


def _feature_problems() -> Iterator[str]:
    """A screen may not import from the folder of another screen."""
    pattern = re.compile(r"""(?:from|import)\s*\(?\s*["']([^"']+)["']""")
    for file in sorted([*FEATURES.rglob("*.ts"), *FEATURES.rglob("*.tsx")]):
        own = file.relative_to(FEATURES).parts[0]
        for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
            for target in pattern.findall(line):
                if not target.startswith("."):
                    continue
                resolved = (file.parent / target).resolve()
                if resolved.is_relative_to(FEATURES) and resolved.relative_to(FEATURES).parts[
                    :1
                ] != (own,):
                    yield (
                        f"{file.relative_to(ROOT).as_posix()}:{number}: imports `{target}` from another module's "
                        f"screen. Move shared parts to `packages/ui`. See {RULES}."
                    )


def check_documents() -> str:
    """Return every link in the documents that points to a file that does not exist."""
    problems = []
    for file in [*ROOT.glob("*.md"), *(ROOT / "docs").rglob("*.md")]:
        text = re.sub(r"```.*?```", "", file.read_text(encoding="utf-8"), flags=re.DOTALL)
        for target in re.findall(r"\]\(([^)\s]+)\)", text):
            path = target.split("#")[0]
            if path and not re.match(r"[a-z]+:", path) and not (file.parent / path).exists():
                problems.append(
                    f"{file.relative_to(ROOT).as_posix()}: the link to `{target}` leads nowhere."
                )
    return "\n".join(problems)
