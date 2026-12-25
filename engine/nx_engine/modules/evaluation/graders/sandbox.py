"""Runs code that a customer or a model wrote, closed off from this computer.

The code runs in Monty, a Python interpreter for untrusted code
(https://github.com/pydantic/monty, MIT licence). It runs in its own process and
has no way to reach files, the network, the environment or other programs,
because the interpreter does not have such functions. Time and memory are limited
as well. docs/decisions/E16.2.md names the version and what was checked.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass
from types import TracebackType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pydantic_monty import Monty, MontyError, ResourceLimits  # type: ignore[import-not-found]

SECONDS = 5.0
MEMORY = 128 * 1024 * 1024
MAX_OUTPUT = 2_000


class SandboxError(Exception):
    """`reason` is a plain sentence. `out_of_limits` is set for time and memory."""

    def __init__(self, reason: str, *, out_of_limits: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.out_of_limits = out_of_limits


@dataclass(frozen=True, slots=True)
class SandboxResult:
    value: object
    output: str
    """What the code printed, cut to a sensible length."""


class Sandbox:
    """A small pool of closed processes. Make one for the engine, and close it at the end."""

    def __init__(self, *, seconds: float = SECONDS, memory_bytes: int = MEMORY) -> None:
        self._seconds = seconds
        self._limits: ResourceLimits = {
            "max_feed_duration_secs": seconds,
            "max_memory": memory_bytes,
            "max_recursion_depth": 200,
        }
        self._pool: Monty | None = None
        self._lock = threading.Lock()

    def run(self, code: str, inputs: Mapping[str, object]) -> SandboxResult:
        """The value of the last expression. Each run starts with an empty memory."""
        try:
            from pydantic_monty import CollectString, MontyError
        except ImportError:
            raise SandboxError(
                "This version of the app has no closed-off place to run code."
            ) from None
        printed = CollectString()
        try:
            with self._workers().checkout(limits=self._limits) as session:
                value = session.feed_run(code, inputs=dict(inputs), print_callback=printed)
        except MontyError as problem:
            raise self._explain(problem) from None
        return SandboxResult(value=value, output=printed.output[:MAX_OUTPUT])

    def search(self, pattern: str, text: str, *, ignore_case: bool, whole: bool) -> str | None:
        """Look for a pattern. In here, a pattern that takes forever cannot stop the app."""
        code = (
            "import re\n"
            "found = (re.fullmatch if whole else re.search)"
            "(pattern, text, re.IGNORECASE if ignore_case else 0)\n"
            "None if found is None else found.group(0)"
        )
        result = self.run(
            code, {"pattern": pattern, "text": text, "ignore_case": ignore_case, "whole": whole}
        )
        return None if result.value is None else str(result.value)

    def close(self) -> None:
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.__exit__(None, None, None)

    def __enter__(self) -> Sandbox:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        problem: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()

    def _workers(self) -> Monty:
        from pydantic_monty import Monty

        with self._lock:
            if self._pool is None:
                # The second limit is for a process that does not answer at all.
                self._pool = Monty(request_timeout=self._seconds * 2 + 5).__enter__()
            return self._pool

    def _explain(self, problem: MontyError) -> SandboxError:
        text = " ".join(str(problem).split())[:300]
        if "TimeoutError" in text and "time limit" in text:
            return SandboxError(
                f"The code ran longer than {self._seconds:g} seconds, so it was stopped.",
                out_of_limits=True,
            )
        if "MemoryError" in text:
            megabytes = int(self._limits["max_memory"] or 0) // (1024 * 1024)
            return SandboxError(
                f"The code needed more than {megabytes} MB of memory, so it was stopped.",
                out_of_limits=True,
            )
        if "PermissionError" in text or "not supported in this environment" in text:
            return SandboxError(
                "The code tried to reach a file or the system. Graders run without both."
            )
        return SandboxError(f"The code stopped with this error: “{text}”.")
