"""`nx check` and `nx test`."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from . import architecture, ci, licences, older_systems
from .changed import DEFAULT_BASE, ENGINE, Scope, changed_files, everything, scope_of
from .client import build_client, module_names
from .setup import ensure_installed
from .shell import ROOT, TaskError, pnpm, python_module, run, say

DESKTOP = ROOT / "apps" / "desktop"
TYPESCRIPT_PROJECTS = (
    DESKTOP / "tsconfig.node.json",
    DESKTOP / "tsconfig.web.json",
    ROOT / "packages" / "ui" / "tsconfig.json",
    ROOT / "packages" / "api-client" / "tsconfig.json",
    ROOT / "tests" / "acceptance" / "tsconfig.json",
)
RULES_FOR_EVERY_MODULE = (
    "engine/tests/test_modules.py",
    "engine/tests/test_contracts.py",
    f"{ENGINE}/modules/security/tests/test_architecture.py",  # no connection without the check
    f"{ENGINE}/modules/security/tests/test_routes.py",  # an entry in the activity log for each change
    f"{ENGINE}/modules/security/tests/test_rights.py::test_each_route_says_who_may_call_it",
    f"{ENGINE}/modules/llm/tests/test_architecture.py",  # no model is called past the `llm` module
)
SUPPLY_CHECK = python_module("nx_engine.modules.security.supply", "check")
"""Asks public databases about known holes, licences and the age of packages. Made by dev200 in #189."""
NO_TESTS = 5
"""The exit code of pytest when a folder has no tests."""
SHARED = ("--dist", "worksteal")
"""A process without work takes tests from another one, so none waits while the last one goes through a slow file."""
TESTS_END_AFTER = 30 * 60
"""Seconds. The workflows give a computer 40 minutes and more."""
UNSTABLE_AT_MOST = 20
"""When more tests fail than this, something is broken and a second run would only take time."""


@dataclass(frozen=True)
class Step:
    """One check. `run` returns an empty text when it passes, otherwise what is wrong."""

    name: str
    run: Callable[[], str]
    run_again: Callable[[], str] | None = None
    """For tests: run what failed a second time, to find tests that fail at random."""


def check(
    *,
    everything: bool,
    base: str | None,
    fix: bool,
    on_github: bool = False,
    part: str | None = None,
) -> int:
    """Run lint, types, architecture rules and tests on what changed.

    With `part`, several computers share the work: 0/4 does everything but the Python tests, and 1/4 to 4/4 share those.
    """
    scope = _scope(everything, base)
    if not scope.empty:
        ensure_installed()
    if part and not part.startswith("0/"):
        tests = _test_paths(scope)
        return _run_steps(
            [_python_tests(tests, slow=scope.slow, part=part, ends=on_github)] if tests else [],
            on_github=on_github,
        )
    if fix:
        _fix()
    steps = _python_steps(scope, with_tests=part is None) + _web_steps(scope)
    steps.append(Step("architecture rules", architecture.check))
    if scope.packages_changed:
        steps.append(Step("licences", licences.check))
        steps.append(Step("packages for older systems", older_systems.check))
        steps.append(Step("known holes", _command([*SUPPLY_CHECK, "--base", base or DEFAULT_BASE])))
    steps.append(Step("documents", architecture.check_documents))
    return _run_steps(steps, on_github=on_github)


def _scope(all_parts: bool, base: str | None) -> Scope:
    if all_parts:
        say("Checking everything.")
        return everything()
    files = changed_files(base)
    if not files:
        say(f"Nothing differs from {base or DEFAULT_BASE}, so this checks everything.")
        return everything()
    scope = scope_of(files)
    parts = ["the whole engine"] if scope.engine else sorted(scope.modules)
    parts += sorted(scope.packages)
    parts += (
        ["all screens"]
        if scope.web
        else [f"the screen of {name}" for name in sorted(scope.features)]
    )
    say(
        f"{len(files)} changed files. Checking: {', '.join(parts) or 'documents only'}. Use --all to check everything."
    )
    for contract, users in sorted(scope.contract_users.items()):
        say(f"The contract `{contract}` changed. Used by: {', '.join(users) or 'no module yet'}.")
    return scope


def _fix() -> None:
    run(python_module("ruff", "format", "."))
    run(python_module("ruff", "check", "--fix", "--quiet", "."))
    run([*pnpm(), "exec", "biome", "check", "--write", "."])


def _python_steps(scope: Scope, *, with_tests: bool = True) -> list[Step]:
    if not scope.python:
        return []
    code = _python_paths(scope)
    tests = _test_paths(scope) if with_tests else []
    steps = [
        Step("Python format", _command(python_module("ruff", "format", "--check", *code))),
        Step(
            "Python lint",
            _command(python_module("ruff", "check", "--output-format", "concise", *code)),
        ),
        *_python_types(code),
    ]
    if tests:
        steps.append(_python_tests(tests, slow=scope.slow))
    return steps


def _python_types(code: list[str]) -> list[Step]:
    """One step for the engine, and one for each worker: the tests of a worker are the package `tests` too."""
    workers = [path for path in code if path.startswith("workers/")]
    steps = []
    if others := [path for path in code if path not in workers]:
        steps.append(Step("Python types", _command(python_module("mypy", *others))))
    for path in workers:
        name = path.replace("/", "-")
        mypy = python_module("mypy", "--cache-dir", f".nx/mypy-{name}", path)
        steps.append(Step(f"Python types of {path}", _command(mypy)))
    return steps


