"""Routes of the console, for admins only. They show states, numbers and times, and no content."""

from __future__ import annotations

from fastapi import APIRouter

from nx_engine.core.types import ContractModel
from nx_engine.modules.security.audit.routes import leaves
from nx_engine.modules.security.console.service import console
from nx_engine.modules.security.console.views import (
    ActionName,
    ConsoleJob,
    ConsolePart,
    ConsoleView,
)

router = APIRouter(prefix="/console")


@router.get("")
def get_console() -> ConsoleView:
    """Everything on the console. A part that does not work leaves only its own place empty."""
    return console().everything()


@router.post("/ask", openapi_extra=leaves("security.console_parts_asked"))
def ask_all_parts() -> list[ConsolePart]:
    """Ask all parts now. This takes 10 seconds at most."""
    return [ConsolePart.of(part) for part in console().ask_now()]


@router.post(
    "/actions/{action}",
    status_code=202,
    openapi_extra=leaves("security.console_log_check", "security.console_backup_test"),
)
def start_console_action(action: ActionName) -> ConsoleJob:
    """Start a long action as a job. When it runs already, the answer is the one that runs."""
    return console().run(action)


class ConsoleSignedOut(ContractModel):
    count: int


@router.post("/sign-everybody-out", openapi_extra=leaves("security.console_everybody_signed_out"))
def sign_everybody_out() -> ConsoleSignedOut:
    """End all sessions but this one, for example after a stolen password."""
    return ConsoleSignedOut(count=console().sign_everybody_out())
