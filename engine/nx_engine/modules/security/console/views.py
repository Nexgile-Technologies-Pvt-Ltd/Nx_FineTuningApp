"""What the routes and the command of the console give: states, numbers and times, and no content."""

from __future__ import annotations

from typing import Literal, Self

from nx_engine.contracts.security import AuditResult
from nx_engine.core.types import BigInt, ContractModel, UtcDatetime
from nx_engine.modules.security.console.capacity import Capacity
from nx_engine.modules.security.console.watch import Part, PartState


class ConsoleProblem(ContractModel):
    at: UtcDatetime
    says: str
    next_step: str | None


class ConsolePart(ContractModel):
    """How one part of the app is. Without an answer yet, `state` and `says` are empty."""

    id: str
    title: str
    state: PartState | None
    says: str | None
    next_step: str | None
    answered_at: UtcDatetime | None
    """When it answered last. A part that does not answer now has an older time here."""
    last_problem: ConsoleProblem | None

    @classmethod
    def of(cls, part: Part) -> Self:
        answer, problem = part.answer, part.last_problem
        return cls(
            id=part.check.id,
            title=part.check.title,
            state=answer.state if answer else None,
            says=answer.says if answer else None,
            next_step=answer.next_step if answer else None,
            answered_at=part.at,
            last_problem=ConsoleProblem(
                at=problem.at, says=problem.says, next_step=problem.next_step
            )
            if problem
            else None,
        )


class ConsoleGpu(ContractModel):
    name: str
    total_bytes: BigInt | None
    used_bytes: BigInt | None
    free_bytes: BigInt | None


class ConsoleCapacity(ContractModel):
    """GPU memory, and what uses it. The numbers are from `measured_at`."""

    measured_at: UtcDatetime
    gpus: list[ConsoleGpu]
    runs_at_work: int | None
    runs_waiting: int | None
    model_servers: int | None

    @classmethod
    def of(cls, found: Capacity) -> Self:
        return cls(
            measured_at=found.at,
            gpus=[
                ConsoleGpu(
                    name=gpu.name,
                    total_bytes=gpu.total_bytes,
                    used_bytes=gpu.used_bytes,
                    free_bytes=gpu.free_bytes,
                )
                for gpu in found.gpus
            ],
            runs_at_work=found.runs_at_work,
            runs_waiting=found.runs_waiting,
            model_servers=found.model_servers,
        )


class ConsoleBackups(ContractModel):
    count: int | None
    """None: on a team server only the storage knows it, and the console does not wait for it."""
    last_at: UtcDatetime | None
    last_size_bytes: BigInt | None
    tested_at: UtcDatetime | None
    test_was_good: bool | None
    says: str
    next_step: str | None


ActionName = Literal["check_log", "test_backup"]


class ConsoleJob(ContractModel):
    """An action that takes long. It may be the one of another admin."""

    action: ActionName
    job_id: str
    started_at: UtcDatetime
    started_by: str


class ConsoleEntry(ContractModel):
    """What an admin did here."""

    at: UtcDatetime
    by: str
    action: str
    result: AuditResult


class ConsoleState(ContractModel):
    """What the engine writes down after each round, also for the command."""

    now: UtcDatetime
    """The clock of the engine. The ages of all other times count from here."""
    ask_every_seconds: int
    version: str
    is_server: bool
    people_sign_in: bool
    started_at: UtcDatetime
    parts: list[ConsolePart]
    capacity: ConsoleCapacity | None
    """Null until the first answer."""
    backups: ConsoleBackups | None
    """Null when the workspace is not open."""


class ConsoleView(ConsoleState):
    running: list[ConsoleJob]
    latest: list[ConsoleEntry]