def _python_paths(scope: Scope) -> list[str]:
    if scope.engine:
        return ["engine", "conftest.py", *sorted(scope.packages)]
    paths = []
    for name in sorted(scope.modules):
        paths += [
            f"{ENGINE}/modules/{name}",
            f"{ENGINE}/contracts/{name}.py",
            f"{ENGINE}/fakes/{name}.py",
        ]
    return [path for path in [*paths, *sorted(scope.packages)] if (ROOT / path).exists()]


def _test_paths(scope: Scope) -> list[str]:
    # The order of `testpaths`: `workers/trainer/tests` is a package with the name `tests`, and
    # is found only when nothing from the folder `tests` was loaded before it.
    packages = sorted(scope.packages, key=lambda name: (name.startswith("tests/"), name))
    if scope.engine:
        return ["engine", *packages]
    paths = [f"{ENGINE}/modules/{name}/tests" for name in sorted(scope.modules)]
    if scope.modules or "gateway" in scope.packages:
        # Small tests that look at every module, such as "each stand-in fits its contract".
        paths += RULES_FOR_EVERY_MODULE
    paths = [path for path in [*paths, *packages] if (ROOT / path.partition("::")[0]).exists()]
    return list(dict.fromkeys(paths))


def _python_tests(
    paths: Sequence[str], *, slow: bool = True, part: str | None = None, ends: bool = False
) -> Step:
    """With `ends` the tests stop in time to say what failed, before GitHub stops the whole computer."""
    workers = str(min(8, os.cpu_count() or 1))
    limit = ["--session-timeout", str(TESTS_END_AFTER)] if ends else []
    paths = [
        *([] if slow else ["-m", "not slow"]),
        *(["--part", part] if part else []),
        *paths,
    ]
    return Step(
        "Python tests",
        _command(
            python_module("pytest", "-q", "-n", workers, *SHARED, *limit, *paths),
            passing=(0, NO_TESTS),
        ),
        _command(python_module("pytest", "-q", "--last-failed", *paths)),
    )


def _web_steps(scope: Scope) -> list[Step]:
    if not scope.screens:
        return []

    def types() -> str:
        try:
            build_client()
        except TaskError as error:
            return str(error)
        commands = [
            _command([*pnpm(), "exec", "tsc", "-p", str(project)])
            for project in TYPESCRIPT_PROJECTS
        ]
        with ThreadPoolExecutor(len(commands)) as pool:
            problems = list(pool.map(lambda command: command(), commands))
        return "\n".join(problem for problem in problems if problem)

    steps = [
        Step("TypeScript types", types),
        Step(
            "TypeScript format and lint",
            _command([*pnpm(), "exec", "biome", "check", "--diagnostic-level=error", "."]),
        ),
    ]
    if scope.web or scope.features:
        command = [*pnpm(), "-r", "--if-present", "run", "test"]
        if not scope.web:
            folders = [f"src/renderer/features/{name}/" for name in sorted(scope.features)]
            command = [*pnpm(), "--dir", str(DESKTOP), "run", "test", *folders]
        steps.append(Step("TypeScript tests", _command(command), _command(command)))
    return steps


def _command(command: Sequence[str], *, passing: tuple[int, ...] = (0,)) -> Callable[[], str]:
    def call() -> str:
        result = run(command)
        if result.returncode in passing:
            return ""
        return result.stdout.strip() or f"`{' '.join(command)}` ended with code {result.returncode}"

    return call


def _run_steps(steps: Sequence[Step], *, on_github: bool = False) -> int:
    started = time.monotonic()
    failed: list[tuple[str, str]] = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        waiting = {pool.submit(_timed, step): step for step in steps}
        for done in as_completed(waiting):
            problem, seconds = done.result()
            step = waiting[done]
            say(f"  {'FAILED' if problem else 'ok    '}  {step.name} ({seconds:.1f} s)")
            names = ci.failed_tests(problem) if on_github and step.run_again else []
            if names:
                say("\n".join(f"          {name}" for name in names))
            if step.run_again and 0 < len(names) <= UNSTABLE_AT_MOST:
                say(f"          {step.name}: running what failed once more")
                if not step.run_again():
                    say(f"          {step.name}: passed the second time, so a test is unstable")
                    ci.annotate(f"Unstable: {step.name}", problem, kind="warning")
                    ci.remember_unstable(problem)
                    continue
            if problem:
                failed.append((step.name, problem))
                if on_github:
                    ci.annotate(step.name, problem)
    for name, problem in failed:
        say(f"\n--- {name} ---\n{problem}")
    total = time.monotonic() - started
    if failed:
        say(
            f"\n{len(failed)} of {len(steps)} checks failed: {', '.join(name for name, _ in failed)} ({total:.0f} s)"
        )
        return 1
    say(f"All {len(steps)} checks passed ({total:.0f} s).")
    return 0


def _timed(step: Step) -> tuple[str, float]:
    started = time.monotonic()
    return step.run(), time.monotonic() - started


def test(modules: Sequence[str]) -> int:
    """Run the Python and TypeScript tests of the named modules, or of everything."""
    if unknown := sorted(set(modules) - set(module_names())):
        raise TaskError(
            f"There is no module named {', '.join(unknown)}. Known: {', '.join(module_names())}"
        )
    scope = Scope(modules=set(modules), features=set(modules)) if modules else everything()
    steps = [_python_tests(_test_paths(scope))]
    steps += [step for step in _web_steps(scope) if step.name == "TypeScript tests"]
    return _run_steps(steps)
