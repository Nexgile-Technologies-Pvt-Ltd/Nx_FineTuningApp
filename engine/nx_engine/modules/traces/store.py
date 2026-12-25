"""Writes traces, and only after the clean-up. Capture and import both end here (TRC-3)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.traces import AnswerState, ConsentBasis, LeftOut, Origin
from nx_engine.core.ids import new_id
from nx_engine.modules.traces.cleaning import CleanRequest, clean
from nx_engine.modules.traces.digests import Digests, Trail
from nx_engine.modules.traces.models import ConversationRow, LeftOutRow, TraceRow
from nx_engine.modules.traces.ports import Cleaner
from nx_engine.modules.traces.shape import Said, only_texts, to_row


@dataclass(frozen=True, slots=True, kw_only=True)
class Incoming:
    """One request with its answer that may be stored. Personal data is still in it, so it goes
    to ``prepare`` and nowhere else."""

    project_id: str
    agent_id: str
    origin: Origin
    external_id: str
    at: datetime
    said: Said
    state: AnswerState
    consent: ConsentBasis
    local_only: bool
    keep_until: datetime
    conversation_key: str | None = None
    """What the agent calls the conversation."""
    trace_key: str | None = None
    """What the other tool calls the trace. Several of them can be one conversation."""
    user_digest: str | None = None
    import_id: str | None = None
    task: str | None = None
    line_id: str | None = None
    version_id: str | None = None
    policy_version_id: str | None = None
    model: str | None = None
    error_code: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_ms: float | None = None


@dataclass(frozen=True, slots=True)
class Ready:
    """The same without personal data."""

    facts: Incoming = field(repr=False)
    """Only for what is no text."""
    clean: CleanRequest
    trail: Trail


_LABELS = ("task", "model", "error_code")


def prepare(cleaner: Cleaner, digests: Digests, incoming: Incoming) -> Ready:
    """Raises NotStoredError, CleaningFailedError and NotReadableError."""
    labels = [getattr(incoming, name) or "" for name in _LABELS]
    cleaned = clean(cleaner, incoming.project_id, incoming.said, labels)
    return Ready(incoming, cleaned, digests.trail(incoming.said))


def known(session: Session, origin: Origin, ids: Mapping[str, Collection[str]]) -> set[str]:
    """Those of these IDs that are stored already. ``ids`` are by project."""
    found: set[str] = set()
    for project_id, wanted in ids.items():
        found |= set(
            session.scalars(
                select(TraceRow.external_id).where(
                    TraceRow.project_id == project_id,
                    TraceRow.origin == origin,
                    TraceRow.external_id.in_(wanted),
                )
            )
        )
    return found


def write(session: Session, ready: Sequence[Ready], now: datetime) -> Counter[str]:
    """Stores them, each one once. The answer counts them by project."""
    ids: dict[str, set[str]] = {}
    for it in ready:
        ids.setdefault(it.facts.project_id, set()).add(it.facts.external_id)
    stored: Counter[str] = Counter()
    for origin in {it.facts.origin for it in ready}:
        there = known(session, origin, ids)
        for it in sorted((r for r in ready if r.facts.origin is origin), key=lambda r: r.facts.at):
            if it.facts.external_id in there:
                continue
            there.add(it.facts.external_id)
            _add(session, it, now)
            stored[it.facts.project_id] += 1
    return stored


def _add(session: Session, ready: Ready, now: datetime) -> None:
    facts, said = ready.facts, ready.clean.said
    task, model, error_code = (label or None for label in ready.clean.labels)
    session.add(
        TraceRow(
            id=new_id(),
            project_id=facts.project_id,
            agent_id=facts.agent_id,
            conversation_id=_conversation(session, ready).id,
            origin=facts.origin,
            external_id=facts.external_id,
            import_id=facts.import_id,
            at=facts.at,
            messages=[to_row(message) for message in said.messages],
            answer=to_row(said.answer) if said.answer is not None else None,
            tools=[dict(tool) for tool in said.tools],
            state=facts.state,
            is_text_only=only_texts(said),
            consent=facts.consent,
            local_only=facts.local_only,
            keep_until=facts.keep_until,
            user_digest=facts.user_digest,
            after_digest=ready.trail.after,
            task=task,
            line_id=facts.line_id,
            version_id=facts.version_id,
            policy_version_id=facts.policy_version_id,
            model=model,
            error_code=error_code,
            input_tokens=facts.input_tokens,
            output_tokens=facts.output_tokens,
            total_ms=facts.total_ms,
            redactions=dict(ready.clean.redactions),
            redaction_version=ready.clean.redaction_version,
            language_known=ready.clean.language_known,
            stored_at=now,
        )
    )
    session.flush()


def _conversation(session: Session, ready: Ready) -> ConversationRow:
    facts = ready.facts
    key = facts.conversation_key or facts.trace_key
    row: ConversationRow | None = None
    if key is not None:
        row = session.scalar(
            select(ConversationRow).where(
                ConversationRow.agent_id == facts.agent_id,
                ConversationRow.project_id == facts.project_id,
                ConversationRow.key == key,
            )
        )
    if row is None and facts.conversation_key is None:
        row = _by_trail(session, ready)
    if row is None:
        row = ConversationRow(
            id=new_id(),
            project_id=facts.project_id,
            agent_id=facts.agent_id,
            key=key or f"first/{facts.origin}/{facts.external_id}",
            first_at=facts.at,
            last_at=facts.at,
            requests=0,
        )
        session.add(row)
        session.flush()
    row.first_at, row.last_at = min(row.first_at, facts.at), max(row.last_at, facts.at)
    row.requests += 1
    return row


def _by_trail(session: Session, ready: Ready) -> ConversationRow | None:
    facts = ready.facts
    for digest in ready.trail.before:
        found = session.scalar(
            select(ConversationRow)
            .join(TraceRow, TraceRow.conversation_id == ConversationRow.id)
            .where(
                TraceRow.agent_id == facts.agent_id,
                TraceRow.project_id == facts.project_id,
                TraceRow.after_digest == digest,
                TraceRow.user_digest.is_(None)
                if facts.user_digest is None
                else TraceRow.user_digest == facts.user_digest,
                TraceRow.at <= facts.at,
            )
            .order_by(TraceRow.at.desc())
            .limit(1)
        )
        if found is not None:
            return found
    return None


@dataclass(frozen=True, slots=True)
class Refused:
    agent_id: str
    project_id: str
    day: date
    reason: LeftOut


def count_left_out(session: Session, refused: Mapping[Refused, int]) -> None:
    for it, count in refused.items():
        row = session.get(LeftOutRow, (it.project_id, it.agent_id, it.day.isoformat(), it.reason))
        if row is None:
            session.add(
                LeftOutRow(
                    project_id=it.project_id,
                    agent_id=it.agent_id,
                    day=it.day.isoformat(),
                    reason=it.reason,
                    count=count,
                )
            )
        else:
            row.count += count
    session.flush()


def by_project(refused: Iterable[tuple[Refused, int]]) -> dict[str, Counter[LeftOut]]:
    found: dict[str, Counter[LeftOut]] = {}
    for it, count in refused:
        found.setdefault(it.project_id, Counter())[it.reason] += count
    return found
