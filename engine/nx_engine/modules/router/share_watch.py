"""Watches how many requests go to expensive models, by key, by task and in total (RTR-17).

Each new entry of the log is counted here, in the same transaction. Once a minute the counts
of the last minutes, hour and day are compared with what was usual. How that is decided is in
``share_math``. Requests from the test field do not count, and no text gets here.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, delete, or_, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.router import TOPIC_SHARE_ALERT, Result
from nx_engine.core.db import insert
from nx_engine.modules.router import share_math
from nx_engine.modules.router.log_queries import total
from nx_engine.modules.router.models import ShareAlertRow, ShareCountRow
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.share_alerts import (
    MOST_DIGESTS,
    ShareAlertKind,
    ShareAlerts,
    ShareAlertState,
    ShareScope,
    as_digests,
    digests_of,
    first_of_row,
    new_alert,
    series_is,
)
from nx_engine.modules.router.share_math import (
    HISTORY_SLOTS,
    LEAST_BEFORE,
    LEAST_IN_WINDOW,
    LEAST_RISE,
    LONGEST,
    Counted,
    Rise,
    slot_of,
    time_of,
)

#: More new alerts than this at one time say nothing more.
MOST_AT_ONCE = 20
#: So long without a request with it, and a passage counts as gone.
PASSAGE_GONE = timedelta(hours=1)
#: A person called a passage misuse, and it comes back after so long: that is a new alert.
PASSAGE_AGAIN = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class _Part:
    """The counts of ten minutes for one key and task."""

    slot: int
    key_id: str
    task: str
    counted: Counted
    seen_below: int
    """Only a series with a lower rank than this sees it."""


@dataclass(frozen=True, slots=True)
class _Series:
    scope: ShareScope
    id: str = ""

    def where(self) -> tuple[ColumnElement[bool], ...]:
        if self.scope is ShareScope.ALL:
            return ()
        column = ShareCountRow.key_id if self.scope is ShareScope.KEY else ShareCountRow.task
        return (column == self.id,)


class ShareWatch:
    def __init__(self, parts: Parts, alerts: ShareAlerts) -> None:
        self._parts = parts
        self._alerts = alerts
        self._is_new = True
        """Something was counted since the last look."""

    # Counting

    def count(self, session: Session, entries: Sequence[Mapping[str, Any]]) -> None:
        """Count new entries of the log, in the transaction that stores them."""
        counts: Counter[tuple[int, str, str, bool]] = Counter()
        answered = [
            entry
            for entry in entries
            if entry["target_id"] is not None
            and entry["key_id"] is not None
            and not entry["is_test"]
            and entry["result"] != Result.REFUSED
        ]
        first = first_of_row(session, {entry["key_id"] for entry in answered})
        for entry in answered:
            slot = slot_of(datetime.fromisoformat(entry["at"]))
            is_expensive = bool(entry["details"].get("expensive"))
            key_id = first.get(entry["key_id"], entry["key_id"])
            counts[slot, key_id, entry["task"] or "", is_expensive] += 1
            if (passage := entry["details"].get("repeated_passage")) is not None:
                self._note_passage(session, entry, passage)
        self.add(session, counts)

    def add(self, session: Session, counts: Mapping[tuple[int, str, str, bool], int]) -> None:
        """``counts``: by slot, key, task, and whether an expensive model answered."""
        rows: dict[tuple[int, str, str], dict[str, Any]] = {}
        for (slot, key_id, task, is_expensive), number in counts.items():
            row = rows.setdefault(
                (slot, key_id, task),
                {"slot": slot, "key_id": key_id, "task": task, "requests": 0, "expensive": 0},
            )
            row["requests"] += number
            row["expensive"] += number if is_expensive else 0
        if not rows:
            return
        query = insert(ShareCountRow).values(list(rows.values()))
        session.execute(
            query.on_conflict_do_update(
                index_elements=["slot", "key_id", "task"],
                set_={
                    "requests": ShareCountRow.requests + query.excluded.requests,
                    "expensive": ShareCountRow.expensive + query.excluded.expensive,
                },
            )
        )
        self._is_new = True

    def _note_passage(
        self, session: Session, entry: Mapping[str, Any], passage: Mapping[str, Any]
    ) -> None:
        """The gateway found a passage that repeats. Most of its digests are the same each time."""
        at, digests = datetime.fromisoformat(entry["at"]), set(passage["digests"])
        query = select(ShareAlertRow).where(
            ShareAlertRow.kind == ShareAlertKind.PASSAGE,
            ShareAlertRow.state != ShareAlertState.WATCHED,
        )
        for row in session.scalars(query.order_by(ShareAlertRow.found_at.desc())):
            known = digests_of(row)
            if not known & digests:
                continue
            if row.state == ShareAlertState.EXPECTED:
                return  # The gateway did not know it yet.
            if row.state == ShareAlertState.MISUSE and at - row.last_at > PASSAGE_AGAIN:
                continue
            if len(known) < MOST_DIGESTS:
                row.digests = as_digests(known | digests)
            row.last_at, row.ended_at = max(at, row.last_at), None
            row.expensive += 1
            row.requests = max(row.requests + 1, passage["of"])
            return
        row = new_alert(
            ShareAlertKind.PASSAGE,
            ShareScope.TASK,
            entry["task"] or "",
            began_at=at,
            now=at,
            requests=passage["of"],
            expensive=passage["seen"],
            digests=digests,
        )
        self._open(session, row)

    def requests_seen(self) -> int:
        """In the past that says what is usual."""
        first = slot_of(self._parts.clock()) - HISTORY_SLOTS
        with self._parts.read_session() as session:
            query = select(total(ShareCountRow.requests)).where(ShareCountRow.slot > first)
            return session.scalar(query) or 0

    # Looking

    def look(self) -> None:
        """Find what is new, and follow the alerts that go on. Call it once a minute."""
        now = self._parts.clock()
        with self._parts.read_session() as session:
            goes_on = select(ShareAlertRow.id).where(ShareAlertRow.ended_at.is_(None)).limit(1)
            if not self._is_new and session.scalar(goes_on) is None:
                return
        self._is_new = False
        with self._parts.session() as session:
            query = select(ShareAlertRow).where(ShareAlertRow.ended_at.is_(None))
            going = session.scalars(query).all()
            shares = [row for row in going if row.kind == ShareAlertKind.SHARE]
            # What came since the last look goes to the most exact alert first.
            for row in sorted(shares, key=lambda one: ShareScope(one.scope).rank):
                self._take(session, row, slot_of(row.began_at), ShareCountRow.alert_id.is_(None))
            for _ in range(MOST_AT_ONCE):
                if not self._find(session, now):
                    break
            for row in shares:
                self._follow(session, row, now)
            for row in going:
                if row.kind == ShareAlertKind.PASSAGE and now - row.last_at > PASSAGE_GONE:
                    row.ended_at = row.last_at

    def forget_old(self) -> None:
        oldest = slot_of(self._parts.clock()) - HISTORY_SLOTS - LONGEST
        with self._parts.session() as session:
            session.execute(delete(ShareCountRow).where(ShareCountRow.slot < oldest))

    def _follow(self, session: Session, row: ShareAlertRow, now: datetime) -> None:
        """Count its requests again, and see if the share is back at the usual one."""
        slot = slot_of(now)
        counted = session.execute(
            select(ShareCountRow.slot, *_SUMS)
            .where(ShareCountRow.alert_id == row.id)
            .group_by(ShareCountRow.slot)
            .order_by(ShareCountRow.slot)
        )
        slots = [(one.slot, Counted(one.requests, one.expensive)) for one in counted]
        everything = share_math.total([c for _, c in slots])
        row.requests, row.expensive = everything.requests, everything.expensive
        hour = share_math.total([c for s, c in slots if s > slot - share_math.WINDOWS[1]])
        last = Counted()
        for _, one in reversed(slots):
            last += one
            if last.requests >= LEAST_IN_WINDOW:
                break
        if last.requests >= LEAST_IN_WINDOW:
            row.highest_share = max(row.highest_share, last.share)
        if hour.expensive == 0 or last.share <= row.usual_share + LEAST_RISE:
            row.ended_at = now
        else:
            row.last_at = now

    def _find(self, session: Session, now: datetime) -> bool:
        """Open an alert for the most exact series with a rise. False: there is none."""
        seen = _Seen(session, slot_of(now))
        for series, last, before in seen.every_series():
            allowed = seen.allowed.get((series.scope, series.id), 0.0)
            for rise in share_math.rises(last, before, allowed=allowed):
                past = seen.past(series, rise.slots)
                if share_math.is_news(rise, past, allowed=allowed):
                    self._open_share(session, seen, series, rise, now)
                    return True
        return False

    def _open_share(
        self, session: Session, seen: _Seen, series: _Series, rise: Rise, now: datetime
    ) -> None:
        series, before = seen.who_makes(series, rise)
        is_new = before.requests < LEAST_BEFORE
        usual = rise.before.share if is_new else before.share
        first = seen.slot - share_math.began(seen.last(series), usual)
        counted = share_math.total(seen.last(series)[-(seen.slot - first + 1) :])
        found = new_alert(
            ShareAlertKind.SHARE,
            series.scope,
            series.id,
            began_at=time_of(first),
            now=now,
            requests=counted.requests,
            expensive=counted.expensive,
            usual_share=usual,
            is_new=is_new,
            usual_per_hour=share_math.most_in_an_hour(seen.past(series, rise.slots)),
        )
        row = session.scalar(
            select(ShareAlertRow).where(
                *series_is(found), ShareAlertRow.state == ShareAlertState.OPEN
            )
        )
        if row is None:
            row = found
            self._open(session, row)
        else:
            # Nobody has looked at the last one yet, so one alert is enough.
            row.ended_at, row.last_at = None, now
        self._take(session, row, first, seen.can_be_seen_by(series))

    def _open(self, session: Session, row: ShareAlertRow) -> None:
        self._alerts.add(session, row)
        self._parts.publish(TOPIC_SHARE_ALERT, {"alert_id": row.id, "kind": row.kind})

    def _take(
        self, session: Session, row: ShareAlertRow, first: int, free: ColumnElement[bool]
    ) -> None:
        """Its requests belong to it from now on. So they are not what is usual, and no other
        alert is about them."""
        series = _Series(ShareScope(row.scope), row.scope_id)
        others = _Seen.exceptions_other_than(session, series)
        session.execute(
            update(ShareCountRow)
            .where(ShareCountRow.slot >= first, *series.where(), *others, free)
            .values(alert_id=row.id)
        )


def _series_of(key_id: str, task: str) -> tuple[_Series, _Series, _Series]:
    return _Series(ShareScope.KEY, key_id), _Series(ShareScope.TASK, task), _EVERYTHING


_EVERYTHING = _Series(ShareScope.ALL)
_FOR_EACH = len(ShareScope)
_SUMS = (
    total(ShareCountRow.requests).label("requests"),
    total(ShareCountRow.expensive).label("expensive"),
)


class _Seen:
    """What the watch looks at now: the counts, without those that belong to another alert."""

    def __init__(self, session: Session, slot: int) -> None:
        self._session = session
        self.slot = slot
        alerts = session.scalars(
            select(ShareAlertRow).where(
                ShareAlertRow.kind == ShareAlertKind.SHARE,
                or_(
                    ShareAlertRow.ended_at.is_(None),
                    ShareAlertRow.state == ShareAlertState.EXPECTED,
                ),
            )
        ).all()
        self._expected = {a.id for a in alerts if a.state == ShareAlertState.EXPECTED}
        going = [a for a in alerts if a.id not in self._expected]
        self._going = {(a.scope, a.scope_id) for a in going}
        self._rank = {a.id: ShareScope(a.scope).rank for a in going}
        self.allowed: dict[tuple[str, str], float] = defaultdict(float)
        for alert in alerts:
            if alert.id in self._expected and alert.allowed_share is not None:
                name = (alert.scope, alert.scope_id)
                self.allowed[name] = max(self.allowed[name], alert.allowed_share)
        self._before = self._sums_before()
        self._last: dict[_Series, list[_Part]] = defaultdict(list)
        for part in self._last_parts():
            for series in _series_of(part.key_id, part.task):
                if series.scope.rank < part.seen_below:
                    self._last[series].append(part)

    def _is_usual(self) -> ColumnElement[bool]:
        return or_(
            ShareCountRow.alert_id.is_(None), ShareCountRow.alert_id.in_(sorted(self._expected))
        )

    def can_be_seen_by(self, series: _Series) -> ColumnElement[bool]:
        """An alert about one key can take over requests from one about all."""
        wider = sorted(a for a, rank in self._rank.items() if rank > series.scope.rank)
        return or_(self._is_usual(), ShareCountRow.alert_id.in_(wider))

    def _sums_before(self) -> dict[_Series, Counted]:
        rows = self._session.execute(
            select(ShareCountRow.key_id, ShareCountRow.task, *_SUMS)
            .where(
                ShareCountRow.slot > self.slot - HISTORY_SLOTS - LONGEST,
                ShareCountRow.slot <= self.slot - LONGEST,
                self._is_usual(),
            )
            .group_by(ShareCountRow.key_id, ShareCountRow.task)
        )
        sums: dict[_Series, Counted] = defaultdict(Counted)
        for row in rows:
            seen_below = self._seen_below(row.key_id, row.task, None)
            for series in _series_of(row.key_id, row.task):
                if series.scope.rank < seen_below:
                    sums[series] += Counted(row.requests, row.expensive)
        return sums

    def _last_parts(self) -> Iterable[_Part]:
        rows = self._session.execute(
            select(
                ShareCountRow.slot,
                ShareCountRow.key_id,
                ShareCountRow.task,
                ShareCountRow.requests,
                ShareCountRow.expensive,
                ShareCountRow.alert_id,
            ).where(ShareCountRow.slot > self.slot - LONGEST, ShareCountRow.slot <= self.slot)
        )
        for row in rows:
            counted = Counted(row.requests, row.expensive)
            seen_below = self._seen_below(row.key_id, row.task, row.alert_id)
            yield _Part(row.slot, row.key_id, row.task, counted, seen_below)

    def _seen_below(self, key_id: str, task: str, alert_id: str | None) -> int:
        """An expected key or task is judged alone, so it does not count for a wider series.
        And what belongs to an alert only counts for a more exact one."""
        if (ShareScope.KEY, key_id) in self.allowed:
            limit = ShareScope.KEY.rank + 1
        elif (ShareScope.TASK, task) in self.allowed:
            limit = ShareScope.TASK.rank + 1
        else:
            limit = _FOR_EACH
        if alert_id is None or alert_id in self._expected:
            return limit
        return min(limit, self._rank.get(alert_id, 0))

    @staticmethod
    def exceptions_other_than(session: Session, series: _Series) -> Iterable[ColumnElement[bool]]:
        """The first part of ``_seen_below``, for a search."""
        columns = {ShareScope.KEY: ShareCountRow.key_id, ShareScope.TASK: ShareCountRow.task}
        for scope, column in columns.items():
            if scope.rank < series.scope.rank:
                yield column.not_in(
                    select(ShareAlertRow.scope_id).where(
                        ShareAlertRow.kind == ShareAlertKind.SHARE,
                        ShareAlertRow.scope == scope,
                        ShareAlertRow.state == ShareAlertState.EXPECTED,
                    )
                )

    def last(self, series: _Series) -> list[Counted]:
        slots = [Counted()] * LONGEST
        for part in self._last[series]:
            slots[part.slot - self.slot - 1] += part.counted
        return slots

    def every_series(self) -> Iterable[tuple[_Series, list[Counted], Counted]]:
        """All that had a request in the longest window, the most exact ones first. One with an
        alert that goes on is left out."""
        for series in sorted(self._last, key=lambda one: (one.scope.rank, one.id)):
            if (series.scope, series.id) not in self._going:
                yield series, self.last(series), self._before[series]

    def past(self, series: _Series, slots: int) -> list[Counted]:
        """Each slot of the past, up to the window of so many slots."""
        first = self.slot - HISTORY_SLOTS - LONGEST + 1
        rows = self._session.execute(
            select(ShareCountRow.slot, *_SUMS)
            .where(
                ShareCountRow.slot >= first,
                ShareCountRow.slot <= self.slot - slots,
                *series.where(),
                *self.exceptions_other_than(self._session, series),
                self._is_usual(),
            )
            .group_by(ShareCountRow.slot)
        )
        past = [Counted()] * (self.slot - slots - first + 1)
        for row in rows:
            past[row.slot - first] = Counted(row.requests, row.expensive)
        return past

    def who_makes(self, series: _Series, rise: Rise) -> tuple[_Series, Counted]:
        """One key or task can make the most of the rise of a wider series. Then the alert is
        about it. Also what this one had before."""
        before = rise.before
        for scope in (ShareScope.KEY, ShareScope.TASK):
            if scope.rank >= series.scope.rank:
                break
            parts: dict[str, Counted] = defaultdict(Counted)
            for part in self._last[series]:
                if part.slot > self.slot - rise.slots:
                    parts[part.key_id if scope is ShareScope.KEY else part.task] += part.counted
            found = share_math.carries(rise, parts)
            if found is None or (scope, found) in self._going:
                continue
            one = _Series(scope, found)
            its_past = share_math.total(self.past(one, rise.slots))
            is_higher = parts[found].share > its_past.share + LEAST_RISE
            if its_past.requests < LEAST_BEFORE or is_higher:
                return one, its_past
        return series, before
