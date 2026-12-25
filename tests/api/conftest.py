"""What the tests of the API share: the description of every route, also of the parts that are still hidden."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from nx_engine.core.api import create_app
from nx_engine.core.modules import all_modules
from nx_engine.core.settings import Settings

ROOT = Path(__file__).parents[2]
METHODS = ("get", "post", "put", "patch", "delete")


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    about: dict[str, Any]

    @property
    def internal(self) -> str | None:
        """Why only the app itself may call it. Nothing for a normal route."""
        return self.about.get("x-internal")

    def __str__(self) -> str:
        return f"{self.method.upper()} {self.path}"


def routes_of(spec: dict[str, Any]) -> Iterator[Route]:
    for path, methods in spec["paths"].items():
        for method in METHODS:
            if method in methods:
                yield Route(method, path, methods[method])


@pytest.fixture(scope="session")
def whole_app(tmp_path_factory: pytest.TempPathFactory) -> FastAPI:
    """With every module, also those that are not switched on yet."""
    names = frozenset(module.name for module in all_modules())
    folder = tmp_path_factory.mktemp("spec")
    settings = Settings(data_dir=folder, token="test", allow_fakes=True, enable_modules=names)
    return create_app(settings)


@pytest.fixture(scope="session")
def spec(whole_app: FastAPI) -> dict[str, Any]:
    return whole_app.openapi()


@pytest.fixture(scope="session")
def routes(spec: dict[str, Any]) -> list[Route]:
    return list(routes_of(spec))
