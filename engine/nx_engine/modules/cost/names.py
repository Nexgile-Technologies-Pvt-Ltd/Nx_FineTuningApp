"""How a project or a model line is called on the screen and in a file."""

from __future__ import annotations

from collections.abc import Callable
from functools import cache

from nx_engine.contracts.cost import BudgetScope
from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.core.types import ContractModel


class CostOwner(ContractModel):
    """A project, model line, agent or job by its ID and name."""

    id: str
    label: str


def names(projects: Projects, scope: BudgetScope | None) -> Callable[[str | None], str]:
    """How the screen names an owner. A project or line that is gone shows its ID."""

    @cache
    def name(key: str | None) -> str:
        if key is None:
            return "Not assigned"
        try:
            if scope is BudgetScope.PROJECT:
                return projects.get(key).name
            if scope is BudgetScope.LINE:
                return projects.get_line(key).name
        except ProjectsError:
            pass
        return key

    return name
