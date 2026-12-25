"""Everything the gateway has to know, put together from the workspace."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from nx_gateway.decide import Book
from nx_gateway.settings import (
    Agent,
    Budgets,
    Bundle,
    Key,
    Listen,
    Move,
    Policy,
    Settings,
    Shadow,
    SpeaksFor,
    Target,
)
from pydantic import SecretStr

from nx_engine.modules.router.agents import tasks_of
from nx_engine.modules.router.copies import Capture
from nx_engine.modules.router.models import AgentRow, KeyRow
from nx_engine.modules.router.policy import RoutingFallback
from nx_engine.modules.router.targets import Resolved


@dataclass(frozen=True, slots=True)
class Snapshot:
    bundle: Bundle
    book: Book = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "book", Book(self.bundle.settings))

    def gets_requests(self, target_id: str) -> bool:
        """Only models that a request can reach are in the settings at all."""
        target = self.book.targets.get(target_id)
        return target is not None and target.refusal is None


def put_together(
    *,
    listen: Listen,
    agents: Sequence[AgentRow],
    keys: Sequence[KeyRow],
    models: Mapping[str, Resolved],
    policy: Policy,
    fallback: RoutingFallback,
    moves: Sequence[Move] = (),
    shadows: Sequence[Shadow] = (),
    budgets: Budgets | None,
    expected_passages: frozenset[str] = frozenset(),
    capture: Mapping[str, Capture] | None = None,
) -> Snapshot:
    """``models`` holds each model that an agent or the policy names, under that name."""
    targets: dict[str, Target] = {m.target.id: m.target for m in models.values()}
    secrets: dict[str, SecretStr] = {
        m.target.secret: m.secret
        for m in models.values()
        if m.target.secret is not None and m.secret is not None
    }
    settings = Settings(
        listen=listen,
        timeouts=fallback.timeouts(),
        fallback=fallback.for_gateway(),
        targets=tuple(targets.values()),
        agents=tuple(
            Agent(
                id=row.id,
                slug=row.slug,
                name=row.name,
                project_id=row.project_id,
                target_id=models[row.model].target.id if row.model is not None else None,
                data_class=row.data_class,
                region=row.region,
                user_group=row.user_group,
                speaks_for=SpeaksFor(row.speaks_for) if row.speaks_for is not None else None,
                capture=(capture or {}).get(row.id),
            )
            for row in agents
        ),
        keys=tuple(
            Key(
                id=row.id,
                agent_id=row.agent_id,
                digest=row.digest,
                expires_at=row.expires_at,
                is_test=row.is_test,
                tasks=tasks_of(row),
                requests_per_minute=row.requests_per_minute,
                tokens_per_minute=row.tokens_per_minute,
                expensive_per_hour=row.expensive_per_hour,
                replaces=row.replaces,
            )
            for row in keys
        ),
        policy=policy,
        moves=tuple(moves),
        shadows=tuple(shadows),
        budgets=budgets,
        expected_passages=expected_passages,
    )
    return Snapshot(Bundle(settings=settings, secrets=secrets))
