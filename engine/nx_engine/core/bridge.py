"""Lets code in a job process call functions that run in the engine.

A job runs in a process of its own and may not open the database (rule 4 in docs/architecture.md). It sends the
function, by name, and its arguments through a pipe to the engine, and gets the result back. In the engine itself
the same call is a normal one.
"""

from __future__ import annotations

import functools
import importlib
import io
import pickle
from collections.abc import Callable
from typing import Any, cast

type Call = Callable[[Callable[..., Any], tuple[Any, ...], dict[str, Any]], Any]

_call: Call | None = None


def connect(call: Call | None) -> None:
    """Send every call through `call` from now on. A job process does this when it starts."""
    global _call
    _call = call


def is_job() -> bool:
    """Say whether this process is a job."""
    return _call is not None


def run_in_engine[**Args, Result](
    function: Callable[Args, Result], *args: Args.args, **kwargs: Args.kwargs
) -> Result:
    """Run a function of a module inside the engine, and return its result.

    The function has to be written at the top level of a module. Its arguments and its result are copied, so
    keep them small: put large content in `core.artifacts` and send the digest.
    """
    if _call is None:
        return function(*args, **kwargs)
    return cast(Result, _call(function, args, kwargs))


def in_engine[**Args, Result](function: Callable[Args, Result]) -> Callable[Args, Result]:
    """Mark a function that always has to run in the engine, because it uses the database."""

    @functools.wraps(function)
    def wrapper(*args: Args.args, **kwargs: Args.kwargs) -> Result:
        return run_in_engine(wrapper, *args, **kwargs) if _call else function(*args, **kwargs)

    return wrapper


# --- What goes through the pipe ---------------------------------------------------------------------------------


def pack(value: object) -> bytes:
    """Turn a value into bytes. Raises `TypeError` with the reason when that is not possible."""
    try:
        return pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
    except Exception as error:
        raise TypeError(
            f"This cannot go from a job to the engine or back: {error}. Send plain data, and name functions that "
            "are written at the top level of a module."
        ) from error


def unpack(data: bytes) -> Any:
    """Turn bytes from the other side of the pipe into a value. Both sides are this same app."""
    return pickle.load(io.BytesIO(data))  # noqa: S301


def pack_error(error: BaseException) -> dict[str, Any]:
    """Describe an error so that the other side can raise the same kind."""
    kind = type(error)
    state = {name: value for name, value in vars(error).items() if _can_travel(value)}
    return {
        "module": kind.__module__,
        "name": kind.__qualname__,
        "args": tuple(
            arg if isinstance(arg, str | int | float) else repr(arg) for arg in error.args
        ),
        "state": state,
        "text": str(error),
    }


def _can_travel(value: object) -> bool:
    try:
        pickle.dumps(value)
    except Exception:
        return False
    return True


def unpack_error(described: dict[str, Any]) -> BaseException:
    """Make the error again. An unknown kind becomes a `RuntimeError` with the same text."""
    try:
        kind = importlib.import_module(described["module"])
        for part in described["name"].split("."):
            kind = getattr(kind, part)
        error = cast(type[BaseException], kind).__new__(cast(type[BaseException], kind))
        error.args = described["args"]
        error.__dict__.update(described["state"])
        return error
    except Exception:
        return RuntimeError(f"{described['name']}: {described['text']}")
