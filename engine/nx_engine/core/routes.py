"""Routes about the engine itself: is it alive, which modules run, and is any data made up."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Request

from .. import __version__
from . import registry
from .modules import ModuleInfo, all_modules
from .types import ContractModel

router = APIRouter()


class Health(ContractModel):
    """The engine is running."""

    status: Literal["ok"]
    version: str


class MenuEntry(ContractModel):
    """A module's entry in the app's menu."""

    label: str
    order: int


class ModuleStatus(ContractModel):
    """One module, and who answers for it."""

    name: str
    title: str
    source: Literal["real", "fake", "unavailable"]
    menu: MenuEntry | None


class CoreStatus(ContractModel):
    """What the app frame needs to draw itself."""

    version: str
    modules: list[ModuleStatus]
    sample_data_from: list[str]
    """Modules whose stand-in gives made-up data. The app shows a banner when this is not empty."""


@router.get("/health")
def health() -> Health:
    """Say that the engine is running."""
    return Health(status="ok", version=__version__)


@router.get("/status")
def status(request: Request) -> CoreStatus:
    """List the modules, their menu entries, and which ones answer with made-up data."""
    active = registry.current()
    enabled: tuple[ModuleInfo, ...] = request.app.state.modules
    names = {module.name for module in enabled}
    fakes = set(active.fakes_used)
    fakes.update(need for m in enabled for need in m.depends_on if active.source(need) == "fake")
    return CoreStatus(
        version=__version__,
        modules=[
            ModuleStatus(
                name=module.name,
                title=module.title,
                source=active.source(module.name),
                menu=MenuEntry(label=module.menu.label, order=module.menu.order)
                if module.menu and module.name in names
                else None,
            )
            for module in all_modules()
        ],
        sample_data_from=sorted(fakes),
    )
