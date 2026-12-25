"""Routes for the address of the alerts."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import Field, SecretStr

from nx_engine.core.types import ContractModel
from nx_engine.modules.security.alerts.service import Alerts
from nx_engine.modules.security.audit.routes import leaves
from nx_engine.modules.security.identity.rights import MARK

router = APIRouter(prefix="/alerts")
ADMINS = {MARK: "manage everywhere"}


def _service() -> Alerts:
    from nx_engine.modules.security.service import for_workspace

    return for_workspace().alerts


Service = Annotated[Alerts, Depends(_service)]


class AlertPlaceView(ContractModel):
    host: str
    port: int
    internal: bool


class AlertsView(ContractModel):
    place: AlertPlaceView | None
    """None: alerts stay in the app. Only the host is here, because the whole address is a secret."""
    not_arrived: int
    """Alerts of the last day that could not be sent so far."""


class AlertAddress(ContractModel):
    url: Annotated[SecretStr, Field(max_length=2000)]
    internal: bool = False
    """It is a computer inside the network of the company."""


def _view(alerts: Alerts) -> AlertsView:
    place = alerts.place()
    return AlertsView(
        place=AlertPlaceView(host=place.host, port=place.port, internal=place.internal)
        if place
        else None,
        not_arrived=alerts.not_arrived(),
    )


@router.get("", openapi_extra=ADMINS)
def get_alerts(service: Service) -> AlertsView:
    """Where alerts go, and whether they arrive."""
    return _view(service)


@router.put("/address", openapi_extra=ADMINS | leaves("security.alert_address_changed"))
def set_alert_address(service: Service, body: AlertAddress) -> AlertsView:
    """Send alerts to this web address from now on. A first message goes there at once."""
    service.set_address(body.url.get_secret_value(), internal=body.internal)
    return _view(service)


@router.delete(
    "/address", status_code=204, openapi_extra=ADMINS | leaves("security.alert_address_removed")
)
def remove_alert_address(service: Service) -> None:
    """Alerts then only show up in the app."""
    service.remove_address()
