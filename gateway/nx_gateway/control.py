"""The side door for the engine: settings go in, entries and counts come out.

It listens on 127.0.0.1 only, on a port of its own, and asks for the control token.
It is the engine that connects. So after a restart of the engine the gateway goes on,
and the engine finds it again.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
from dataclasses import asdict
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from nx_gateway.ask import ask
from nx_gateway.errors import GatewayError
from nx_gateway.listener import Listener
from nx_gateway.runtime import Runtime, SettingsFile, SettingsRefusedError, read_bundle
from nx_gateway.settings import version

logger = logging.getLogger(__name__)

MAX_READ = 5_000
MAX_WAIT_SECONDS = 30.0


class Control:
    def __init__(
        self, runtime: Runtime, listener: Listener, file: SettingsFile, token: str
    ) -> None:
        self.runtime = runtime
        self.listener = listener
        self.stop = asyncio.Event()
        self.drain_seconds = 30.0
        self._file = file
        self._version = version()
        self._expected = f"Bearer {token}".encode()

    def app(self) -> Starlette:
        return Starlette(
            routes=[
                Route("/control/status", self._status, methods=["GET"]),
                Route("/control/settings", self._settings, methods=["PUT"]),
                Route("/control/entries", self._entries, methods=["GET"]),
                Route("/control/copies", self._copies, methods=["GET"]),
                Route("/control/ask", self._ask, methods=["POST"]),
                Route("/control/shadows/take", self._take_shadows, methods=["POST"]),
                Route("/control/leave", self._leave, methods=["POST"]),
                Route("/control/stop", self._stop, methods=["POST"]),
            ]
        )

    def _refused(self, request: Request) -> Response | None:
        given = request.headers.get("authorization", "").encode()
        if hmac.compare_digest(given, self._expected):
            return None
        return JSONResponse({"code": "gateway.token_refused"}, status_code=401)

    async def _status(self, request: Request) -> Response:
        if refused := self._refused(request):
            return refused
        log = self.runtime.log
        return JSONResponse(
            {
                "version": self._version,
                "pid": os.getpid(),
                "instance": log.instance,
                "settings_revision": self.runtime.settings.revision,
                "waits_for_keys": self.runtime.waits_for_keys,
                "waiting_entries": log.waiting,
                "lost_entries": log.lost,
                "log_problem": log.problem,
                "in_flight": self.runtime.in_flight + self.runtime.shadows.in_flight(),
                "shadows": self.runtime.shadows.counts(),
                "paused_models": [asdict(pause) for pause in self.runtime.breaker.paused()],
                **self.listener.describe(),
                **self.runtime.added_times.summary(),
            }
        )

    async def _settings(self, request: Request) -> Response:
        if refused := self._refused(request):
            return refused
        try:
            bundle = read_bundle(await request.body())
        except SettingsRefusedError as error:
            return JSONResponse(
                {"code": "gateway.settings_refused", "detail": str(error)}, status_code=422
            )
        self.runtime.apply(bundle)
        self.listener.want(bundle.settings.listen)
        saved = True
        try:
            await asyncio.to_thread(self._file.save, self.runtime.settings)
        except OSError:
            # The new settings count at once. Only a start without the engine would miss them.
            logger.exception("The settings are in use, but they could not be stored.")
            saved = False
        return JSONResponse({"settings_revision": bundle.settings.revision, "saved": saved})

    async def _entries(self, request: Request) -> Response:
        if refused := self._refused(request):
            return refused
        query = request.query_params
        try:
            after = max(0, int(query.get("after", "0")))
            limit = min(max(1, int(query.get("limit", "1000"))), MAX_READ)
            wait = min(max(0.0, float(query.get("wait", "0"))), MAX_WAIT_SECONDS)
        except ValueError:
            return JSONResponse({"code": "gateway.query_not_valid"}, status_code=400)
        batch = await self.runtime.log.read(
            instance=query.get("instance"), after=after, limit=limit, wait_seconds=wait
        )
        return Response(batch.encode(), media_type="application/json")

    async def _copies(self, request: Request) -> Response:
        """Requests with their texts, for `traces`. They are nowhere else."""
        if refused := self._refused(request):
            return refused
        query = request.query_params
        try:
            after = max(0, int(query.get("after", "0")))
            limit = min(max(1, int(query.get("limit", "100"))), MAX_READ)
            wait = min(max(0.0, float(query.get("wait", "0"))), MAX_WAIT_SECONDS)
        except ValueError:
            return JSONResponse({"code": "gateway.query_not_valid"}, status_code=400)
        content = await self.runtime.copies.read(
            instance=query.get("instance"), after=after, limit=limit, wait_seconds=wait
        )
        return Response(content, media_type="application/json")

    async def _ask(self, request: Request) -> Response:
        """The engine tests one model with a question of its own."""
        if refused := self._refused(request):
            return refused
        try:
            body = json.loads(await request.body())
            target_id, payload = str(body["target_id"]), dict(body["payload"])
        except (ValueError, TypeError, KeyError, RecursionError):
            return JSONResponse({"code": "gateway.query_not_valid"}, status_code=400)
        try:
            told = await ask(self.runtime, target_id, payload)
        except GatewayError as error:
            # What a service writes can hold its key.
            data = self.runtime.masker.data(error.encode())
            return Response(data, error.status, media_type="application/json")
        return JSONResponse(asdict(told))

    async def _take_shadows(self, request: Request) -> Response:
        """Questions with their two answers, to be scored. The gateway forgets them now."""
        if refused := self._refused(request):
            return refused
        try:
            most = max(0, int(json.loads(await request.body())["most"]))
        except (ValueError, TypeError, KeyError):
            return JSONResponse({"code": "gateway.query_not_valid"}, status_code=400)
        texts = [asdict(one) for one in self.runtime.shadows.take_texts(most)]
        return JSONResponse({"texts": texts}, headers={"cache-control": "no-store"})

    async def _leave(self, request: Request) -> Response:
        """On a team server another gateway takes over. This one still answers everything."""
        if refused := self._refused(request):
            return refused
        self.runtime.is_leaving = True
        return JSONResponse({"leaving": True})

    async def _stop(self, request: Request) -> Response:
        if refused := self._refused(request):
            return refused
        body: Any = None
        try:
            body = json.loads(await request.body() or b"{}")
            self.drain_seconds = min(max(0.0, float(body.get("drain_seconds", 30))), 600.0)
        except (ValueError, TypeError, AttributeError):
            return JSONResponse({"code": "gateway.query_not_valid"}, status_code=400)
        self.stop.set()
        return JSONResponse({"stopping": True})
