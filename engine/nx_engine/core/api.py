"""Builds the HTTP API from the enabled modules."""

from __future__ import annotations

import importlib
import logging
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.telemetry import TelemetryConfig
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from .. import __version__
from . import host, routes, server_routes
from .errors import AppError, NotAvailableError
from .host import Host
from .modules import ModuleInfo, enabled_modules
from .open_doors import keep_doors_open
from .settings import ServerSettings, Settings
from .web import PROBLEM_JSON, Problem, problem, problem_from, route_of

Next = Callable[[Request], Awaitable[Response]]

log = logging.getLogger(__name__)

API_PREFIX = "/api/v1"
LOCALHOST = "127.0.0.1"
NO_TELEMETRY: TelemetryConfig = {
    "tracing": False,
    "metrics": False,
    "logs": False,
    "operation_spans": False,
    "auto_configure": False,
}


def create_app(settings: Settings) -> FastAPI:
    """Build the API. The workspace opens when the app starts, not here."""
    keep_doors_open()
    modules = enabled_modules(settings.enable_modules, settings.disable_modules)

    engine = Host(settings, modules)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            host.use(engine)
            await run_in_threadpool(engine.start)
        except Exception as error:
            app.state.start_error = error  # so that the start screen can say what is wrong
            raise
        try:
            yield
        finally:
            await run_in_threadpool(engine.stop)
            host.use(None)

    app = FastAPI(
        title="Nx FineTuningApp engine",
        version=__version__,
        description="Every action on the screens goes through this API. It listens on this computer only.",
        openapi_url=f"{API_PREFIX}/openapi.json",
        # FastAPI can send traces and the text of errors to an address in the environment. Ours are in `telemetry.py`.
        telemetry=NO_TELEMETRY,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
        generate_unique_id_function=_operation_id,
        responses={
            "default": {"description": "An error", "content": {PROBLEM_JSON: {}}, "model": Problem}
        },
    )
    engine.app = app
    app.state.settings = settings
    app.state.modules = modules
    for router in (routes.router, server_routes.router):
        app.include_router(router, prefix=f"{API_PREFIX}/core", tags=["core"])
    for module in modules:
        app.include_router(
            _router_of(module), prefix=f"{API_PREFIX}/{module.name}", tags=[module.name]
        )
    _add_error_handlers(app)
    _explain_errors(app)
    if settings.server:
        _add_health(app, engine, settings.server)
    if settings.server and settings.server.sign_in:
        _require_session(app, modules)
    else:
        _note_reads(app, modules)
        if settings.server:
            _close_without_key(app, modules)
        _require_token(app, settings.token, any_host=settings.server is not None)
    if engine.telemetry:
        from .telemetry import Watched  # not in the desktop app

        app.add_middleware(Watched, telemetry=engine.telemetry, quiet=(HEALTH,))
    return app


def _router_of(module: ModuleInfo) -> APIRouter:
    router = importlib.import_module(f"{module.package}.api").router
    if not isinstance(router, APIRouter):
        raise TypeError(f"{module.package}.api.router must be a fastapi.APIRouter")
    return router


def routes_of(app: FastAPI) -> dict[str, dict[str, dict[str, Any]]]:
    """What each route carries besides its data, such as `x-right`, by path and method.

    The whole description of the API has it too, but takes seconds to make."""
    paths: dict[str, dict[str, dict[str, Any]]] = {}
    for route in iter_route_contexts(app.routes):
        if isinstance(route.original_route, APIRoute) and route.include_in_schema:
            assert route.path_format is not None
            for method in route.methods or ():
                paths.setdefault(route.path_format, {})[method.lower()] = route.openapi_extra or {}
    return paths


def _operation_id(route: APIRoute) -> str:
    return f"{route.tags[0]}_{route.name}" if route.tags else route.name


OLDEST_APP = "0.1.0"
"""The oldest desktop app that still works with this server. Raise it with a change that an older app does not
survive, such as an address in the API that is gone."""
HEALTH = "/health/"
OPEN = (f"{HEALTH}live", f"{HEALTH}ready", f"{API_PREFIX}/core/health")
"""What the team server answers to everybody. It says how the server is, and nothing about its content."""


