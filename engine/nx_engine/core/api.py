"""Builds the HTTP API from the enabled modules."""

from __future__ import annotations

import importlib
import logging
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable, Collection
from contextlib import asynccontextmanager
from types import ModuleType
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException

from .. import __version__
from . import db, registry, routes
from .modules import ModuleInfo, enabled_modules, in_start_order
from .settings import Settings
from .web import PROBLEM_JSON, Problem, problem, problem_from

Next = Callable[[Request], Awaitable[Response]]

log = logging.getLogger(__name__)

API_PREFIX = "/api/v1"
LOCALHOST = "127.0.0.1"


def create_app(settings: Settings) -> FastAPI:
    """Build the API. The workspace opens when the app starts, not here."""
    modules = enabled_modules(settings.enable_modules, settings.disable_modules)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            database = db.Database(settings.data_dir / "workspaces" / "default" / "workspace.db")
            database.migrate(modules)
        except Exception as error:
            app.state.start_error = error  # so that the start screen can say what is wrong
            raise
        try:
            db.use(database)
            registry.use(
                registry.Registry([m.name for m in modules], allow_fakes=settings.allow_fakes)
            )
            started = _start(modules)
            try:
                yield
            finally:
                _stop(started)
        finally:
            db.use(None)
            database.close()

    app = FastAPI(
        title="Nx FineTuningApp engine",
        version=__version__,
        description="Every action on the screens goes through this API. It listens on this computer only.",
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
        generate_unique_id_function=_operation_id,
        responses={
            "default": {"description": "An error", "content": {PROBLEM_JSON: {}}, "model": Problem}
        },
    )
    app.state.settings = settings
    app.state.modules = modules
    app.include_router(routes.router, prefix=f"{API_PREFIX}/core", tags=["core"])
    for module in modules:
        app.include_router(
            _router_of(module), prefix=f"{API_PREFIX}/{module.name}", tags=[module.name]
        )
    _add_error_handlers(app)
    _require_token(app, settings.token)
    return app


def _router_of(module: ModuleInfo) -> APIRouter:
    router = importlib.import_module(f"{module.package}.api").router
    if not isinstance(router, APIRouter):
        raise TypeError(f"{module.package}.api.router must be a fastapi.APIRouter")
    return router


def _start(modules: Collection[ModuleInfo]) -> list[ModuleInfo]:
    """Call `start()` in each module's `service.py` that has one. The modules it depends on come first."""
    started = []
    for module in in_start_order(modules):
        try:
            if start := getattr(_service_of(module), "start", None):
                start()
            started.append(module)
        except Exception:
            log.exception("The part `%s` could not start. The others go on.", module.name)
    return started


def _stop(started: list[ModuleInfo]) -> None:
    """Call `stop()` in the reverse order."""
    for module in reversed(started):
        try:
            if stop := getattr(_service_of(module), "stop", None):
                stop()
        except Exception:
            log.exception("The part `%s` could not stop cleanly.", module.name)


def _service_of(module: ModuleInfo) -> ModuleType:
    return importlib.import_module(f"{module.package}.service")


def _operation_id(route: APIRoute) -> str:
    return f"{route.tags[0]}_{route.name}" if route.tags else route.name


def _require_token(app: FastAPI, token: str) -> None:
    """Refuse callers without the one-time token, such as other programs and web pages on this computer."""

    @app.middleware("http")
    async def check_token(request: Request, call_next: Next) -> Response:
        host = request.headers.get("host", "").rpartition(":")[0]
        given = request.headers.get("authorization", "").removeprefix("Bearer ")
        # A web page that points its own name at 127.0.0.1 still sends that name as the host.
        if host != LOCALHOST or not secrets.compare_digest(given.encode(), token.encode()):
            return problem(
                401,
                "Not signed in to the engine",
                "core.bad_token",
                "This request does not carry the engine's one-time token.",
                "Use the app itself, which adds the token for you.",
            )
        try:
            return await call_next(request)
        except Exception as error:
            # An error that a module raised on purpose. Others go on to the handler for unexpected errors.
            if answer := problem_from(error):
                return answer
            raise


def _add_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def on_bad_request(_request: Request, error: RequestValidationError) -> JSONResponse:
        # Name the fields and the rules, never the values: they may hold document text.
        parts = [f"`{_field_name(item['loc'])}`: {item['msg']}" for item in error.errors()]
        return problem(
            422,
            "The request is not valid",
            "core.invalid_request",
            f"Some fields are not valid. {'; '.join(parts)}.",
            "Correct the fields named here and send the request again.",
        )

    @app.exception_handler(HTTPException)
    async def on_http_error(request: Request, error: HTTPException) -> JSONResponse:
        if error.status_code == 404:
            return problem(
                404,
                "Not found",
                "core.route_not_found",
                f"The engine has no address {request.url.path}.",
                "Check the address, or enable the module it belongs to.",
            )
        if error.status_code == 405:
            return problem(
                405,
                "Not possible here",
                "core.method_not_allowed",
                f"The address {request.url.path} does not accept {request.method}.",
                "Check the method in the API reference.",
            )
        return problem(
            error.status_code,
            "The request was refused",
            "core.http_error",
            f"The engine refused the request: {error.detail}.",
            "Check the request in the API reference.",
        )

    @app.exception_handler(Exception)
    async def on_unexpected(request: Request, error: Exception) -> JSONResponse:
        log.error("Unexpected error in %s %s", request.method, request.url.path, exc_info=error)
        return problem(
            500,
            "Something went wrong",
            "core.unexpected_error",
            "The app ran into an error that it did not expect. Your saved work is not affected.",
            "Try again. If it happens again, create a diagnostics file and send it to support.",
        )


def _field_name(location: tuple[Any, ...]) -> str:
    return (
        ".".join(str(part) for part in location if part not in ("body", "query", "path")) or "body"
    )
