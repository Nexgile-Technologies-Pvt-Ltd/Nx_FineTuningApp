"""Routes for sending the activity log to a SIEM."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from fastapi import APIRouter, Depends
from pydantic import Field, SecretStr

from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.security.audit.routes import leaves, leaves_none
from nx_engine.modules.security.identity.rights import MARK
from nx_engine.modules.security.log_export.service import LogExport, Target
from nx_engine.modules.security.log_export.ways import TargetSettings

router = APIRouter(prefix="/log-targets")
ADMINS = {MARK: "manage everywhere"}


def _service() -> LogExport:
    from nx_engine.modules.security.service import for_workspace

    return for_workspace().log_export


Service = Annotated[LogExport, Depends(_service)]
Name = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]*$")]


class LogTargetSettings(ContractModel):
    name: Name
    url: Annotated[str, Field(min_length=1, max_length=2000)]
    internal: bool = False
    """It is a computer inside the network of the company."""
    header: Annotated[str, Field(min_length=1, max_length=100)] = "Authorization"
    """Only for the kind `web`: the header that carries the token."""
    short_names: bool = False
    """Send short forms in place of names."""
    token: Annotated[SecretStr, Field(max_length=4000)] | None = None
    """When you change a target, nothing here means that the old token stays."""

    def settings(self) -> TargetSettings:
        return TargetSettings(
            url=self.url, internal=self.internal, header=self.header, short_names=self.short_names
        )

    def token_value(self) -> str | None:
        return self.token.get_secret_value().strip() or None if self.token else None


class NewLogTarget(LogTargetSettings):
    kind: Literal["splunk", "web", "syslog"]
    from_start: bool = False
    """Also send everything that is in the log already."""


class LogTargetChange(LogTargetSettings):
    is_on: bool


class LogTargetView(ContractModel):
    id: Id
    name: str
    kind: Literal["splunk", "web", "syslog"]
    url: str
    internal: bool
    header: str
    short_names: bool
    is_on: bool
    added_at: UtcDatetime
    last_sent_at: UtcDatetime | None
    waiting_entries: int
    waiting_mb: float
    oldest_waiting_at: UtcDatetime | None
    failing_since: UtcDatetime | None
    problem: str | None
    next_step: str | None

    @classmethod
    def of(cls, service: LogExport, target: Target) -> Self:
        waiting = service.waiting(target)
        return cls(
            id=target.id,
            name=target.name,
            kind=target.kind,
            url=target.settings.url,
            internal=target.settings.internal,
            header=target.settings.header,
            short_names=target.settings.short_names,
            is_on=target.is_on,
            added_at=target.added_at,
            last_sent_at=target.last_sent_at,
            waiting_entries=waiting.entries,
            waiting_mb=waiting.size_mb,
            oldest_waiting_at=waiting.oldest_at,
            failing_since=target.failing_since,
            problem=target.problem,
            next_step=target.next_step,
        )


class LogTargets(ContractModel):
    targets: list[LogTargetView]
    limit_mb: int
    """When more than this waits, the clean-up of old entries does not wait for the SIEM any more."""


class LogExportLimit(ContractModel):
    limit_mb: Annotated[int, Field(ge=10, le=1_000_000)]


class ShortFormQuestion(ContractModel):
    name: Name


class ShortForm(ContractModel):
    short_form: str


@router.get("", openapi_extra=ADMINS)
def list_log_targets(service: Service) -> LogTargets:
    """Every SIEM that gets the activity log, and what still waits for it."""
    return LogTargets(
        targets=[LogTargetView.of(service, it) for it in service.all()], limit_mb=service.limit_mb
    )


@router.post("", status_code=201, openapi_extra=ADMINS | leaves("security.log_target_added"))
def add_log_target(service: Service, body: NewLogTarget) -> LogTargetView:
    """Send the activity log there from now on. It is added only when a first entry arrives."""
    target = service.add(
        name=body.name.strip(),
        kind=body.kind,
        settings=body.settings(),
        token=body.token_value(),
        from_start=body.from_start,
    )
    return LogTargetView.of(service, target)


@router.put("/limit", openapi_extra=ADMINS | leaves("security.log_export_limit_changed"))
def set_log_export_limit(service: Service, body: LogExportLimit) -> LogTargets:
    """How much of the log may wait before the clean-up of old entries goes on without a SIEM."""
    service.set_limit(body.limit_mb)
    return list_log_targets(service)


@router.post(
    "/short-form",
    openapi_extra=ADMINS | leaves_none("Changes nothing: it works out the short form of a name."),
)
def get_short_form(service: Service, body: ShortFormQuestion) -> ShortForm:
    """What a SIEM shows in place of this name. For somebody who looks for a person there."""
    return ShortForm(short_form=service.short_form_of(body.name))


@router.put("/{target_id}", openapi_extra=ADMINS | leaves("security.log_target_changed"))
def change_log_target(service: Service, target_id: Id, body: LogTargetChange) -> LogTargetView:
    """Change or pause it. After a pause, everything that happened meanwhile goes out too."""
    target = service.change(
        target_id,
        name=body.name.strip(),
        settings=body.settings(),
        token=body.token_value(),
        is_on=body.is_on,
    )
    return LogTargetView.of(service, target)


@router.post(
    "/{target_id}/try",
    openapi_extra=ADMINS
    | leaves_none("Changes nothing: it sends now what the app would send later."),
)
def try_log_target(service: Service, target_id: Id) -> LogTargetView:
    """Send what waits now. The answer says whether it worked."""
    return LogTargetView.of(service, service.try_now(target_id))


@router.delete(
    "/{target_id}", status_code=204, openapi_extra=ADMINS | leaves("security.log_target_removed")
)
def remove_log_target(service: Service, target_id: Id) -> None:
    """Stop sending the log there, and forget the token."""
    service.remove(target_id)