def _add_health(app: FastAPI, engine: Host, server: ServerSettings) -> None:
    """For Kubernetes, which asks without a token. So the answers name a part, and never an address."""

    about = {"status": "ok", "version": __version__, "oldest_app": OLDEST_APP}
    if server.name:
        about["name"] = server.name

    @app.get(f"{HEALTH}live", include_in_schema=False)
    async def live() -> dict[str, str]:
        """This program runs. Kubernetes starts it again when this has no answer. The app reads the rest."""
        return about

    @app.get(f"{HEALTH}ready", include_in_schema=False)
    async def ready() -> JSONResponse:
        """Requests can be answered now. Kubernetes sends none while this says no."""
        if reason := engine.not_ready():
            return JSONResponse(
                {"status": "not ready", "code": reason.code, "title": reason.title}, 503
            )
        return JSONResponse({"status": "ready"})


def _require_session(app: FastAPI, modules: Sequence[ModuleInfo]) -> None:
    """Let in only people who have signed in (#190). `security` stands in front of the whole app."""
    if not any(module.name == "security" for module in modules):
        raise SignInMissingError
    gate = importlib.import_module("nx_engine.modules.security.service").Gate
    app.add_middleware(gate, always_open=OPEN)


def _note_reads(app: FastAPI, modules: Sequence[ModuleInfo]) -> None:
    """The activity log says who read training content (ADM-4). With a login, the gate does this too."""
    if any(module.name == "security" for module in modules):
        app.add_middleware(importlib.import_module("nx_engine.modules.security.service").Reads)


def _close_without_key(app: FastAPI, modules: Sequence[ModuleInfo]) -> None:
    """A team server shows nothing while its customer has taken the key back (#193). With a login, the gate does this."""
    if not any(module.name == "security" for module in modules):
        return
    security = importlib.import_module("nx_engine.modules.security.service")
    stays_open = importlib.import_module("nx_engine.modules.security.identity.gate").STAYS_OPEN

    @app.middleware("http")
    async def look_for_the_key(request: Request, call_next: Next) -> Response:
        path = request.url.path
        if not path.startswith((HEALTH, *stays_open)):
            try:
                why = security.for_workspace().closed
            except AppError:
                why = None  # The server is not ready yet, and the route says so itself.
            if why and (answer := problem_from(why)):
                return answer
        return await call_next(request)


class SignInMissingError(NotAvailableError):
    """Nobody would check who calls, so the server does not start."""

    code = "core.sign_in_missing"
    title = "The server cannot check who calls"

    def __init__(self) -> None:
        super().__init__(
            "People have to sign in, and the module `security` is switched off.",
            next_step="Take `security` out of NX_DISABLE_MODULES, then start the server again.",
        )


def _explain_errors(app: FastAPI) -> None:
    @app.middleware("http")
    async def explain(request: Request, call_next: Next) -> Response:
        try:
            return await call_next(request)
        except Exception as error:
            # An error that a module raised on purpose. Others go on to the handler for unexpected errors.
            if answer := problem_from(error):
                return answer
            raise


def _require_token(app: FastAPI, token: str, *, any_host: bool = False) -> None:
    """Refuse callers without the token, such as other programs and web pages on this computer.

    A team server has names of its own, so it allows `any_host`.
    """

    @app.middleware("http")
    async def check_token(request: Request, call_next: Next) -> Response:
        if any_host and request.url.path.startswith(HEALTH):
            return await call_next(request)
        host = request.headers.get("host", "").rpartition(":")[0]
        given = request.headers.get("authorization", "").removeprefix("Bearer ")
        # A web page that points its own name at 127.0.0.1 still sends that name as the host.
        known = any_host or host == LOCALHOST
        if not known or not secrets.compare_digest(given.encode(), token.encode()):
            return problem(
                401,
                "Not signed in to the engine",
                "core.bad_token",
                "This request does not carry the engine's one-time token.",
                "Use the app itself, which adds the token for you.",
            )
        return await call_next(request)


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
        route = route_of(request.scope)
        log.error("Unexpected error in %s %s", request.method, route, exc_info=error)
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
