"""Every contract has a stand-in that offers the same calls, and so has every module that is switched on."""

import importlib
import inspect
import re
from pathlib import Path
from typing import Any

import pytest
from nx_engine.core import registry
from nx_engine.core.db import Database
from nx_engine.core.modules import all_modules

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = sorted(
    path.stem for path in (ROOT / "engine/nx_engine/contracts").glob("*.py") if path.stem[0] != "_"
)
NO_CALLS_NAMED = {"traces", "distill", "monitoring"}
"""docs/architecture.md names no calls for these, and no module uses them yet. Their owners write them."""


NOT_BUILT = {"core.artifacts", "core.jobs", "core.events"}


def offered(name: str) -> list[type[Any]]:
    """The interfaces of a contract that have a stand-in. The others are parts of them, or work for callers."""
    contract = importlib.import_module(f"nx_engine.contracts.{name}")
    fake = importlib.import_module(f"nx_engine.fakes.{name}")
    return [
        kind
        for kind in vars(contract).values()
        if inspect.isclass(kind)
        and getattr(kind, "_is_protocol", False)
        and kind.__module__ == contract.__name__
        and hasattr(fake, f"Fake{kind.__name__}")
    ]


def calls_of(kind: type[Any]) -> dict[str, Any]:
    return {
        name: value
        for base in reversed(kind.__mro__)
        for name, value in vars(base).items()
        if not name.startswith("_") and callable(value) and base.__module__.startswith("nx_engine")
    }


def assert_satisfies(instance: object, contract: type[Any]) -> None:
    """The instance has every call of the contract, and accepts the same arguments."""
    for name, wanted in calls_of(contract).items():
        given = getattr(instance, name, None)
        assert callable(given), f"{type(instance).__name__} has no {name}()"
        wants = list(inspect.signature(wanted).parameters.values())[1:]
        has = inspect.signature(given).parameters
        takes_any = {p.kind for p in has.values()}
        for parameter in wants:
            if inspect.Parameter.VAR_KEYWORD in takes_any:
                break
            assert parameter.name in has, f"{name}() does not accept `{parameter.name}`"
        extra = [
            p.name
            for p in has.values()
            if p.default is p.empty
            and p.kind not in (p.VAR_KEYWORD, p.VAR_POSITIONAL)
            and p.name not in {w.name for w in wants}
        ]
        assert extra == [], f"{name}() needs {extra}, which the contract does not name"


def test_every_module_has_a_contract() -> None:
    names = {module.name for module in all_modules()}
    assert set(CONTRACTS) <= names
    assert names - set(CONTRACTS) <= NO_CALLS_NAMED


@pytest.mark.parametrize("name", CONTRACTS)
def test_the_stand_in_satisfies_its_contract(name: str, fakes: registry.Registry) -> None:
    kinds = offered(name)
    assert kinds, f"fakes/{name}.py needs a class `Fake<name of the contract>`"
    for kind in kinds:
        # The registry makes it without arguments, so every stand-in must work that way.
        assert_satisfies(registry.get(kind), kind)


def test_the_example_module_satisfies_its_contract(workspace: Database) -> None:
    from nx_engine.contracts.hello import Hello

    assert registry.current().source("hello") == "real"
    assert_satisfies(registry.get(Hello), Hello)


def named_calls() -> list[tuple[str, str]]:
    """The calls in the table "What each part offers" of docs/architecture.md."""
    text = (ROOT / "docs/architecture.md").read_text(encoding="utf-8")
    table = text.split("## What each part offers")[1].split("\n## ")[0]
    found = []
    for line in table.splitlines():
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) != 3 or not cells[0].startswith("`"):
            continue
        part = cells[0].strip("`")
        for code in re.findall(r"`([^`]+)`", cells[1]):
            if call := re.fullmatch(r"@?(\w+)(\(.*\))?", code):
                found.append((part, call[1]))
    return found


@pytest.mark.parametrize(("part", "call"), named_calls(), ids=lambda value: str(value))
def test_every_call_named_in_the_architecture_exists(part: str, call: str) -> None:
    owner, _, inner = part.partition(".")
    if owner == "core":
        # The core is always real, so it needs no stand-in. `Base` is made by each module itself.
        if part in NOT_BUILT or call == "Base":
            pytest.skip("not built yet, or made by each module")
        assert callable(getattr(importlib.import_module(f"nx_engine.core.{inner}"), call))
        return
    kinds = [kind for kind in offered(owner) if not inner or kind.__name__.lower() == inner]
    assert any(call in calls_of(kind) for kind in kinds), f"no contract of {owner} has {call}()"


@pytest.mark.parametrize("name", CONTRACTS)
def test_every_error_of_a_contract_can_reach_a_screen(name: str) -> None:
    """Each has a stable code that starts with the module's name. Base classes leave the code to their children."""
    contract = importlib.import_module(f"nx_engine.contracts.{name}")
    errors = [
        kind
        for kind in vars(contract).values()
        if inspect.isclass(kind)
        and issubclass(kind, Exception)
        and kind.__module__ == contract.__name__
        and not kind.__subclasses__()
    ]
    for error in errors:
        code = getattr(error, "code", None)
        if code is None or code.startswith(
            "core."
        ):  # set for each object, so look at the place that sets it
            own = [base for base in error.__mro__ if base.__module__.startswith("nx_engine")]
            source = "".join(inspect.getsource(base) for base in own)
            assert re.search(r"\bcode\b", source), f"{error.__name__} has no code"
        else:
            assert re.fullmatch(rf"{name}\.[a-z0-9_]+", code), f"{error.__name__}: {code}"
