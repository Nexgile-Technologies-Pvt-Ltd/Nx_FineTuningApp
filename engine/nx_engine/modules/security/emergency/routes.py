"""Routes of emergency access. They answer on the team server only. The one for somebody who cannot sign
in is `POST /sign-in/emergency` in `identity/routes.py`."""

from __future__ import annotations

from typing import Annotated, Self

from fastapi import APIRouter, Depends
from pydantic import Field, SecretStr

from nx_engine.contracts.security import AuditResult
from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.security.audit.routes import leaves
from nx_engine.modules.security.emergency.service import (
    LASTS,
    OFTEN,
    OFTEN_WITHIN,
    Code,
    Emergency,
    Use,
)
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.rights import MARK
from nx_engine.modules.security.identity.routes import ADMINS, ONE_LINE

router = APIRouter(prefix="/emergency")
EVERYONE = {MARK: "everyone"}


def _service() -> Emergency:
    from nx_engine.modules.security.service import for_workspace

    if not who.on_server():
        raise who.SignInNeededError("Everybody here works without signing in.")
    return for_workspace().identity.emergency


Service = Annotated[Emergency, Depends(_service)]


class EmergencyCodeView(ContractModel):
    id: Id
    place: str
    made_by: str
    made_at: UtcDatetime
    used_at: UtcDatetime | None

    @classmethod
    def of(cls, code: Code) -> Self:
        return cls(
            id=code.id,
            place=code.place,
            made_by=code.made_by,
            made_at=code.made_at,
            used_at=code.used_at,
        )


class EmergencyUseView(ContractModel):
    id: Id
    name: str
    signed_in: bool
    """False: nobody checked the name. They used the code because they could not sign in."""
    place: str
    why: str
    started_at: UtcDatetime
    ends_at: UtcDatetime
    ended_at: UtcDatetime | None
    ended_because: str | None
    """`time`, `person`, `admin` or `signed_out`."""
    checked_by: str | None
    checked_at: UtcDatetime | None

    @classmethod
    def of(cls, use: Use) -> Self:
        return cls(
            id=use.id,
            name=use.name,
            signed_in=use.person_id is not None,
            place=use.place,
            why=use.why,
            started_at=use.started_at,
            ends_at=use.ends_at,
            ended_at=use.ended_at,
            ended_because=use.ended_because,
            checked_by=use.checked_by,
            checked_at=use.checked_at,
        )


class EmergencyView(ContractModel):
    codes: list[EmergencyCodeView]
    uses: list[EmergencyUseView]
    """Of the last year, the newest first."""
    lasts_minutes: int
    lately: int
    """How often somebody used it in the last `lately_days`."""
    lately_days: int
    is_often: bool


class NewEmergencyCode(ContractModel):
    place: Annotated[str, Field(min_length=2, max_length=100, pattern=ONE_LINE)]
    """Where the code will be kept."""


class MadeEmergencyCode(ContractModel):
    code: str
    """The app shows it this one time."""


class EmergencyStart(ContractModel):
    code: Annotated[SecretStr, Field(max_length=100)]
    why: Annotated[str, Field(min_length=10, max_length=250, pattern=ONE_LINE)]


class MyEmergency(ContractModel):
    use: EmergencyUseView | None
    """The one that runs now in this session."""
    lasts_minutes: int


class EmergencyDone(ContractModel):
    action: str
    result: AuditResult
    count: int


class EmergencyEntry(ContractModel):
    number: int
    at: UtcDatetime
    action: str
    object_type: str
    object_id: str
    result: AuditResult


class EmergencyAlert(ContractModel):
    about: str
    made_at: UtcDatetime
    state: str
    """`waiting`, `sent`, `given_up` or `no_address`."""
    problem: str | None


class EmergencyReport(ContractModel):
    use: EmergencyUseView
    done: list[EmergencyDone]
    entries: list[EmergencyEntry]
    """The newest 200. The whole list is in the activity log: search for the ID of the use."""
    alerts: list[EmergencyAlert]


