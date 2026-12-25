"""The model servers of versions that are not live: the app starts one for a move in steps or
for a shadow, and stops it when nobody needs it any more."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from nx_gateway.settings import Refusal

from nx_engine.contracts.serving import EndpointState, ModelRef, Purpose, ServingError
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.targets import NOT_RUNNING, VERSION, Targets


class ModelServers:
    def __init__(
        self, parts: Parts, targets: Targets, in_flight: Callable[[str], int | None]
    ) -> None:
        """``in_flight`` counts the open requests of a model, and gives None when nobody knows
        it."""
        self._parts = parts
        self._targets = targets
        self._in_flight = in_flight
        self._users: list[Callable[[], Iterable[str]]] = []

    def used_by(self, needed: Callable[[], Iterable[str]]) -> None:
        """``needed`` names the models that must keep their server."""
        self._users.append(needed)

    def start(self, model: str, refusal: Refusal | None) -> Refusal | None:
        """Start the model server of a version that has none, for example after a restart of
        the app. Returns what still keeps the model from answering."""
        if refusal is None or refusal.code != NOT_RUNNING or not model.startswith(VERSION):
            return refusal
        version_id = model.removeprefix(VERSION)

        def begin() -> Refusal | None:
            try:
                self._parts.serving.start(ModelRef.version(version_id), Purpose.PRODUCTION)
            except ServingError as error:
                return Refusal(code=error.code, reason=error.detail)
            return None

        endpoint = self._targets.endpoint_of(version_id)
        if endpoint is None or endpoint.state is EndpointState.STOPPED:
            # At most once a minute, because loading a model is much work.
            problem: Refusal | None = self._targets.ask("start", version_id, begin)
            if problem is not None:
                return problem
        return self._targets.version(version_id).target.refusal

    def stop_unless_needed(self, version_id: str) -> bool:
        """False when it still has to finish an answer, so try it again later."""
        endpoint = self._targets.endpoint_of(version_id)
        needed = any(version_id in needed() for needed in self._users)
        if endpoint is not None and not needed and not self.is_live(version_id):
            if self._in_flight(version_id) != 0:
                return False
            self._parts.serving.stop(endpoint.id)
        return True

    def has_one(self, version_id: str) -> bool:
        return self._targets.endpoint_of(version_id) is not None

    def is_live(self, version_id: str) -> bool:
        return any(r.version_id == version_id for r in self._parts.serving.routes())
