"""Hands out the module behind a contract.

    from nx_engine.contracts.hello import Hello
    from nx_engine.core import registry

    registry.get(Hello).greet("Ada")

The real module answers when it is enabled. Otherwise its stand-in answers, but only in development and
tests. In a release a missing module gives a clear "not available" error, so nobody mistakes made-up data for
their own.
"""

from __future__ import annotations

import importlib
import inspect
import threading
from collections.abc import Callable, Collection
from typing import Any, Literal, cast

from .errors import NotAvailableError
from .modules import all_modules

Source = Literal["real", "fake", "unavailable"]


class Registry:
    """The modules of one running engine."""

    def __init__(self, enabled: Collection[str], *, allow_fakes: bool) -> None:
        self._enabled = frozenset(enabled)
        self._allow_fakes = allow_fakes
        self._instances: dict[type[Any], Any] = {}
        self._replaced: dict[type[Any], Any] = {}
        self._fakes_used: set[str] = set()
        self._lock = threading.RLock()

    def source(self, module: str) -> Source:
        """Say who answers for this module."""
        if module in self._enabled:
            return "real"
        return "fake" if self._allow_fakes else "unavailable"

    @property
    def fakes_used(self) -> tuple[str, ...]:
        """The modules whose stand-in has answered since the engine started."""
        return tuple(sorted(self._fakes_used))

    def provide[C](self, contract: type[C], implementation: C) -> None:
        """Use this implementation from now on. For tests, and for proxies in job processes."""
        with self._lock:
            if contract in self._instances:
                self._replaced.setdefault(contract, self._instances[contract])
            self._instances[contract] = implementation

    def put_back(self) -> set[str]:
        """Undo every `provide` that took the place of another implementation. Returns the modules of these."""
        with self._lock:
            self._instances.update(self._replaced)
            modules = {module_of(contract) for contract in self._replaced}
            self._replaced.clear()
            return modules

    def get[C](self, contract: type[C]) -> C:
        """Return the implementation of this contract."""
        with self._lock:
            if contract not in self._instances:
                self._instances[contract] = self._make(contract)
            return cast(C, self._instances[contract])

    def _make(self, contract: type[Any]) -> Any:
        name = module_of(contract)
        source = self.source(name)
        if source == "unavailable":
            raise ModuleNotAvailableError(name)
        if source == "fake":
            place, wanted = f"nx_engine.fakes.{name}", f"Fake{contract.__name__}"
        else:
            place, wanted = f"nx_engine.modules.{name}.service", "create"
        make = _find(place, wanted)
        if make is None:
            raise NotAvailableError(
                f"The part “{name}” does not offer {contract.__name__} yet.",
                next_step=f"Its owner has to add `{wanted}` to {place}.",
                code="core.contract_not_provided",
            )
        if source == "fake":
            self._fakes_used.add(name)
        elif inspect.signature(make).parameters:  # one module with several contracts
            return make(contract)
        return make()


class ModuleNotAvailableError(NotAvailableError):
    """The module is hidden or missing in this version of the app."""

    code = "core.module_not_available"

    def __init__(self, module: str) -> None:
        title = next((info.title for info in all_modules() if info.name == module), module)
        super().__init__(
            f"The part “{title}” is not available in this version of the app.",
            next_step="Update the app, or carry on with the steps that do not need this part.",
        )


def module_of(contract: type[Any]) -> str:
    """Return the name of the module that owns a contract: the name of the file it is written in."""
    package, _, name = contract.__module__.rpartition(".")
    if package != "nx_engine.contracts":
        raise TypeError(
            f"{contract.__name__} is not a contract. Contracts are in nx_engine/contracts/"
        )
    return name


def _find(place: str, wanted: str) -> Callable[..., Any] | None:
    try:
        found = importlib.import_module(place)
    except ModuleNotFoundError as error:
        if error.name != place:
            raise
        return None
    return getattr(found, wanted, None)


_current = Registry((), allow_fakes=False)


def use(registry: Registry) -> None:
    """Make this the registry that `get()` asks. Called at start, and by tests."""
    global _current
    _current = registry


def current() -> Registry:
    """Return the registry of this engine."""
    return _current


def get[C](contract: type[C]) -> C:
    """Return the implementation of a contract. Call this when you need it, not at import time."""
    return _current.get(contract)
