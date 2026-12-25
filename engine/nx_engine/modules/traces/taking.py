"""Takes the requests from the gateway, and stores those that may be stored."""

from __future__ import annotations

import threading
from collections import Counter
from datetime import datetime, timedelta

from nx_engine.contracts.security import THE_APP
from nx_engine.contracts.traces import (
    TOPIC_TRACES_STORED,
    AnswerState,
    CapturedRequest,
    ConsentBasis,
    ConsentSign,
    Delivery,
    LeftOut,
    Origin,
    Withdrawal,
)
from nx_engine.modules.traces.capture import Capture
from nx_engine.modules.traces.cleaning import CleaningFailedError, NotStoredError
from nx_engine.modules.traces.digests import Digests
from nx_engine.modules.traces.forgetting import Forgetting
from nx_engine.modules.traces.models import CaptureRow
from nx_engine.modules.traces.ports import Ports
from nx_engine.modules.traces.shape import NotReadableError, Said, from_openai
from nx_engine.modules.traces.store import (
    Incoming,
    Ready,
    Refused,
    by_project,
    count_left_out,
    known,
    prepare,
    write,
)

#: What the gateway calls a conversation is a digest already.
FROM_GATEWAY = "gateway/"


def conversation_key(digest: str | None) -> str | None:
    return f"{FROM_GATEWAY}{digest}" if digest else None


class Taker:
    def __init__(
        self, ports: Ports, capture: Capture, digests: Digests, forgetting: Forgetting
    ) -> None:
        self._ports = ports
        self._capture = capture
        self._digests = digests
        self._forgetting = forgetting
        self._lock = threading.Lock()

    def take(self, delivery: Delivery) -> None:
        with self._lock:
            withdrawals = [*delivery.withdrawals, *_withdrawals_in(delivery)]
            for withdrawal in withdrawals:
                self._forgetting.withdraw(withdrawal)
            now = self._ports.now()
            refused: Counter[Refused] = Counter()
            for it in delivery.not_given:
                refused[Refused(it.agent_id, it.project_id, it.at.date(), it.reason)] += it.count
            ready = self._clean(delivery, withdrawals, refused, now)
            if not ready and not refused:
                return
            with self._ports.session() as session:
                stored = write(session, ready, now)
                count_left_out(session, refused)
                reasons = by_project(refused.items())
                for project_id in sorted(stored.keys() | reasons.keys()):
                    why = reasons.get(project_id, Counter[LeftOut]())
                    details = {f"{reason}_count": count for reason, count in why.items()}
                    self._ports.security.audit.record(
                        "traces.stored",
                        "project",
                        project_id,
                        {"stored_count": stored[project_id], **details},
                        project_id=project_id,
                        actor=THE_APP,
                        session=session,
                    )
        for project_id, count in stored.items():
            self._ports.publish(TOPIC_TRACES_STORED, {"project_id": project_id, "count": count})

    def _clean(
        self,
        delivery: Delivery,
        withdrawals: list[Withdrawal],
        refused: Counter[Refused],
        now: datetime,
    ) -> list[Ready]:
        rows = self._capture.rows()
        there = self._stored_before(delivery)
        ready: list[Ready] = []
        for request in delivery.requests:
            if request.id in there:
                continue
            there.add(request.id)
            reason = _why_not(request, rows.get(request.agent_id), withdrawals)
            if reason is None:
                try:
                    incoming = _incoming(request, rows[request.agent_id], now)
                    ready.append(self._prepare(incoming))
                except NotStoredError as error:
                    reason = error.reason
                except NotReadableError:
                    reason = LeftOut.NOT_READABLE
            if reason is not None:
                day = request.at.date()
                refused[Refused(request.agent_id, request.project_id, day, reason)] += 1
        return ready

    def _prepare(self, incoming: Incoming) -> Ready:
        if self._capture.problem() is not None:
            raise NotStoredError(LeftOut.CLEANING_FAILED)
        try:
            return prepare(self._ports.cleaner, self._digests, incoming)
        except CleaningFailedError:
            if not self._capture.cleaning_works(incoming.project_id):
                self._capture.stop(incoming.project_id)
            raise NotStoredError(LeftOut.CLEANING_FAILED) from None

    def _stored_before(self, delivery: Delivery) -> set[str]:
        ids: dict[str, set[str]] = {}
        for request in delivery.requests:
            ids.setdefault(request.project_id, set()).add(request.id)
        with self._ports.read_session() as session:
            return known(session, Origin.GATEWAY, ids)


def _withdrawals_in(delivery: Delivery) -> list[Withdrawal]:
    return [
        Withdrawal(
            agent_id=request.agent_id,
            project_id=request.project_id,
            user_digest=request.user_digest,
            conversation_digest=request.conversation_digest,
        )
        for request in delivery.requests
        if request.consent is ConsentSign.WITHDRAWN
    ]


def _why_not(
    request: CapturedRequest, row: CaptureRow | None, withdrawals: list[Withdrawal]
) -> LeftOut | None:
    if (
        row is None
        or not row.is_on
        or request.consent in {ConsentSign.NO, ConsentSign.WITHDRAWN}
        or (row.needs_yes and request.consent is not ConsentSign.YES)
    ):
        return LeftOut.NO_CONSENT
    # The order within one delivery is not known, so the "no" counts for all of it.
    taken_back = any(
        withdrawal.agent_id == request.agent_id
        and (
            (withdrawal.user_digest and withdrawal.user_digest == request.user_digest)
            or (
                withdrawal.conversation_digest
                and withdrawal.conversation_digest == request.conversation_digest
            )
        )
        for withdrawal in withdrawals
    )
    return LeftOut.NO_CONSENT if taken_back else None


def _incoming(request: CapturedRequest, row: CaptureRow, now: datetime) -> Incoming:
    keep_days = min(row.keep_days, request.keep_days if request.keep_days is not None else 10**6)
    keep_until = request.at + timedelta(days=keep_days)
    if keep_until <= now:
        raise NotStoredError(LeftOut.TIME_IS_OVER)
    said = from_openai(request.request, request.answer)
    says_yes = request.consent is ConsentSign.YES
    return Incoming(
        project_id=request.project_id,
        agent_id=request.agent_id,
        origin=Origin.GATEWAY,
        external_id=request.id,
        at=request.at,
        said=said,
        state=_state(request, said),
        consent=ConsentBasis.REQUEST if says_yes else ConsentBasis.AGENT,
        local_only=row.local_only,
        keep_until=keep_until,
        conversation_key=conversation_key(request.conversation_digest),
        **{name: getattr(request, name) for name in _AS_THEY_ARE},
    )


_AS_THEY_ARE = (
    "user_digest",
    "task",
    "line_id",
    "version_id",
    "policy_version_id",
    "model",
    "error_code",
    "input_tokens",
    "output_tokens",
    "total_ms",
)


def _state(request: CapturedRequest, said: Said) -> AnswerState:
    if said.answer is None or not said.answer.parts:
        return AnswerState.FAILED
    # "length" means that the answer reached the longest length it may have.
    if not request.is_whole or request.finish_reason == "length":
        return AnswerState.CUT_OFF
    return AnswerState.COMPLETE
