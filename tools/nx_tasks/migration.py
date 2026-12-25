"""`nx migration <module> "<message>"`: writes a migration from the changes in `models.py`."""

from __future__ import annotations

from .client import module_names
from .shell import TaskError, python_module, run, say


def new_migration(module: str, message: str) -> int:
    """Compare the module's models with its migrations, and write the difference as the next migration."""
    if module not in ("core", *module_names()):
        raise TaskError(f"There is no module named {module}. Known: {', '.join(module_names())}")
    result = run(python_module("nx_engine.core.new_migration", module, message))
    say(result.stdout.rstrip())
    return result.returncode
