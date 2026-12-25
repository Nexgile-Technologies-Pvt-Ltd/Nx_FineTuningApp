"""Collects what needs a person, and sends it. One thread of its own does both, so no work ever waits for it.

    an event  ->  a happening, once  ->  a delivery for each address  ->  one message for all that waits  ->  sent

Each arrow is saved before the next one starts. After a crash, the events since the last saved one are looked at
again, and the keys of the happenings and deliveries make sure that nobody hears of something twice. A message
that was on its way during a crash is not sent again by itself, because nobody knows whether it arrived.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from enum import StrEnum

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.projects import ProjectsError
from nx_engine.contracts.security import THE_APP, AuditResult, Security, SecurityError
from nx_engine.core import db, events
from nx_engine.core.errors import AppError
from nx_engine.core.events import Event
from nx_engine.core.ids import new_id
from nx_engine.core.types import Page, PageRequest, utc_now
from nx_engine.modules.projects.messages import collect
from nx_engine.modules.projects.messages.content import Content, Line, compose
from nx_engine.modules.projects.messages.people import People
from nx_engine.modules.projects.messages.senders import (
    ChannelKind,
    NobodyThereError,
    SendError,
    SetupError,
    UnclearError,
    send,
)
from nx_engine.modules.projects.messages.settings import (
    CHANGED,
    MessageSettings,
    SettingsError,
    works_again,
)
from nx_engine.modules.projects.messages.timing import (
    BETWEEN,
    GATHER,
    GIVE_UP_AFTER,
    When,
    due,
    wait_after,
)
from nx_engine.modules.projects.messages.what import About, Happening
from nx_engine.modules.projects.models import (
    ChannelRow,
    DeliveryRow,
    HappeningRow,
    HeardRow,
    LineRow,
    MessageRow,
    ProjectRow,
    RuleRow,
)

log = logging.getLogger(__name__)

LOOK_EVERY = 5.0
"""Seconds between two looks at what is due. An event wakes it at once."""
KEEP_FOR = timedelta(days=90)
"""So long the list of messages goes back (proposed)."""
SAVE_HEARD_EVERY = timedelta(minutes=10)
_NOT_NEEDED = "not needed any more"
_LEFT = "the person is not in the project any more"


class MessageState(StrEnum):
    WAITING = "waiting"
    """It goes out as soon as the channel works."""
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    """The app does not try it any more."""
    UNCLEAR = "unclear"
    """Nobody knows whether it arrived."""
    ENDED = "ended"
    """It did not go out, because the person left or the rule ended."""


NOT_DELIVERED = (MessageState.WAITING, MessageState.FAILED, MessageState.UNCLEAR)


class MessageNotFoundError(ProjectsError):
    code = "projects.message_not_found"
    next_step = "Load the list again."


class MessageStateError(ProjectsError):
    code = "projects.message_state"
    status = 409
    next_step = "Load the list again."


@dataclass(frozen=True, slots=True)
class _Due:
    """What waits for one address."""

    address: str
    person: str
    time_zone: str
    items: Sequence[tuple[DeliveryRow, HappeningRow, RuleRow]]


class Post:
    def __init__(
        self,
        settings: MessageSettings,
        security: Callable[[], Security],
        people: People,
        *,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._settings = settings
        self._security = security
        self._people = people
        self._now = now
        self._heard: deque[Event] = deque()
        self._older_event: int | None = None
        self._saved_at: datetime | None = None
        self._closed = False
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name="messages", daemon=True)
        self._stop_listening: Callable[[], None] = lambda: None
        self._one_at_a_time = threading.Lock()

    # --- The thread ----------------------------------------------------------------------------

    def start(self) -> None:
        self._stop_listening = events.subscribe(collect.TOPICS, self.hear)
        self._thread.start()

    def close(self) -> None:
        self._stop_listening()
        self._closed = True
        self._wake.set()
        if self._thread.is_alive():
            # At most one message is under way, and its time is limited.
            self._thread.join(5.0)

    def hear(self, heard: Sequence[Event]) -> None:
        """Called from the thread of the events, so it only takes them."""
        wanted = [one for one in heard if one.topic != collect.JOBS or _failed(one)]
        if wanted:
            self._heard.extend(wanted)
            self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    def _run(self) -> None:
        try:
            self.catch_up()
        except Exception as error:
            log.warning("The missed events were not read for messages (%s)", type(error).__name__)
        while not self._closed:
            self._wake.clear()
            try:
                self.look()
            except Exception as error:
                # The disk can be full, or the log cannot be written. Then it is tried again later.
                log.warning("Messages could not be sent now (%s)", type(error).__name__)
            self._wake.wait(LOOK_EVERY)

    def look(self) -> None:
        """One turn: take in what was heard, then send what is due."""
        with self._one_at_a_time:
            self._take_in()
            self._send_due()

    # --- From events to deliveries -------------------------------------------------------------

    def catch_up(self) -> None:
        """What happened while the app was closed, and what was on its way when it closed."""
        with db.session() as session:
            for row in session.scalars(
                select(MessageRow).where(MessageRow.state == MessageState.SENDING)
            ):
                channel = session.get_one(ChannelRow, row.channel_id)
                if channel.kind == ChannelKind.WEBHOOK:
                    # The receiver sees the same ID again, and can tell that it knows the message.
                    row.state = MessageState.WAITING
                    continue
                row.state, row.ended_at = MessageState.UNCLEAR, self._now()
                row.error = "The app stopped while it sent this message."
                row.next_step = "Look there. If it did not arrive, send it again here."
            heard = session.get(HeardRow, 1)
            has_rules = session.scalar(select(RuleRow.id).limit(1)) is not None
        if heard is None or not has_rules:
            return
        found = events.hub().since(heard.event_id, collect.TOPICS)
        if found is None:
            self._add([*collect.missed(heard.at)], None)
        else:
            self.hear(found)

    def _take_in(self) -> None:
        newest = events.hub().newest
        heard = [self._heard.popleft() for _ in range(len(self._heard))]
        try:
            found = [one for event in heard if (one := collect.from_event(event))]
            last = max((event.id for event in heard), default=None)
            now = self._now()
            is_time = self._saved_at is None or now - self._saved_at >= SAVE_HEARD_EVERY
            if last is None and is_time:
                # Nothing up to the newest event of the turn before is still on its way to `hear`.
                last = self._older_event
            if found or last is not None:
                self._add(found, last)
                self._saved_at = now
        except Exception:
            self._heard.extendleft(reversed(heard))
            raise
        self._older_event = newest

    def _add(self, found: Sequence[Happening], last_event: int | None) -> None:
        with db.session() as session:
            rules = list(session.scalars(select(RuleRow).where(RuleRow.is_on)))
            for one in found:
                self._add_one(session, one, rules)
            if last_event is not None:
                heard = session.get(HeardRow, 1)
                if heard is None:
                    session.add(HeardRow(id=1, event_id=last_event, at=self._now()))
                else:
                    heard.event_id = max(heard.event_id, last_event)
                    heard.at = self._now()

    def _add_one(self, session: Session, one: Happening, rules: Sequence[RuleRow]) -> None:
        project = session.get(ProjectRow, one.project_id) if one.project_id else None
        if one.project_id and (project is None or project.is_sample):
            return  # It is gone, or it is the practice project, where nothing is real.
        line = session.get(LineRow, one.line_id) if one.line_id else None
        wanted: dict[tuple[str, str], tuple[datetime, RuleRow]] = {}
        for rule in rules:
            covers = rule.project_id is None or rule.project_id == one.project_id
            # A new rule does not send what is older than itself.
            if one.about not in rule.about or not covers or one.at < rule.created_at:
                continue
            at = due(one.at, _when(rule))
            place = (rule.channel_id, rule.address)
            if place not in wanted or at < wanted[place][0]:
                wanted[place] = (at, rule)
        if not wanted:
            return
        row_id = session.scalar(select(HappeningRow.id).where(HappeningRow.key == one.key))
        if row_id is None:
            row_id = new_id()
            session.add(
                HappeningRow(
                    id=row_id,
                    key=one.key,
                    about=one.about.value,
                    title=one.title,
                    reason=one.reason,
                    path=one.path,
                    project_id=one.project_id,
                    line_id=line.id if line else None,
                    at=one.at,
                )
            )
            session.flush()
        known = {
            (row.channel_id, row.address)
            for row in session.scalars(
                select(DeliveryRow).where(DeliveryRow.happening_id == row_id)
            )
        }
        for (channel_id, address), (at, rule) in wanted.items():
            if (channel_id, address) not in known:
                session.add(
                    DeliveryRow(
                        id=new_id(),
                        happening_id=row_id,
                        channel_id=channel_id,
                        rule_id=rule.id,
                        address=address,
                        due_at=at,
                    )
                )

    # --- From deliveries to messages -----------------------------------------------------------

    def _send_due(self) -> None:
        now = self._now()
        for channel in self._settings.channels():
            if self._closed:
                return
            self._give_up(channel, now)
            blocked = channel.next_try_at is not None and channel.next_try_at > now
            if not channel.is_on or channel.is_stopped or blocked:
                continue
            if self._send_waiting(channel):
                self._send_new(channel, now)
        self._forget_old(now)

    def _send_waiting(self, channel: ChannelRow) -> bool:
        """Messages that did not go out before. Returns False when the channel does not work now."""
        with db.read_session() as session:
            waiting = session.scalars(
                select(MessageRow)
                .where(
                    MessageRow.channel_id == channel.id, MessageRow.state == MessageState.WAITING
                )
                .order_by(MessageRow.id)
            ).all()
        return all(self._try(channel, row) for row in waiting)

    def _send_new(self, channel: ChannelRow, now: datetime) -> None:
        for waiting in self._ready(channel, now):
            row = self._write(channel, waiting, now)
            if row is not None and not self._try(channel, row):
                return

    def _ready(self, channel: ChannelRow, now: datetime) -> list[_Due]:
        """The addresses for which something is due, with all that can go out with it."""
        with db.read_session() as session:
            found = session.execute(
                select(DeliveryRow, HappeningRow, RuleRow)
                .join(HappeningRow, HappeningRow.id == DeliveryRow.happening_id)
                .join(RuleRow, RuleRow.id == DeliveryRow.rule_id)
                .where(
                    DeliveryRow.channel_id == channel.id,
                    DeliveryRow.message_id.is_(None),
                    DeliveryRow.left_out_because.is_(None),
                    DeliveryRow.due_at <= now + GATHER,
                    RuleRow.is_on,
                )
                .order_by(DeliveryRow.id)
            ).all()
            last = dict(
                session.execute(
                    select(MessageRow.address, func.max(MessageRow.created_at))
                    .where(MessageRow.channel_id == channel.id)
                    .group_by(MessageRow.address)
                ).all()
            )
        by_address: dict[str, list[tuple[DeliveryRow, HappeningRow, RuleRow]]] = {}
        for delivery, happening, rule in found:
            by_address.setdefault(delivery.address, []).append((delivery, happening, rule))
        ready = []
        for address, items in by_address.items():
            is_due = min(delivery.due_at for delivery, _, _ in items) <= now
            if is_due and (address not in last or now - last[address] >= BETWEEN):
                rule = items[0][2]
                ready.append(_Due(address, rule.person_name, rule.time_zone, items))
        return ready

    def _write(self, channel: ChannelRow, waiting: _Due, now: datetime) -> MessageRow | None:
        """Make one message of what is still needed, and save it before anything is sent."""
        is_needed = collect.still_needed([happening.key for _, happening, _ in waiting.items])
        left_out: dict[str, str] = {}
        going: list[tuple[str, HappeningRow]] = []
        for delivery, happening, rule in waiting.items:
            if not is_needed(happening.key):
                left_out[delivery.id] = _NOT_NEEDED
            elif not self._may_hear(rule, happening.project_id):
                left_out[delivery.id] = _LEFT
            else:
                going.append((delivery.id, happening))
        with db.session() as session:
            for delivery_id, reason in left_out.items():
                row = session.get(DeliveryRow, delivery_id)
                if row is not None:
                    row.left_out_because = reason
            if not going:
                return None
            content = compose(
                [(_happening(row), _place(session, row)) for _, row in going],
                person=waiting.person,
                time_zone=waiting.time_zone,
            )
            message = MessageRow(
                id=new_id(),
                channel_id=channel.id,
                address=waiting.address,
                person_name=waiting.person,
                content=content.as_json(),
                count=len(going),
                state=MessageState.WAITING,
                created_at=now,
            )
            session.add(message)
            session.flush()
            session.execute(
                update(DeliveryRow)
                .where(DeliveryRow.id.in_([delivery_id for delivery_id, _ in going]))
                .values(message_id=message.id)
            )
        return message

    def _may_hear(self, rule: RuleRow, project_id: str | None) -> bool:
        return rule.person_id is None or self._people.may_look(rule.person_id, project_id)

    # --- One message ---------------------------------------------------------------------------

    def _try(self, channel: ChannelRow, message: MessageRow) -> bool:
        """Send one message. Returns False when the channel does not work, so that others need not try."""
        if message.first_tried_at is not None and not self._is_still_wanted(message):
            self._end(message.id, MessageState.ENDED, None)
            return True
        now = self._now()
        with db.session() as session:
            row = session.get(MessageRow, message.id)
            if row is None or row.state != MessageState.WAITING:
                return True
            row.state = MessageState.SENDING
            row.first_tried_at = row.first_tried_at or now
            self._note(message, AuditResult.STARTED, session)
        try:
            send(
                self._settings.open(channel),
                self._security().egress,
                Content.from_json(message.content),
                to=message.address,
                message_id=message.id,
                now=now,
                server=self._people.server_address(),
            )
        except (NobodyThereError, UnclearError) as error:
            unclear = isinstance(error, UnclearError)
            state = MessageState.UNCLEAR if unclear else MessageState.FAILED
            self._end(message.id, state, error)
            self._works(channel.id)
            return True
        except SendError as error:
            self._broken(channel.id, message.id, error)
            return False
        except (AppError, ProjectsError, SecurityError) as error:
            # Such as a password that is not on this computer. A person has to do something.
            self._broken(channel.id, message.id, SetupError(error.detail, error.next_step))
            return False
        except Exception as error:
            # A mistake in the app. It must not go out again and again.
            log.exception("A message could not be sent")
            what = SendError(
                f"The app made a mistake ({type(error).__name__}).", "Tell the people who run it."
            )
            self._end(message.id, MessageState.UNCLEAR, what)
            return True
        self._end(message.id, MessageState.SENT, None)
        self._works(channel.id)
        return True

    def _is_still_wanted(self, message: MessageRow) -> bool:
        """The rule and the person can be gone since the first try."""
        with db.read_session() as session:
            found = session.execute(
                select(RuleRow, HappeningRow.project_id)
                .join(DeliveryRow, DeliveryRow.rule_id == RuleRow.id)
                .join(HappeningRow, HappeningRow.id == DeliveryRow.happening_id)
                .where(DeliveryRow.message_id == message.id, RuleRow.is_on)
            ).all()
        if len(found) < message.count:
            return False
        return all(self._may_hear(rule, project_id) for rule, project_id in found)

    def _end(self, message_id: str, state: MessageState, error: SendError | None) -> None:
        with db.session() as session:
            row = session.get(MessageRow, message_id)
            if row is None:
                return
            row.state, row.ended_at = state, self._now()
            row.error = error.detail if error else None
            row.next_step = error.next_step if error else None
            is_good = state is MessageState.SENT
            result = AuditResult.CANCELLED if state is MessageState.ENDED else AuditResult.FAILED
            self._note(row, AuditResult.SUCCEEDED if is_good else result, session)
            events.publish(CHANGED, {})

    def _broken(self, channel_id: str, message_id: str, error: SendError) -> None:
        """Keep the message, and say on the page of the channels what is wrong."""
        now = self._now()
        with db.session() as session:
            row = session.get(MessageRow, message_id)
            if row is not None:
                row.state = MessageState.WAITING
                row.error, row.next_step = error.detail, error.next_step
                self._note(row, AuditResult.FAILED, session)
            channel = session.get(ChannelRow, channel_id)
            if channel is not None:
                channel.failures += 1
                channel.failing_since = channel.failing_since or now
                channel.is_stopped = isinstance(error, SetupError)
                channel.next_try_at = now + wait_after(channel.failures, error.wait)
                channel.error, channel.next_step = error.detail, error.next_step
            events.publish(CHANGED, {})

    def _works(self, channel_id: str) -> None:
        with db.session() as session:
            channel = session.get(ChannelRow, channel_id)
            if channel is not None:
                works_again(channel)
                channel.last_sent_at = self._now()
                events.publish(CHANGED, {})

    def _give_up(self, channel: ChannelRow, now: datetime) -> None:
        """A message about yesterday helps nobody. It stays on the list, and a person can send it."""
        with db.session() as session:
            old = session.scalars(
                select(MessageRow).where(
                    MessageRow.channel_id == channel.id,
                    MessageRow.state == MessageState.WAITING,
                    MessageRow.first_tried_at < now - GIVE_UP_AFTER,
                )
            ).all()
            for row in old:
                row.state, row.ended_at = MessageState.FAILED, now
            if old:
                events.publish(CHANGED, {})

    def _forget_old(self, now: datetime) -> None:
        old = now - KEEP_FOR
        with db.read_session() as session:
            query = select(HappeningRow.id).where(HappeningRow.at < old).limit(1)
            if session.scalar(query) is None:
                return
        with db.session() as session:
            session.execute(delete(HappeningRow).where(HappeningRow.at < old))
            session.execute(delete(MessageRow).where(MessageRow.created_at < old))

    def _note(self, message: MessageRow, result: AuditResult, session: Session) -> None:
        self._security().audit.record(
            "projects.message_sent",
            "message",
            message.id,
            {"channel_id": message.channel_id, "item_count": message.count},
            result=result,
            actor=THE_APP,
            session=session,
        )

    # --- For the screen ------------------------------------------------------------------------

    def messages(
        self, page: PageRequest, *, only_not_delivered: bool
    ) -> Page[tuple[MessageRow, str]]:
        """The newest first, each with the name of its channel."""
        query = select(MessageRow)
        if only_not_delivered:
            # One that waits for its first try is on its way, and nothing is wrong with it.
            query = query.where(MessageRow.state.in_(NOT_DELIVERED), MessageRow.error.is_not(None))
        with db.read_session() as session:
            rows = db.paginate(session, query, page, key=MessageRow.id, newest_first=True)
            names = {row.id: row.name for row in session.scalars(select(ChannelRow))}
        return Page(
            items=[(row, names.get(row.channel_id, "")) for row in rows.items],
            next_cursor=rows.next_cursor,
        )

    def send_again(self, message_id: str) -> MessageRow:
        """A person says so, and they may know that it did not arrive."""
        with db.session() as session:
            row = session.get(MessageRow, message_id)
            if row is None:
                raise MessageNotFoundError("This message is not there any more.")
            if row.state not in NOT_DELIVERED:
                raise MessageStateError("This message is sent already, or on its way.")
            row.state, row.ended_at, row.first_tried_at = MessageState.WAITING, None, self._now()
            channel = session.get_one(ChannelRow, row.channel_id)
            channel.is_stopped, channel.next_try_at = False, None
            self._security().audit.record(
                "projects.message_sent_again", "message", row.id, session=session
            )
            events.publish(CHANGED, {})
        self.wake()
        return row

    def test(self, channel_id: str, address: str) -> None:
        """Send one message now. Raises SendError when it does not work, and notes that too."""
        channel = next((it for it in self._settings.channels() if it.id == channel_id), None)
        if channel is None:
            raise MessageNotFoundError("This channel is not there any more.")
        if channel.kind == ChannelKind.EMAIL and not address:
            raise SettingsError("Enter the address that gets the test message.")
        now = self._now()
        message_id = new_id()
        self._security().audit.record("projects.message_test_sent", "message_channel", channel.id)
        try:
            send(
                self._settings.open(channel),
                self._security().egress,
                _test_content(now),
                to=address,
                message_id=message_id,
                now=now,
                server=self._people.server_address(),
            )
        except (NobodyThereError, UnclearError):
            raise
        except SendError as error:
            with db.session() as session:
                row = session.get(ChannelRow, channel_id)
                if row is not None:
                    row.failing_since = row.failing_since or now
                    row.error, row.next_step = error.detail, error.next_step
                    events.publish(CHANGED, {})
            raise
        self._works(channel_id)
        self.wake()


def _failed(event: Event) -> bool:
    return event.data.get("state") == "failed"


def _when(rule: RuleRow) -> When:
    def read(text: str | None) -> time | None:
        return time.fromisoformat(text) if text else None

    return When(
        time_zone=rule.time_zone,
        quiet_from=read(rule.quiet_from),
        quiet_until=read(rule.quiet_until),
        summary_at=read(rule.summary_at),
    )


def _happening(row: HappeningRow) -> Happening:
    return Happening(
        key=row.key,
        about=About(row.about),
        title=row.title,
        reason=row.reason,
        path=row.path,
        at=row.at,
        project_id=row.project_id,
        line_id=row.line_id,
    )


def _place(session: Session, row: HappeningRow) -> str:
    project = session.get(ProjectRow, row.project_id) if row.project_id else None
    line = session.get(LineRow, row.line_id) if row.line_id else None
    return " › ".join(it.name for it in (project, line) if it is not None)


def _test_content(now: datetime) -> Content:
    line = Line(
        about=About.FAILURE.value,
        title="This is a test",
        reason="Nothing has failed. The channel works.",
        count=1,
        place="",
        path="/projects/messages",
        at=now,
    )
    return Content(
        subject="Nx FineTuningApp: this is a test",
        lines=(line,),
        left_out=0,
        footer="Somebody sent it from the page “Messages” in Nx FineTuningApp.",
        time_zone="UTC",
    )
