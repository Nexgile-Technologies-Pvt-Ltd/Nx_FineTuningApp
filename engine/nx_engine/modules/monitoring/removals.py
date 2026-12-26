"""Removals: a withdrawn document or a person leaves the documents, the datasets, the test cases and
the models (MON-9).

First the app searches and changes nothing. For a person it shows every spelling, and somebody
confirms the right ones. Then it shows the plan, and somebody decides for each model line: a new
version first, no version for a while, or the accepted risk with a reason and an end date. Only then
the work begins, see `removal_work.py`. At the end the app searches again, and the report says what
stayed, and until when.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from nx_engine.contracts.monitoring import AlertKind, RefreshState
from nx_engine.contracts.registry import Health, VersionStatus
from nx_engine.contracts.security import THE_APP, Actor, Audit, AuditCategory, Security
from nx_engine.contracts.training import Training
from nx_engine.core.ids import new_id
from nx_engine.modules.monitoring.alerts import Alerts, Problem
from nx_engine.modules.monitoring.eraser import Eraser
from nx_engine.modules.monitoring.errors import detail_of
from nx_engine.modules.monitoring.models import RemovalItemRow, RemovalRow
from nx_engine.modules.monitoring.names import MAX_NAMES, SpellingKind
from nx_engine.modules.monitoring.ports import LiveTraces, one_line
from nx_engine.modules.monitoring.refresh_data import documents_now
from nx_engine.modules.monitoring.removal_data import (
    IN_SERVICE,
    RemovalData,
    TouchedItem,
    TouchedKind,
)
from nx_engine.modules.monitoring.removal_report import REPORT, make_report
from nx_engine.modules.monitoring.removal_state import (
    ACTOR,
    APP_ERROR,
    ITEM,
    NOTE,
    OUT,
    SPELLING,
    LineChoice,
    LineDecision,
    NamedDocument,
    Removal,
    RemovalKind,
    RemovalLine,
    RemovalNotValidError,
    RemovalOutcome,
    RemovalState,
    RemovalStateError,
    RemovalSummary,
    SpellingsToConfirm,
    SuggestedSpelling,
    can_cancel,
    forget_names,
    go_on,
    has_rest,
    items_of,
    load,
    name_of,
    subject_of,
    tell,
    to_item,
    to_summary,
)
from nx_engine.modules.monitoring.removal_work import RemovalWork, Wait, WorkParts

_log = logging.getLogger(__name__)

TICK_SECONDS = 15.0
MOST_DAYS_OF_RISK = 366
"""Nobody can accept a risk for longer. After that somebody has to decide again (proposed)."""
_SURE = (SpellingKind.SAME, SpellingKind.ORDER, SpellingKind.SIMILAR, SpellingKind.MAIL)
_RELOAD = "Load the page again."
_WHY_NOT = {
    RemovalState.SEARCHING: "The app still searches.",
    RemovalState.TO_CONFIRM: "Somebody has to confirm the spellings first.",
    RemovalState.TO_DECIDE: "Nobody has decided about the plan yet.",
    RemovalState.WORKING: "The work has begun already.",
    RemovalState.ACCEPTED: "Somebody has accepted the risk already.",
    RemovalState.DONE: "This removal has ended.",
    RemovalState.CANCELLED: "This removal was cancelled.",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class RemovalParts(WorkParts):
    training: Training
    security: Security
    audit: Audit
    traces: LiveTraces
    as_the_app: Callable[[], AbstractContextManager[object]]


class Removals:
    def __init__(self, parts: RemovalParts, alerts: Alerts) -> None:
        self._parts = parts
        self._session = parts.session
        self._read = parts.read_session
        self._now = parts.clock
        self._alerts = alerts
        self._data = RemovalData(
            parts.data, parts.projects, parts.training, parts.audit, parts.security, parts.traces
        )
        self._eraser = Eraser(parts.security, parts.data.sources)
        self._work = RemovalWork(parts, self._data, self._eraser)
        self._lock = threading.RLock()
        self.wake: Callable[[], None] = lambda: None

    # Asking for one

    def start_documents(
        self,
        project_id: str,
        document_ids: Collection[str],
        *,
        title: str,
        request: str,
        with_copies: bool,
        actor: Actor,
    ) -> Removal:
        self._parts.projects.get(project_id)
        known = documents_now(self._parts.data.sources, list(dict.fromkeys(document_ids)))
        ids = [id for id, it in known.items() if it is not None and it.project_id == project_id]
        if not ids or len(ids) < len(known):
            raise RemovalNotValidError(
                "One of these documents is not in this project."
                if known
                else "No document was chosen.",
                next_step="Choose the documents again.",
            )
        if with_copies:
            ids += [it.id for it in self._data.copies_of(project_id, ids)]
        return self._start(
            project_id, RemovalKind.DOCUMENTS, title, request, actor, document_ids=ids
        )

    def start_person(
        self, project_id: str, names: Sequence[str], *, title: str, request: str, actor: Actor
    ) -> Removal:
        self._parts.projects.get(project_id)
        wanted = [" ".join(it.split()) for it in names if it.strip()]
        if not wanted or len(wanted) > MAX_NAMES or any(len(it) < 3 for it in wanted):
            raise RemovalNotValidError(
                f"The search needs 1 to {MAX_NAMES} names, each with at least 3 letters.",
                next_step="Write the first name and the family name.",
            )
        return self._start(project_id, RemovalKind.PERSON, title, request, actor, names=wanted)

    def _start(
        self,
        project_id: str,
        kind: RemovalKind,
        title: str,
        request: str,
        actor: Actor,
        *,
        document_ids: Sequence[str] = (),
        names: Sequence[str] = (),
    ) -> Removal:
        if not title.strip():
            raise RemovalNotValidError(
                "The removal has no title.", next_step="Write what you call it, such as a number."
            )
        with self._session() as session:
            row = RemovalRow(
                id=new_id(),
                project_id=project_id,
                kind=kind,
                title=title.strip(),
                request=request.strip(),
                asked_by=ACTOR.dump_python(actor, mode="json"),
                asked_at=self._now(),
                state=RemovalState.SEARCHING,
                names=list(names),
                suggested=[],
                spellings=[],
                document_ids=list(document_ids),
                kept_documents=[],
                notes=[],
                lines={},
            )
            session.add(row)
            session.flush()
            self._record(
                session,
                "monitoring.removal_started",
                row,
                {"kind": kind.value, "documents": len(document_ids), "names": len(names)},
                actor,
            )
        return self._changed(row)

    def _changed(self, row: RemovalRow) -> Removal:
        tell(self._parts.publish, row)
        self.wake()
        return self.get(row.id)

    # What a person decides

    def confirm(
        self,
        removal_id: str,
        spellings: Collection[str],
        document_ids: Collection[str],
        *,
        actor: Actor,
    ) -> Removal:
        """These spellings are the person, and these documents go. The others stay, for example
        because the name in them belongs to somebody else."""
        with self._lock, self._session() as session:
            row = self._need(session, removal_id, RemovalState.TO_CONFIRM)
            known = {it["text"]: it for it in row.suggested}
            chosen = [it for it in known if it in set(spellings)]
            is_first = row.began_at is None
            if not chosen and is_first:
                raise RemovalNotValidError(
                    "No spelling was chosen.",
                    next_step="Choose at least one, or cancel the removal.",
                )
            before = set[str]() if is_first else set(row.document_ids)
            there = {id for it in known.values() for id in it["documents"]} - before
            going = there & set(document_ids)
            kept = documents_now(self._parts.data.sources, sorted(there - going))
            row.document_ids = sorted(before | going)
            row.spellings = list(dict.fromkeys([*([] if is_first else row.spellings), *chosen]))
            row.kept_documents = [
                *([] if is_first else row.kept_documents),
                *({"id": id, "name": id if it is None else it.name} for id, it in kept.items()),
            ]
            row.state, row.suggested = RemovalState.SEARCHING, []
            go_on(row)
            self._record(
                session,
                "monitoring.removal_confirmed",
                row,
                {
                    "spellings": len(chosen),
                    "documents": len(going),
                    "documents_kept": len(kept),
                },
                actor,
            )
            self._end_alert(removal_id, "Somebody has confirmed the spellings.")
        return self._changed(row)

    def search_again(self, removal_id: str, *, actor: Actor) -> Removal:
        """Something may have changed since the plan was made."""
        with self._lock, self._session() as session:
            row = self._need(session, removal_id, RemovalState.TO_DECIDE)
            row.state = RemovalState.SEARCHING
            self._record(session, "monitoring.removal_searched_again", row, {}, actor)
        return self._changed(row)

    def decide(
        self,
        removal_id: str,
        decisions: Sequence[LineDecision],
        *,
        seen: datetime | None,
        reason: str,
        actor: Actor,
    ) -> Removal:
        """The plan is right, and the work begins. From here on data is deleted. `seen` says which
        search made the plan that the person looked at."""
        _need_reason(reason)
        removal = self.get(removal_id)
        chosen = {it.line_id: it for it in decisions}
        with self._lock, self._session() as session:
            row = self._need(session, removal_id, RemovalState.TO_DECIDE)
            if row.searched_at is None:
                raise RemovalStateError("The search failed.", next_step="Search again.")
            if seen != row.searched_at or removal.searched_at != row.searched_at:
                raise RemovalStateError(
                    "The app has searched again since you opened the plan.",
                    next_step="Load the page again, and look at the new plan.",
                )
            for line in removal.lines:
                self._check(line, chosen.get(line.line_id))
            row.lines = {
                it.line_id: _line(chosen[it.line_id], row.lines.get(it.line_id))
                for it in removal.lines
            }
            self._decided(row, reason, actor)
            row.state, row.began_at = RemovalState.WORKING, row.began_at or self._now()
            choices = [it["choice"] for it in row.lines.values()]
            self._record(
                session,
                "monitoring.removal_decided",
                row,
                {
                    "reason": one_line(reason),
                    "lines_replaced": choices.count(LineChoice.REPLACE),
                    "lines_taken_out": choices.count(LineChoice.TAKE_OUT),
                    "lines_kept": choices.count(LineChoice.KEEP),
                    "risk_until": None if row.risk_until is None else row.risk_until.isoformat(),
                },
                actor,
                category=AuditCategory.APPROVAL,
            )
            self._end_alert(removal_id, "Somebody has decided.")
        return self._changed(row)

    def choose_again(
        self, removal_id: str, decision: LineDecision, *, reason: str, actor: Actor
    ) -> Removal:
        """Another way for one model line, while the work waits for it."""
        _need_reason(reason)
        with self._lock:
            lines = {it.line_id: it for it in self.get(removal_id).lines}
            if decision.line_id not in lines:
                raise RemovalNotValidError(
                    "No version of this model line is affected any more.", next_step=_RELOAD
                )
            self._check(lines[decision.line_id], decision)
            with self._session() as session:
                row = self._need(session, removal_id, RemovalState.WORKING)
                row.lines = {**row.lines, decision.line_id: _line(decision, None)}
                self._decided(row, reason, actor)
                self._record(
                    session,
                    "monitoring.removal_line_decided",
                    row,
                    {
                        "line_id": decision.line_id,
                        "choice": decision.choice.value,
                        "reason": one_line(reason),
                        "risk_until": None
                        if row.risk_until is None
                        else row.risk_until.isoformat(),
                    },
                    actor,
                    category=AuditCategory.APPROVAL,
                )
                self._end_alert(removal_id, "Somebody has decided again.")
        return self._changed(row)

    def accept_risk(
        self, removal_id: str, *, until: datetime, reason: str, actor: Actor
    ) -> Removal:
        """Everything that is still there stays until this day."""
        _need_reason(reason)
        self._check_until(until)
        with self._lock, self._session() as session:
            row = self._need(session, removal_id, RemovalState.TO_DECIDE)
            row.lines = {}
            self._decided(row, reason, actor)
            row.risk_until = until
            for it in items_of(session, removal_id):
                if it.outcome == RemovalOutcome.OPEN:
                    it.outcome, it.at = RemovalOutcome.KEPT, self._now()
            self._record(
                session,
                "monitoring.removal_risk_accepted",
                row,
                {"reason": one_line(reason), "risk_until": until.isoformat()},
                actor,
                category=AuditCategory.APPROVAL,
            )
            session.flush()
            row.report = make_report(row, items_of(session, removal_id), self._eraser)
            row.state = RemovalState.ACCEPTED
            self._end_alert(removal_id, "Somebody accepted the risk.")
        return self._changed(row)

    def try_again(self, removal_id: str, *, actor: Actor) -> Removal:
        with self._lock, self._session() as session:
            row = self._need(session, removal_id, RemovalState.WORKING)
            for it in items_of(session, removal_id):
                if it.outcome == RemovalOutcome.LEFT:
                    it.outcome, it.left = RemovalOutcome.OPEN, []
            # A refresh that gave no new version is started again.
            row.lines = {
                id: {**it, "refresh_id": None}
                if it["refresh_id"] and self._has_failed(it["refresh_id"])
                else it
                for id, it in row.lines.items()
            }
            go_on(row)
            self._record(session, "monitoring.removal_tried_again", row, {}, actor)
        return self._changed(row)

    def end_with_rest(self, removal_id: str, *, reason: str, actor: Actor) -> Removal:
        """Something cannot be deleted, and somebody ends the removal all the same."""
        _need_reason(reason)
        with self._lock:
            with self._read() as session:
                self._need(session, removal_id, RemovalState.WORKING)
                items = items_of(session, removal_id)
            if not has_rest(items) or any(it.outcome == RemovalOutcome.OPEN for it in items):
                raise RemovalStateError(
                    "The app still works on this removal.",
                    next_step="Wait until only things are left that it cannot delete.",
                )
            self._work.forget_answers()
            with self._session() as session:
                row = self._need(session, removal_id, RemovalState.WORKING)
                self._finish(session, row, actor, reason.strip())
                self._end_alert(removal_id, "Somebody ended the removal.")
        return self._changed(row)

    def cancel(self, removal_id: str, *, reason: str, actor: Actor) -> Removal:
        with self._lock, self._session() as session:
            row = load(session, removal_id)
            if not can_cancel(row):
                raise RemovalStateError(
                    "Something was deleted already, or the removal has ended.",
                    next_step="Look at what it says now.",
                )
            go_on(row)
            forget_names(session, row)
            row.state, row.ended_at = RemovalState.CANCELLED, self._now()
            row.end_reason = f"{actor.name} cancelled it. {reason.strip()}".strip()
            self._record(
                session,
                "monitoring.removal_cancelled",
                row,
                {"reason": one_line(reason) or None},
                actor,
            )
            self._end_alert(removal_id, "Somebody cancelled the removal.")
        return self._changed(row)

    def _check(self, line: RemovalLine, decision: LineDecision | None) -> None:
        if decision is None:
            raise RemovalNotValidError(
                f"Nobody has decided about “{line.line_name}”.",
                next_step="Choose what happens to its versions.",
            )
        if decision.choice is LineChoice.REPLACE and not line.can_replace:
            raise RemovalNotValidError(
                f"No affected version of “{line.line_name}” is live, so there is nothing to replace.",
                next_step="Delete its versions now, or accept the risk.",
            )
        if decision.choice is LineChoice.KEEP:
            self._check_until(decision.until)

    def _check_until(self, until: datetime | None) -> None:
        now = self._now()
        if until is None or not now < until <= now + timedelta(days=MOST_DAYS_OF_RISK):
            raise RemovalNotValidError(
                "An accepted risk needs an end date in the future, at most one year from now.",
                next_step="Choose another day.",
            )

    def _decided(self, row: RemovalRow, reason: str, actor: Actor) -> None:
        row.decided_by = ACTOR.dump_python(actor, mode="json")
        row.decided_at, row.decision_reason = self._now(), reason.strip()
        dates = [datetime.fromisoformat(it["until"]) for it in row.lines.values() if it["until"]]
        row.risk_until = min(dates, default=None)
        go_on(row)

    def _has_failed(self, refresh_id: str) -> bool:
        state = self._parts.refreshes.get(refresh_id).state
        return state.has_ended and state not in (RefreshState.CANDIDATE, RefreshState.LIVE)

    # The clockwork

    def tick(self) -> None:
        now = self._now()
        is_due = or_(RemovalRow.next_at.is_(None), RemovalRow.next_at <= now)
        query = select(RemovalRow.id, RemovalRow.state).where(
            or_(
                RemovalRow.state == RemovalState.SEARCHING,
                (RemovalRow.state == RemovalState.WORKING) & is_due,
                (RemovalRow.state == RemovalState.ACCEPTED) & (RemovalRow.risk_until <= now),
            )
        )
        with self._read() as session:
            waiting = list(session.execute(query.order_by(RemovalRow.id)))
        do = {
            RemovalState.SEARCHING: self._search,
            RemovalState.WORKING: self._go_on,
            RemovalState.ACCEPTED: self._risk_is_over,
        }
        for id, state in waiting:
            # A search changes nothing until its end, so nobody has to wait for it.
            lock = nullcontext() if state == RemovalState.SEARCHING else self._lock
            with lock, self._parts.as_the_app():
                do[RemovalState(state)](id)

    def look_again(self, _events: object = None) -> None:
        """A version went live, or a refresh ended. A removal may wait for just that."""
        waits = (RemovalRow.state == RemovalState.WORKING) & RemovalRow.next_at.is_not(None)
        with self._read() as session:
            if session.scalar(select(RemovalRow.id).where(waits).limit(1)) is None:
                return
        with self._session() as session:
            for row in session.scalars(select(RemovalRow).where(waits)):
                row.next_at = None
        self.wake()

    def _search(self, removal_id: str) -> None:
        with self._read() as session:
            row = load(session, removal_id)
        try:
            if row.kind == RemovalKind.PERSON and not row.spellings:
                self._look_for_person(row)
            else:
                self._make_plan(row)
        except Exception as error:
            detail = detail_of(error)
            if detail is None:
                _log.exception("The search of the removal %s failed", removal_id)
            with self._session() as session:
                row = load(session, removal_id)
                if row.state != RemovalState.SEARCHING:
                    return
                row.state, row.searched_at = RemovalState.TO_DECIDE, None
                row.waits_for = f"The search failed. {detail or APP_ERROR}"
                row.next_step = "Search again."
            tell(self._parts.publish, row)

    def _look_for_person(self, row: RemovalRow) -> None:
        found = self._data.look_for(row.project_id, row.names).spellings()
        if not found:
            self._work.forget_answers()  # The name can still be in one of them.
        with self._session() as session:
            row = load(session, row.id)
            if row.state != RemovalState.SEARCHING:
                return
            go_on(row)
            row.searched_at = self._now()
            if found:
                row.suggested = [SPELLING.dump_python(it, mode="json") for it in found]
                row.state = RemovalState.TO_CONFIRM
            else:
                notes = self._work.not_searched()
                row.notes = [NOTE.dump_python(it, mode="json") for it in notes]
                self._finish(
                    session, row, THE_APP, "The app found these names nowhere in the project."
                )
        tell(self._parts.publish, row)

    def _make_plan(self, row: RemovalRow) -> None:
        found = self._data.find(subject_of(row))
        with self._session() as session:
            row = load(session, row.id)
            if row.state != RemovalState.SEARCHING:
                return
            if row.began_at is None:  # later on, what was found once stays in the list
                session.execute(delete(RemovalItemRow).where(RemovalItemRow.removal_id == row.id))
            self._work.add_items(session, row, found)
            row.notes = [NOTE.dump_python(it, mode="json") for it in found.notes]
            row.searched_at, row.state = self._now(), RemovalState.TO_DECIDE
            go_on(row)
        tell(self._parts.publish, row)

    def _go_on(self, removal_id: str) -> None:
        wait = self._work.go_on(removal_id)
        with self._session() as session:
            row = load(session, removal_id)
            if wait is None:
                if row.state != RemovalState.WORKING:
                    return
                self._finish(session, row, THE_APP, None)
                self._end_alert(removal_id, "The removal has ended.")
            else:
                row.state = wait.state
                is_new = row.waits_for != wait.text
                row.waits_for, row.next_step = wait.text, wait.next_step
                row.screen_path = wait.path
                row.next_at = None if wait.at_once else self._now() + wait.again_in
                if is_new:  # all at once, because it is said only the first time
                    self._say(row, wait)
        if wait is None or is_new:
            tell(self._parts.publish, row)
        if wait is not None and wait.at_once:
            self.wake()

    def _say(self, row: RemovalRow, wait: Wait) -> None:
        if wait.needs_somebody:
            self._alert(row, wait.text, wait.next_step)
        else:
            self._end_alert(row.id, "It goes on by itself.")

    def _risk_is_over(self, removal_id: str) -> None:
        text = "The day until which somebody accepted the risk has passed."
        with self._session() as session:
            row = load(session, removal_id)
            for it in items_of(session, removal_id):
                if it.outcome == RemovalOutcome.KEPT:
                    it.outcome = RemovalOutcome.OPEN
            row.state, row.ended_at, row.risk_until = RemovalState.TO_DECIDE, None, None
            row.lines = {}
            row.waits_for, row.next_step = text, "Decide again what happens."
            self._record(session, "monitoring.removal_risk_ended", row, {}, THE_APP)
            self._alert(row, text, "Decide again what happens.")
        tell(self._parts.publish, row)

    def _finish(self, session: Session, row: RemovalRow, actor: Actor, reason: str | None) -> None:
        keeps = any(it.outcome == RemovalOutcome.KEPT for it in items_of(session, row.id))
        go_on(row)
        if not keeps:
            forget_names(session, row)
        row.report = report = make_report(row, items_of(session, row.id), self._eraser)
        row.state = RemovalState.ACCEPTED if keeps else RemovalState.DONE
        row.ended_at, row.end_reason = self._now(), reason
        self._record(
            session,
            "monitoring.removal_ended",
            row,
            {
                "deleted": report["deleted"],
                "is_clean": report["is_clean"],
                "with_risk": keeps,
                "reason": one_line(reason) if reason else None,
            },
            actor,
        )

    # What the screens show

    def list_all(self, project_id: str | None = None) -> list[RemovalSummary]:
        """The newest first."""
        query = select(RemovalRow).order_by(RemovalRow.asked_at.desc(), RemovalRow.id.desc())
        if project_id is not None:
            query = query.where(RemovalRow.project_id == project_id)
        with self._read() as session:
            return [to_summary(row) for row in session.scalars(query)]

    def get(self, removal_id: str) -> Removal:
        with self._read() as session:
            row = load(session, removal_id)
            items = items_of(session, removal_id)
        return Removal(
            about=to_summary(row),
            request=row.request,
            items=tuple(to_item(it) for it in items),
            lines=tuple(self._lines(row, items)),
            notes=tuple(NOTE.validate_python(it) for it in row.notes),
            searched_at=row.searched_at,
            decided_by=name_of(row.decided_by),
            decided_at=row.decided_at,
            decision_reason=row.decision_reason,
            screen_path=row.screen_path,
            can_cancel=can_cancel(row),
            has_rest=row.state == RemovalState.WORKING and has_rest(items),
            end_reason=row.end_reason,
            report=None if row.report is None else REPORT.validate_python(row.report),
        )

    def spellings(self, removal_id: str) -> SpellingsToConfirm:
        """Every way in which the name is written, with a piece of the text around it."""
        with self._read() as session:
            row = load(session, removal_id)
        suggested = [SPELLING.validate_python(it) for it in row.suggested]
        known = {*(it["id"] for it in row.kept_documents)}
        known |= set(row.document_ids) if row.began_at is not None else set()
        ids = dict.fromkeys(id for it in suggested for id in it.documents if id not in known)
        named = documents_now(self._parts.data.sources, list(ids))
        return SpellingsToConfirm(
            suggested=tuple(
                SuggestedSpelling(spelling=it, is_likely=it.kind in _SURE) for it in suggested
            ),
            documents=tuple(
                NamedDocument(id=it.id, name=it.name, folder=it.folder)
                for it in named.values()
                if it is not None
            ),
        )

    def _lines(self, row: RemovalRow, items: Sequence[RemovalItemRow]) -> Iterator[RemovalLine]:
        own: dict[str, list[TouchedItem]] = {}
        for it in items:
            if it.kind == TouchedKind.VERSION and it.outcome in (
                RemovalOutcome.OPEN,
                RemovalOutcome.KEPT,
            ):
                own.setdefault(it.line_id or "", []).append(ITEM.validate_python(it.found))
        registry = self._parts.data.registry
        for line_id, versions in own.items():
            decision = row.lines.get(line_id) or {"choice": None, "until": None, "refresh_id": None}
            until, choice = decision["until"], decision["choice"]
            now = {it.id: registry.get(it.id) for it in versions}
            live = registry.live(line_id)
            yield RemovalLine(
                line_id=line_id,
                line_name=self._parts.projects.get_line(line_id).name,
                versions=len(versions),
                in_service=tuple(
                    it.name
                    for it in now.values()
                    if it.status in IN_SERVICE and it.health is not Health.DELETED
                ),
                can_replace=live is not None
                and live.id in now
                and live.status is VersionStatus.LIVE,
                choice=None if choice is None else LineChoice(choice),
                until=None if until is None else datetime.fromisoformat(until),
                refresh_id=decision["refresh_id"],
            )

    # What `projects` says before it deletes a line or a project

    def forget_line(self, session: Session, line_id: str) -> None:
        """The model line was deleted with all its versions, so nothing is open there any more."""
        query = select(RemovalItemRow).where(RemovalItemRow.line_id == line_id)
        for it in session.scalars(query):
            if it.kind != TouchedKind.DATASET and it.outcome not in (*OUT, RemovalOutcome.NOTED):
                it.outcome, it.detail, it.left = RemovalOutcome.GONE, None, []
        for row in session.scalars(select(RemovalRow)):
            if line_id in row.lines:
                row.lines = {id: it for id, it in row.lines.items() if id != line_id}

    def delete_project(self, project_id: str) -> None:
        with self._session() as session:
            for table in (RemovalItemRow, RemovalRow):
                session.execute(delete(table).where(table.project_id == project_id))
            self._parts.audit.record(
                "monitoring.project_deleted",
                "project",
                project_id,
                {},
                actor=THE_APP,
                session=session,
            )

    # Small pieces

    @staticmethod
    def _need(session: Session, removal_id: str, state: RemovalState) -> RemovalRow:
        row = load(session, removal_id)
        if row.state != state:
            raise RemovalStateError(_WHY_NOT[RemovalState(row.state)], next_step=_RELOAD)
        return row

    def _alert(self, row: RemovalRow, text: str, next_step: str) -> None:
        lines = self._parts.projects.list_lines(row.project_id, include_archived=True)
        self._alerts.raise_alert(
            Problem(
                kind=AlertKind.REMOVAL_WAITS,
                title="A removal waits for somebody",  # the log keeps this, so not its own title
                detail=f"“{row.title}”: {text}",
                next_step=next_step,
                line_id=next(iter(row.lines), lines[0].id if lines else None),
                removal_id=row.id,
            )
        )

    def _end_alert(self, removal_id: str, reason: str) -> None:
        subject = Problem(
            kind=AlertKind.REMOVAL_WAITS, title="", detail="", next_step="", removal_id=removal_id
        ).subject
        self._alerts.end(subject, [AlertKind.REMOVAL_WAITS], reason)

    def _record(
        self,
        session: Session,
        action: str,
        row: RemovalRow,
        details: Mapping[str, str | int | bool | None],
        actor: Actor,
        *,
        category: AuditCategory = AuditCategory.CHANGE,
    ) -> None:
        """Never with a name or the title, because the log outlives the removal."""
        self._parts.audit.record(
            action,
            "removal",
            row.id,
            dict(details),
            category=category,
            project_id=row.project_id,
            actor=actor,
            session=session,
        )


def _need_reason(reason: str) -> None:
    if not reason.strip():
        raise RemovalNotValidError("This needs a reason.", next_step="Write why you decide it so.")


def _line(decision: LineDecision, before: Mapping[str, Any] | None) -> dict[str, Any]:
    """The refresh of an earlier decision goes on when the choice is the same."""
    is_same = before is not None and before["choice"] == decision.choice
    until = decision.until if decision.choice is LineChoice.KEEP else None
    return {
        "choice": decision.choice.value,
        "until": None if until is None else until.isoformat(),
        "refresh_id": before["refresh_id"] if before is not None and is_same else None,
    }
