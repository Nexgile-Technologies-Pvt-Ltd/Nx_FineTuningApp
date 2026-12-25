"""Every change that can move a panel, read from the activity log and the price book.

The log is the one place where all of them are, because every change to data writes an entry in it.
So a mark can never miss its change, and a deleted version still has its marks.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time

from nx_engine.contracts.monitoring import TrafficKind
from nx_engine.contracts.pricing import PathKind
from nx_engine.contracts.security import ActorKind, Audit, AuditEntry, AuditFilter

from ..value import PriceSpan
from ..value_file import price_words
from .span import Asked, midnight
from .views import ChangeKind, LineChange

MOST = 500
"""Entries of one kind that are read (proposed)."""
_PAGE = 100

STARTED, RESTARTED = "monitoring.comparison_started", "monitoring.comparison_restarted"
_BETTER = "better"
"""The detail `cause` of a new start that comes from a better version. Judge and reference stay."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Names:
    """How the marks call things. What is deleted keeps its ID."""

    version: Callable[[str], str]
    model: Callable[[str], str]
    line_versions: frozenset[str]


@dataclass(frozen=True, slots=True, kw_only=True)
class NewStart:
    """From this day on, results are compared with something else."""

    kind: TrafficKind
    at: datetime

    def holds_for(self, until: datetime) -> bool:
        """A day is compared after its end. So the days that end on the day of the new start, or
        later, belong to it."""
        return until >= midnight(self.at)


@dataclass(slots=True)
class Found:
    changes: list[LineChange] = field(default_factory=list)
    starts: list[NewStart] = field(default_factory=list)
    is_cut: bool = False


def read(asked: Asked, audit: Audit, names: Names, spans: Sequence[PriceSpan]) -> Found:
    found = Found()
    reader = _Reader(asked, audit, names, found)
    found.changes += [
        *reader.versions(),
        *reader.moves(),
        *reader.policies(),
        *reader.documents(),
        *reader.measures(),
        *_baseline_prices(spans),
    ]
    found.changes.sort(key=lambda it: (it.at, it.id))
    return found


def other_prices(
    asked: Asked, audit: Audit, used: Iterable[tuple[str, str]], baseline: tuple[str, str] | None
) -> list[LineChange]:
    """New prices of the other models that answer. A price can be entered long before it counts, or
    after that, so the day decides from which on it counts."""
    wanted = set(used) - {baseline}
    # The hour of an own GPU has a price of its own, under the name of the GPU.
    own_gpus = {path for _, path in wanted if path.startswith(f"{PathKind.OWN_GPU.value}:")}
    if not wanted:
        return []
    found: dict[str, LineChange] = {}
    for entry in _entries(audit, AuditFilter(action="pricing.price_added"))[0]:
        item, path = str(entry.details.get("item")), str(entry.details.get("path"))
        if (item, path) not in wanted and path not in own_gpus:
            continue
        starts = date.fromisoformat(str(entry.details.get("starts_on")))
        at = datetime.combine(starts, time.min, tzinfo=UTC)
        # The newest entry comes first, and a correction replaces the one before.
        key = f"{item} {path} {starts}"
        if asked.since <= at < asked.until and key not in found:
            found[key] = LineChange(
                id=entry.id,
                at=at,
                kind=ChangeKind.PRICE,
                title=f"A new price for {item}",
                detail=f"Way of buying: {path}.",
                by=_who(entry),
                recorded_at=entry.at,
                screen_path="/pricing",
                screen_label="Open the price book",
            )
    return list(found.values())


def _baseline_prices(spans: Sequence[PriceSpan]) -> Iterator[LineChange]:
    """The price book decides which price counts, also for the prices that come with the app."""
    for before, now in zip(spans, spans[1:], strict=False):
        price, old = now.price, before.price
        model = price.model if price else old.model if old else "the baseline"
        yield LineChange(
            id=f"price {now.start.isoformat()}",
            at=now.start,
            kind=ChangeKind.PRICE,
            title=f"A new price for {model}, the baseline"
            if price
            else f"No price for {model}, the baseline, from here on",
            detail=" ".join(
                part
                for part in (
                    f"Now: {price_words(price)}." if price else now.reason,
                    f"Before: {price_words(old)}." if old else "",
                )
                if part
            ),
            screen_path="/pricing",
            screen_label="Open the price book",
        )


