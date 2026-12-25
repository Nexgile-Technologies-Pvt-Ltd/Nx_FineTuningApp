"""A stand-in for the `serving` module, with made-up data.

Nothing answers at the addresses it returns. Every name and number is invented:

    from nx_engine.fakes.serving import FakeServing

    serving = FakeServing()                            # every version may be released
    serving = FakeServing(released={"version-1"})      # only this one has passed the gate
"""

from __future__ import annotations

import itertools
import math
from collections import Counter
from collections.abc import Collection
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from nx_engine.contracts.serving import (
    AgentUse,
    Endpoint,
    EndpointNotFoundError,
    EndpointState,
    Engine,
    ModelRef,
    NoRollbackError,
    NotReleasedError,
    OutsideCopy,
    Percentiles,
    Purpose,
    RequestOutcome,
    RequestRecord,
    Route,
    ServingError,
    ServingStats,
    StartFailedError,
    Switch,
    SwitchNotFoundError,
    SwitchState,
)

IS_FAKE = True

_NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


class FakeServing:
    """Keeps everything in memory. It starts no process and opens no port."""

    is_fake = True

    def __init__(
        self,
        *,
        released: Collection[str] | None = None,
        broken: Collection[str] = (),
        room_for_two: bool = True,
    ) -> None:
        """`released` are the versions that have passed the gate; None means all.
        `broken` versions fail when they start. Without `room_for_two`, a switch
        needs `allow_break`."""
        self.released = released
        self.broken = broken
        self.room_for_two = room_for_two
        self.servers: dict[str, Endpoint] = {}
        self.switches: dict[str, Switch] = {}
        self.lines: dict[str, Route] = {}
        self.requests: list[RequestRecord] = []
        self.outside: dict[str, OutsideCopy] = {}
        """Copies at other places, by their ID. A test puts them in."""
        self._numbers = itertools.count(1)

    def _new_id(self) -> str:
        return f"01900000-0000-7000-a000-{next(self._numbers):012d}"

    def _check_released(self, version_id: str) -> None:
        if self.released is not None and version_id not in self.released:
            raise NotReleasedError(f"The version {version_id} has not passed the gate.")

    def start(self, model_ref: ModelRef, purpose: Purpose) -> Endpoint:
        if purpose is Purpose.PRODUCTION:
            if model_ref.version_id is None:
                raise NotReleasedError("Only a registered version can serve in production.")
            self._check_released(model_ref.version_id)
        for endpoint in self.endpoints():
            if endpoint.model == model_ref and endpoint.purpose is purpose:
                if endpoint.state is not EndpointState.FAILED:
                    return endpoint
                self.stop(endpoint.id)
        endpoint_id = self._new_id()
        broken = model_ref.id in self.broken
        endpoint = Endpoint(
            id=endpoint_id,
            model=model_ref,
            purpose=purpose,
            engine=Engine.LLAMA_CPP,
            state=EndpointState.FAILED if broken else EndpointState.READY,
            base_url=f"http://127.0.0.1:{50_000 + len(self.servers)}/v1",
            model_name=f"sample-{model_ref.id}",
            api_key="sample-key-that-opens-nothing",
            created_at=_NOW,
            ready_at=None if broken else _NOW,
            context_tokens=4096,
            memory_bytes=5_000_000_000,
            precision="4 bit",
            reason="Sample: this version does not load." if broken else None,
        )
        self.servers[endpoint_id] = endpoint
        return endpoint

    def wait_until_ready(self, endpoint_id: str, timeout: timedelta | None = None) -> Endpoint:
        endpoint = self.get(endpoint_id)
        if endpoint.state is not EndpointState.READY:
            raise StartFailedError(endpoint.reason or "The model server has stopped.")
        return endpoint

    def stop(self, endpoint_id: str) -> Endpoint:
        endpoint = self.get(endpoint_id)
        for route in self.lines.values():
            if route.endpoint.id == endpoint_id:
                raise ServingError(
                    "This model is live, so it cannot be stopped.",
                    next_step="Switch the model line to another version first.",
                )
        self.servers[endpoint_id] = replace(endpoint, state=EndpointState.STOPPED)
        return self.servers[endpoint_id]

    def get(self, endpoint_id: str) -> Endpoint:
        try:
            return self.servers[endpoint_id]
        except KeyError:
            raise EndpointNotFoundError(
                f"There is no model server with the ID {endpoint_id}."
            ) from None

    def endpoints(self, *, line_id: str | None = None) -> list[Endpoint]:
        return [
            e
            for e in reversed(self.servers.values())
            if e.state is not EndpointState.STOPPED and (line_id is None or e.line_id == line_id)
        ]

    def switch(
        self,
        line_id: str,
        version_id: str,
        *,
        allow_break: bool = False,
        reason: str | None = None,
    ) -> Switch:
        self._check_released(version_id)
        return self._move(line_id, version_id, is_rollback=False, allow_break=allow_break)

    def rollback(self, line_id: str, *, reason: str | None = None) -> Switch:
        route = self.lines.get(line_id)
        if route is None or route.previous_version_id is None:
            raise NoRollbackError("There is no earlier version of this model line.")
        return self._move(line_id, route.previous_version_id, is_rollback=True, allow_break=True)

    def take_down(self, line_id: str, *, reason: str | None = None) -> None:
        route = self.lines.pop(line_id, None)
        if route is not None:
            self.stop(route.endpoint.id)

    def _move(
        self, line_id: str, version_id: str, *, is_rollback: bool, allow_break: bool
    ) -> Switch:
        old = self.lines.get(line_id)
        switch = Switch(
            id=self._new_id(),
            line_id=line_id,
            from_version_id=old.version_id if old else None,
            to_version_id=version_id,
            is_rollback=is_rollback,
            state=SwitchState.DONE,
            started_at=_NOW,
            ended_at=_NOW,
        )
        if old and not self.room_for_two and not allow_break:
            switch = replace(
                switch,
                state=SwitchState.NEEDS_CONSENT,
                ended_at=None,
                reason="Sample: there is no room for both versions.",
            )
        else:
            endpoint = self.start(ModelRef.version(version_id), Purpose.PRODUCTION)
            if endpoint.state is EndpointState.FAILED:
                switch = replace(switch, state=SwitchState.FAILED, reason=endpoint.reason)
            else:
                endpoint = replace(endpoint, line_id=line_id)
                self.servers[endpoint.id] = endpoint
                self.lines[line_id] = Route(
                    line_id=line_id,
                    version_id=version_id,
                    endpoint=endpoint,
                    changed_at=_NOW,
                    revision=old.revision + 1 if old else 1,
                    previous_version_id=old.version_id if old else None,
                    previous_ready_until=_NOW + timedelta(minutes=30) if old else None,
                )
        self.switches[switch.id] = switch
        return switch

    def get_switch(self, switch_id: str) -> Switch:
        try:
            return self.switches[switch_id]
        except KeyError:
            raise SwitchNotFoundError(f"There is no switch with the ID {switch_id}.") from None

    def route(self, line_id: str) -> Route | None:
        return self.lines.get(line_id)

    def routes(self) -> list[Route]:
        return list(self.lines.values())

    def outside_copies(self, *, line_id: str | None = None) -> list[OutsideCopy]:
        return [
            copy
            for copy in self.outside.values()
            if line_id is None or copy.endpoint.line_id == line_id
        ]

    def record_request(self, record: RequestRecord) -> None:
        self.requests.append(record)

    def stats(self, version_id: str, since: datetime, until: datetime) -> ServingStats:
        ids = {e.id for e in self.servers.values() if e.model.version_id == version_id}
        found = [r for r in self.requests if r.endpoint_id in ids and since <= r.at < until]
        good = [r for r in found if r.outcome is RequestOutcome.OK]
        errors = [r for r in found if r.outcome is RequestOutcome.ERROR]
        refused = [r for r in found if r.outcome is RequestOutcome.REFUSED]
        by_agent = Counter(r.agent for r in found)
        tokens = [r.output_tokens for r in found if r.output_tokens is not None]
        seconds = max((until - since).total_seconds(), 1e-9)
        return ServingStats(
            version_id=version_id,
            since=since,
            until=until,
            requests=len(found),
            errors=len(errors),
            cancelled=len(found) - len(good) - len(errors) - len(refused),
            refused=len(refused),
            first_token=_percentiles(
                [r.first_token_ms for r in good if r.first_token_ms is not None]
            ),
            total=_percentiles([r.total_ms for r in good]),
            output_tokens_per_second=sum(tokens) / seconds if tokens else None,
            requests_per_minute=len(found) * 60 / seconds,
            gpu_use_percent=None,
            agents=tuple(
                AgentUse(
                    agent=agent,
                    requests=count,
                    errors=sum(r.agent == agent for r in errors),
                    cancelled=sum(
                        r.agent == agent and r.outcome is RequestOutcome.CANCELLED for r in found
                    ),
                )
                for agent, count in by_agent.most_common()
            ),
        )


def _percentiles(values: list[float]) -> Percentiles | None:
    """Nearest rank: the smallest value that covers the share."""
    if not values:
        return None
    ordered = sorted(values)

    def rank(share: float) -> float:
        return ordered[max(math.ceil(share * len(ordered)) - 1, 0)]

    return Percentiles(p50_ms=rank(0.50), p95_ms=rank(0.95), requests=len(ordered))
