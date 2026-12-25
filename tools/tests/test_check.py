"""How `nx check` splits its work."""

from __future__ import annotations

from nx_tasks.check import _python_types


def test_the_types_of_each_worker_are_checked_by_themselves() -> None:
    # `engine/tests` and `workers/trainer/tests` are both the package `tests`, which mypy refuses in one run.
    steps = _python_types(["engine", "conftest.py", "tools", "workers/mlx", "workers/trainer"])
    assert [step.name for step in steps] == [
        "Python types",
        "Python types of workers/mlx",
        "Python types of workers/trainer",
    ]
    assert [step.name for step in _python_types(["workers/mlx"])] == ["Python types of workers/mlx"]