class _Reader:
    def __init__(self, asked: Asked, audit: Audit, names: Names, found: Found) -> None:
        self._asked = asked
        self._audit = audit
        self._names = names
        self._found = found

    # Which version answers

    def versions(self) -> Iterator[LineChange]:
        for entry in self._of_line("serving.switched", "serving.rolled_back"):
            new, old = _text(entry, "to_version_id"), _text(entry, "from_version_id")
            if new is None:
                continue
            name = self._names.version(new)
            if old is None or old == new:
                title = f"{name} went live"
            elif entry.action == "serving.rolled_back":
                title = f"Back from {self._names.version(old)} to {name}"
            else:
                title = f"{name} replaced {self._names.version(old)}"
            broke = entry.details.get("had_break") is True
            yield self._change(
                entry,
                ChangeKind.VERSION,
                title,
                detail="Some requests got no answer during the change." if broke else None,
                path=f"/registry/versions/{new}",
                label=f"Open {name}",
                version_id=new,
            )
        for entry in self._of_line("serving.line_taken_down"):
            old = _text(entry, "version_id")
            name = self._names.version(old) if old else "The live version"
            yield self._change(
                entry,
                ChangeKind.VERSION,
                f"{name} was taken down",
                path=f"/serving/live/{self._asked.line_id}",
                label="Open the live version",
                version_id=old,
            )

    def moves(self) -> Iterator[LineChange]:
        words: Mapping[str, Callable[[str, str, str], str]] = {
            "router.move_started": lambda task, to, share: f"{share} of “{task}” goes to {to}",
            "router.move_step": lambda task, to, share: f"{share} of “{task}” goes to {to}",
            "router.move_finished": lambda task, to, share: f"All of “{task}” goes to {to}",
            "router.move_taken_back": lambda task, to, share: f"“{task}” went back from {to}",
            "router.move_held": lambda task, to, share: f"The move to {to} was stopped at {share}",
        }
        for action, say in words.items():
            for entry in self._entries(AuditFilter(action=action)):
                to, old = _text(entry, "to_target_id"), _text(entry, "from_target_id")
                if not {to, old} & self._names.line_versions:
                    continue
                share = f"{entry.details.get('percent')}%"
                before = entry.details.get("percent_before")
                yield self._change(
                    entry,
                    ChangeKind.MOVE,
                    say(_text(entry, "task") or "", self._names.model(to or ""), share),
                    detail=None if before is None else f"Before, it was {before}%.",
                    path="/router/moves",
                    label="Open the moves in steps",
                )

    # What they have to keep to

    def policies(self) -> Iterator[LineChange]:
        for entry in self._of_line("evaluation.policy_changed"):
            changed = (_text(entry, "changed") or "").replace("_", " ")
            yield self._change(
                entry,
                ChangeKind.POLICY,
                f"Release rules, version {entry.details.get('version')}",
                detail=f"Changed: {changed}." if changed else None,
                path=f"/evaluation/lines/{self._asked.line_id}/rules",
                label="Open the release rules",
            )
        for action in ("router.policy_activated", "router.policy_returned"):
            for entry in self._entries(AuditFilter(action=action)):
                number, before = entry.details.get("number"), entry.details.get("number_before")
                if before is None:  # the first one, which the app makes itself
                    continue
                yield self._change(
                    entry,
                    ChangeKind.POLICY,
                    f"Routing policy {number} replaced {before}"
                    if action == "router.policy_activated"
                    else f"Back from routing policy {before} to {number}",
                    path="/router/policy",
                    label="Open the routing policy",
                )

    # What the models learn from

    def documents(self) -> Iterator[LineChange]:
        of_project = AuditFilter(action="sources.sync_finished", project_id=self._asked.project_id)
        for entry in self._entries(of_project):
            counts = [
                f"{count:,} {word}"
                for word in ("added", "changed", "moved", "deleted", "restored")
                if (count := int(entry.details.get(f"{word}_count") or 0))
            ]
            if counts:
                yield self._change(
                    entry,
                    ChangeKind.DOCUMENTS,
                    f"Documents: {', '.join(counts)}",
                    detail="A model learns from them only when a new version is trained.",
                    path=f"/sources/connections/{entry.object_id}",
                    label="Open the source",
                )
        gone = AuditFilter(action="sources.source_removed", project_id=self._asked.project_id)
        for entry in self._entries(gone):
            count = int(entry.details.get("document_count") or 0)
            yield self._change(
                entry,
                ChangeKind.DOCUMENTS,
                f"A source was removed, with {count:,} documents",
                path="/sources",
                label="Open the sources",
            )

    # What they are compared with

    def measures(self) -> Iterator[LineChange]:
        by_kind: dict[str, list[AuditEntry]] = {}
        for entry in self._of_line(STARTED):
            by_kind.setdefault(_text(entry, "kind") or "", []).append(entry)
        for kind, newest_first in by_kind.items():
            if not self._has_earlier_start(kind):
                newest_first.pop()  # The first start of all changed nothing.
            for entry in newest_first:
                if entry.details.get("cause") != _BETTER:
                    self._found.starts.append(NewStart(kind=TrafficKind(kind), at=entry.at))
                about = "answers" if kind == TrafficKind.QUALITY.value else "questions"
                yield LineChange(
                    id=entry.id,
                    at=entry.at,
                    kind=ChangeKind.MEASURE,
                    title=_text(entry, "reason") or "A new start",
                    detail=f"The live {about} are compared with a new start from here on.",
                    by=_who(entry),
                    screen_path=f"/monitoring/lines/{self._asked.line_id}/traffic",
                    screen_label="Open the live traffic",
                )

    def _has_earlier_start(self, kind: str) -> bool:
        earlier = AuditFilter(
            action=STARTED,
            object_type="model_line",
            object_id=self._asked.line_id,
            until=self._asked.since,
        )
        entries, _ = _entries(self._audit, earlier)
        return any(_text(entry, "kind") == kind for entry in entries)

    # Reading the log

    def _of_line(self, *actions: str) -> list[AuditEntry]:
        return [
            entry
            for action in actions
            for entry in self._entries(
                AuditFilter(action=action, object_type="model_line", object_id=self._asked.line_id)
            )
        ]

    def _entries(self, where: AuditFilter) -> list[AuditEntry]:
        found, is_cut = _entries(
            self._audit,
            AuditFilter(
                action=where.action,
                object_type=where.object_type,
                object_id=where.object_id,
                project_id=where.project_id,
                since=self._asked.since,
                until=self._asked.until,
            ),
        )
        self._found.is_cut |= is_cut
        return found

    def _change(
        self,
        entry: AuditEntry,
        kind: ChangeKind,
        title: str,
        *,
        path: str,
        label: str,
        detail: str | None = None,
        version_id: str | None = None,
    ) -> LineChange:
        return LineChange(
            id=entry.id,
            at=entry.at,
            kind=kind,
            title=title,
            detail=detail,
            reason=_text(entry, "reason"),
            by=_who(entry),
            screen_path=path,
            screen_label=label,
            version_id=version_id,
        )


def _entries(audit: Audit, where: AuditFilter) -> tuple[list[AuditEntry], bool]:
    """The newest first, and whether there are more."""
    found: list[AuditEntry] = []
    cursor: str | None = None
    while len(found) < MOST:
        page = audit.search(where, cursor=cursor, limit=_PAGE)
        found += page.entries
        cursor = page.next_cursor
        if cursor is None:
            return found, False
    return found[:MOST], True


def _text(entry: AuditEntry, key: str) -> str | None:
    value = entry.details.get(key)
    return str(value) if value not in (None, "") else None


def _who(entry: AuditEntry) -> str:
    return "The app itself" if entry.actor.kind is ActorKind.SYSTEM else entry.actor.name