# -- for everybody ---------------------------------------------------------------------------- #


@router.get("/mine", openapi_extra=EVERYONE)
def get_my_emergency(service: Service) -> MyEmergency:
    """Whether emergency access runs in this session, and until when."""
    caller = who.caller()
    running = service.get(caller.emergency) if caller and caller.emergency else None
    return MyEmergency(
        use=EmergencyUseView.of(running) if running else None,
        lasts_minutes=int(LASTS.total_seconds() // 60),
    )


@router.post(
    "/mine", status_code=201, openapi_extra=EVERYONE | leaves("security.emergency_started")
)
def start_emergency(service: Service, body: EmergencyStart) -> MyEmergency:
    """Use a code. For an hour you may do what a Builder and an Admin may do, but not approve."""
    use = service.start(body.code.get_secret_value(), body.why.strip())
    return MyEmergency(use=EmergencyUseView.of(use), lasts_minutes=int(LASTS.total_seconds() // 60))


@router.delete(
    "/mine", status_code=204, openapi_extra=EVERYONE | leaves("security.emergency_ended")
)
def end_my_emergency(service: Service) -> None:
    """End it before the time is over."""
    service.end_mine()


# -- for admins ---------------------------------------------------------------------------------- #


@router.get("", openapi_extra=ADMINS)
def get_emergency(service: Service) -> EmergencyView:
    """The codes, and each time that somebody used one."""
    lately = service.times_lately()
    return EmergencyView(
        codes=[EmergencyCodeView.of(it) for it in service.codes()],
        uses=[EmergencyUseView.of(it) for it in service.uses()],
        lasts_minutes=int(LASTS.total_seconds() // 60),
        lately=lately,
        lately_days=OFTEN_WITHIN.days,
        is_often=lately >= OFTEN,
    )


@router.post(
    "/codes", status_code=201, openapi_extra=ADMINS | leaves("security.emergency_code_made")
)
def make_emergency_code(service: Service, body: NewEmergencyCode) -> MadeEmergencyCode:
    """Make a code that works once. Keep it where people find it in an emergency."""
    return MadeEmergencyCode(code=service.make_code(body.place.strip()))


@router.delete(
    "/codes/{code_id}",
    status_code=204,
    openapi_extra=ADMINS | leaves("security.emergency_code_removed"),
)
def remove_emergency_code(service: Service, code_id: Id) -> None:
    """The code does not work any more, or it was used and leaves the list."""
    service.remove_code(code_id)


@router.get("/uses/{use_id}", openapi_extra=ADMINS)
def get_emergency_report(service: Service, use_id: Id) -> EmergencyReport:
    """What happened during this emergency access. It is made from the activity log."""
    report = service.report(use_id)
    return EmergencyReport(
        use=EmergencyUseView.of(report.use),
        done=[
            EmergencyDone(action=it.action, result=it.result, count=it.count) for it in report.done
        ],
        entries=[
            EmergencyEntry(
                number=it.number,
                at=it.at,
                action=it.action,
                object_type=it.object_type,
                object_id=it.object_id,
                result=it.result,
            )
            for it in report.entries
        ],
        alerts=[
            EmergencyAlert(about=it.about, made_at=it.made_at, state=it.state, problem=it.problem)
            for it in report.alerts
        ],
    )


@router.post(
    "/uses/{use_id}/end",
    status_code=204,
    openapi_extra=ADMINS | leaves("security.emergency_ended"),
)
def end_emergency(service: Service, use_id: Id) -> None:
    """End somebody's emergency access now."""
    service.end(use_id)


@router.post(
    "/uses/{use_id}/checked",
    status_code=204,
    openapi_extra=ADMINS | leaves("security.emergency_report_read"),
)
def note_emergency_report_read(service: Service, use_id: Id) -> None:
    """Say that you have read the report. Another person than the one it is about has to do it."""
    service.note_checked(use_id)
