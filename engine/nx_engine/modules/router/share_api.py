"""Routes for the watch on expensive models: its alerts, and what a person says about them."""

from __future__ import annotations

from collections.abc import Sequence

from fastapi import APIRouter
from pydantic import Field

from nx_engine.core.types import ContractModel, UtcDatetime
from nx_engine.modules.router.agents import KeyInfo
from nx_engine.modules.router.service import RouterService
from nx_engine.modules.router.share_alerts import (
    Named,
    ShareAlert,
    ShareAlertKind,
    ShareAlertState,
    ShareScope,
)
from nx_engine.modules.router.share_math import HISTORY_SLOTS, LEAST_BEFORE, SLOT_SECONDS
from nx_engine.modules.router.web import Service, logs

router = APIRouter(prefix="/share-alerts")

_LOOK = {"x-right": "look everywhere"}
_DECIDE = {"x-right": "build everywhere"}


class ShareAlertKey(ContractModel):
    """The key behind an alert. The newest one, when keys replaced each other."""

    id: str
    ending: str
    agent_id: str
    agent_name: str
    is_working: bool
    expensive_per_hour: int | None


class ShareAlertPart(ContractModel):
    name: str
    requests: int = Field(description="Of the expensive requests that were looked at.")


class ShareAlertKeyPart(ContractModel):
    key: ShareAlertKey
    requests: int = Field(description="Of the expensive requests that were looked at.")


class ShareAlertMove(ContractModel):
    task: str
    to_name: str
    percent: int


class ShareAlertCauses(ContractModel):
    """Where the newest expensive requests come from, and what happened just before."""

    looked_at: int = Field(description="0: the log does not have these requests any more.")
    keys: list[ShareAlertKeyPart]
    tasks: list[ShareAlertPart]
    users: list[ShareAlertPart] = Field(description="Digests, as in the log.")
    hard_cases: int = Field(description="A rule for hard cases sent them up.")
    fallbacks: int = Field(description="Another model failed before.")
    policy_number: int | None = Field(description="It became active just before.")
    move: ShareAlertMove | None


class ShareAlertView(ContractModel):
    id: str
    kind: ShareAlertKind
    scope: ShareScope
    key: ShareAlertKey | None
    task: str | None = Field(description="Empty: the requests without a known task.")
    state: ShareAlertState
    began_at: UtcDatetime
    found_at: UtcDatetime
    last_at: UtcDatetime
    ended_at: UtcDatetime | None = Field(description="None while it goes on.")
    percent: float = Field(description="Of its requests went to an expensive model.")
    highest_percent: float
    usual_percent: float
    is_new: bool = Field(
        description="It has too few earlier requests, so the usual percentage is that of all."
    )
    requests: int
    expensive: int = Field(description="Of a passage: the questions with the sign of a hard case.")
    usual_per_hour: int = Field(description="The most expensive requests in an hour before.")
    allowed_percent: float | None = Field(description="Up to this, a rise is no news any more.")
    decided_at: UtcDatetime | None
    decided_by: str | None
    causes: ShareAlertCauses


class ShareAlertsView(ContractModel):
    open: list[ShareAlertView] = Field(description="Nobody has decided about them yet.")
    decided: list[ShareAlertView]
    exceptions: list[ShareAlertView]
    requests_seen: int = Field(description="In the days that say what is usual.")
    requests_needed: int = Field(description="With fewer, nobody knows what is usual.")
    days: int


@router.get("", openapi_extra=_LOOK)
def list_share_alerts(service: Service) -> ShareAlertsView:
    """List what the watch on expensive models found."""
    names = _Names(service)
    return ShareAlertsView(
        open=[_view(alert, names) for alert in service.share_alerts.open_ones()],
        decided=[_view(alert, names) for alert in service.share_alerts.decided()],
        exceptions=[_view(alert, names) for alert in service.share_alerts.exceptions()],
        requests_seen=service.share_watch.requests_seen(),
        requests_needed=LEAST_BEFORE,
        days=HISTORY_SLOTS * SLOT_SECONDS // 86_400,
    )


@router.post(
    "/{alert_id}/expected",
    status_code=204,
    openapi_extra=_DECIDE | logs("router.share_rise_expected"),
)
def expect_share_rise(alert_id: str, service: Service) -> None:
    """Say that this is right. The same is no news from now on."""
    service.share_alerts.expect(alert_id)


@router.post(
    "/{alert_id}/misuse",
    status_code=204,
    openapi_extra=_DECIDE | logs("router.share_rise_misuse"),
)
def call_share_rise_misuse(alert_id: str, service: Service) -> None:
    """Say that somebody took care of it. Its requests never count as usual."""
    service.share_alerts.call_misuse(alert_id)


@router.post(
    "/{alert_id}/watch-again",
    status_code=204,
    openapi_extra=_DECIDE | logs("router.share_watched_again"),
)
def watch_share_again(alert_id: str, service: Service) -> None:
    """End an exception."""
    service.share_alerts.watch_again(alert_id)


class _Names:
    def __init__(self, service: RouterService) -> None:
        self._agents = {id: row.name for id, row in service.agents.with_archived().items()}
        self._now = service.now()
        self._keys: dict[str, KeyInfo] = {}
        every_key = service.agents.keys()
        # The newest comes first, and an old one can still work for a while beside it.
        for key in every_key:
            self._keys.setdefault(key.replaces or key.id, key)

    def key(self, first_id: str) -> ShareAlertKey | None:
        key = self._keys.get(first_id)
        if key is None:
            return None
        return ShareAlertKey(
            id=key.id,
            ending=key.ending,
            agent_id=key.agent_id,
            agent_name=self._agents.get(key.agent_id, key.agent_id),
            is_working=key.revoked_at is None
            and (key.expires_at is None or key.expires_at > self._now),
            expensive_per_hour=key.expensive_per_hour,
        )


def _view(alert: ShareAlert, names: _Names) -> ShareAlertView:
    facts = alert.facts
    return ShareAlertView(
        id=alert.id,
        kind=alert.kind,
        scope=alert.scope,
        key=names.key(alert.scope_id) if alert.scope is ShareScope.KEY else None,
        task=alert.scope_id if alert.scope is ShareScope.TASK else None,
        state=alert.state,
        began_at=alert.began_at,
        found_at=alert.found_at,
        last_at=alert.last_at,
        ended_at=alert.ended_at,
        percent=100 * alert.share,
        highest_percent=100 * alert.highest_share,
        usual_percent=100 * alert.usual_share,
        is_new=alert.is_new,
        requests=alert.requests,
        expensive=alert.expensive,
        usual_per_hour=alert.usual_per_hour,
        allowed_percent=100 * alert.allowed_share if alert.allowed_share is not None else None,
        decided_at=alert.decided_at,
        decided_by=alert.decided_by,
        causes=ShareAlertCauses(
            looked_at=facts.looked_at,
            keys=[
                ShareAlertKeyPart(key=key, requests=one.requests)
                for one in facts.keys
                if (key := names.key(one.id)) is not None
            ],
            tasks=_parts(facts.tasks),
            users=_parts(facts.users),
            hard_cases=facts.hard_cases,
            fallbacks=facts.fallbacks,
            policy_number=facts.policy_number,
            move=ShareAlertMove(task=facts.move[0], to_name=facts.move[1], percent=facts.move[2])
            if facts.move is not None
            else None,
        ),
    )


def _parts(found: Sequence[Named]) -> list[ShareAlertPart]:
    return [ShareAlertPart(name=one.id, requests=one.requests) for one in found]
