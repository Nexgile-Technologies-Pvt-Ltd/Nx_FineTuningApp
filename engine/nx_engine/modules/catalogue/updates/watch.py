"""Takes a newer list of models, and keeps what it changes for our own work.

Nothing here switches anything off. A newer list changes what the gate answers for a new use. What
already answers real users goes on, until somebody decides: see `kept_since` and `kept_for_route`.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

import httpx
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import (
    TOPIC_TERMS_CHANGED,
    CatalogueError,
    ModelEntry,
    UnknownModelError,
)
from nx_engine.contracts.security import (
    AuditCategory,
    EgressPurpose,
    EgressRefusedError,
    Security,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.catalogue.installed import InstalledCatalogue
from nx_engine.modules.catalogue.store import OpenSession
from nx_engine.modules.catalogue.updates import store
from nx_engine.modules.catalogue.updates.reach import Ask, Reach
from nx_engine.modules.catalogue.updates.records import (
    OPEN_STATES,
    Affected,
    Change,
    Item,
    ItemKind,
    ItemState,
    ListSource,
    TakenList,
    UpdateAddress,
)
from nx_engine.modules.catalogue.updates.signed import (
    MAX_BYTES,
    TrustedKeys,
    UpdateError,
    open_signed,
)
from nx_engine.modules.catalogue.updates.terms import (
    ChangeKind,
    Difference,
    Terms,
    TermsDirection,
    differences,
    is_permissive,
    of_all,
    same,
    with_terms,
)
from nx_engine.modules.catalogue.weights.addresses import checked_url

log = logging.getLogger(__name__)

SOON = timedelta(days=90)
"""A model that its provider switches off within this time is shown (proposed)."""

OLD_AFTER = timedelta(days=90)
"""A list that is older than this is shown as old (proposed)."""

LOOK_EVERY = timedelta(days=1)
"""How often the app asks the address for a newer list (proposed)."""

_TIMEOUT = httpx.Timeout(30.0, connect=15.0)
_NOTE = "Lists of models"


class OlderListError(UpdateError):
    """The app already uses a newer one."""

    code = "catalogue.update_older"
    status = 409
    next_step = "Nothing to do. If you have a newer file, choose that one."


class NoAddressError(CatalogueError):
    code = "catalogue.update_no_address"
    status = 409
    next_step = "Enter the address first, or choose a file."


class UpdateAwayError(CatalogueError):
    """The address does not give a list now."""

    code = "catalogue.update_away"
    status = 502
    next_step = "Check the address and your connection. You can also take a list from a file."


class ItemNotFoundError(CatalogueError):
    code = "catalogue.change_item_not_found"
    status = 404
    next_step = "Go back to the list of changes and choose one that is there."


class DecisionNotValidError(CatalogueError):
    code = "catalogue.change_decision_not_valid"
    status = 422
    next_step = "Complete the decision, then save it again."


class StillNotAllowedError(CatalogueError):
    """The check was made again, and the answer is still no."""

    code = "catalogue.change_still_open"
    status = 409


@dataclass(frozen=True, slots=True, kw_only=True)
class Taken:
    """What came of a list."""

    list: TakenList
    is_new: bool
    changes: tuple[Change, ...] = ()
    unknown_models: tuple[str, ...] = ()
    """Models that this version of the app does not have. They come with the next version."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SwitchedOffSoon:
    model: ModelEntry
    on: date
    line_names: tuple[str, ...]


class TermsWatch:
    def __init__(
        self,
        *,
        installed: InstalledCatalogue,
        use: Callable[[InstalledCatalogue], None],
        reach: Reach,
        ask: Ask,
        session: OpenSession,
        read_session: OpenSession,
        security: Security,
        keys: Callable[[], TrustedKeys],
        publish: Callable[[str, Mapping[str, object]], None],
        clock: Callable[[], datetime],
    ) -> None:
        self._installed = installed
        self._current = installed
        self._use = use
        self._reach = reach
        self._ask = ask
        self._session = session
        self._read = read_session
        self._security = security
        self._keys = keys
        self._publish = publish
        self._clock = clock
        self._lock = threading.RLock()
        self._newest: TakenList | None = None
        self._terms_changes: tuple[Change, ...] = ()
        self._routes: Mapping[tuple[str, str | None], Change] = {}

    # --- taking a list -------------------------------------------------------

    def open(self) -> None:
        """At each start. A new version of the app can bring a newer list, and that counts as an
        update like any other."""
        with self._lock:
            with self._read() as session:
                newest = store.newest_list(session)
            ours = (self._installed.released_on, self._installed.edition)
            if newest is not None and newest[0].order >= ours:
                self._put_in_use(*newest)
                self._load()
                return
            before = newest[1] if newest else None
            self._load()
            self._take(self._installed, ListSource.APP, None, before)

    def take(self, content: bytes, source: ListSource = ListSource.FILE) -> Taken:
        """Check the signature, use the list, and note what it changes. A second time changes
        nothing."""
        found, key_id = open_signed(content, self._keys())
        with self._lock:
            newest = self._newest_or_open()
            order = (found.released_on, found.edition)
            if order < newest.order:
                raise OlderListError(
                    f"This list is from {found.released_on.isoformat()}. The app already uses one "
                    f"from {newest.released_on.isoformat()}."
                )
            if order == newest.order:
                return Taken(list=newest, is_new=False)
            return self._take(found, source, key_id, of_all(self._current.entries.values()))

    def _newest_or_open(self) -> TakenList:
        if self._newest is None:
            self.open()
        assert self._newest is not None
        return self._newest

    def _take(
        self,
        found: InstalledCatalogue,
        source: ListSource,
        key_id: str | None,
        before: Mapping[str, Terms] | None,
    ) -> Taken:
        """`before` is None for the first list of a workspace. Then there is nothing to compare."""
        now = self._clock()
        news = of_all(found.entries.values())
        ours = of_all(self._current.entries.values())
        known = {key: news.get(key, terms) for key, terms in ours.items()}
        taken = TakenList(
            id=new_id(),
            released_on=found.released_on,
            edition=found.edition,
            source=source,
            key_id=key_id,
            taken_at=now,
            taken_by=self._security.identity.current().name,
        )
        with self._security.identity.whole_server():
            drafts = [self._describe(one, taken) for one in differences(before or known, known)]
        with self._session() as session, self._security.identity.whole_server(session):
            store.add_list(session, taken, known)
            for change, items in drafts:
                self._settle(session, change, items)
                store.add_change(session, change, items)
            if before is not None:  # Otherwise nothing changes: it came with the app.
                self._security.audit.record(
                    "catalogue.list_taken",
                    "model_list",
                    taken.id,
                    {
                        "released_on": taken.released_on.isoformat(),
                        "source": source.value,
                        "key": key_id or "",
                        "change_count": len(drafts),
                        "warning_count": sum(change.is_warning for change, _ in drafts),
                    },
                    category=AuditCategory.POLICY_CHANGE,
                    session=session,
                )
            for change, items in drafts:
                self._tell(session, change, items)
        self._put_in_use(taken, known)
        self._load()
        return Taken(
            list=taken,
            is_new=True,
            changes=tuple(change for change, _ in drafts),
            unknown_models=tuple(sorted(news.keys() - known.keys())),
        )

    def _put_in_use(self, taken: TakenList, known: Mapping[str, Terms]) -> None:
        """Terms and dates come from the list. Commits, sizes and files stay those of the app, so
        no list can make a model that is here look like another one."""
        self._newest = taken
        self._current = with_terms(self._installed, known, taken.released_on, taken.edition)
        self._use(self._current)

    def _load(self) -> None:
        with self._security.identity.whole_server(), self._read() as session:
            changes = [one for one in store.changes(session) if one.kind is ChangeKind.TERMS]
            routed: dict[tuple[str, str], list[str]] = {}
            for one in store.items(session):
                if one.affected.kind is ItemKind.ROUTE:
                    key = (one.change_id, one.affected.model_id)
                    routed.setdefault(key, []).append(one.affected.subject_id)
        self._terms_changes = tuple(sorted(changes, key=lambda one: one.found_at))
        routes: dict[tuple[str, str | None], Change] = {}
        for change in self._terms_changes:
            for model_id in change.model_ids:
                found = routed.get((change.id, model_id), [])
                for route_id in (*found, None) if found else ():
                    routes.setdefault((model_id, route_id), change)
        self._routes = routes

    # --- describing a change -------------------------------------------------

    def _describe(self, found: Difference, taken: TakenList) -> tuple[Change, list[Item]]:
        affected = self._reach.of(found)
        is_warning = found.direction is not TermsDirection.MORE_OPEN and not (
            found.kind is ChangeKind.TERMS and is_permissive(found.after)
        )
        # A rule of the user can block a licence that is more open for everybody else.
        is_warning = is_warning or any(one.gets_blocked for one in affected)
        change = Change(
            id=new_id(),
            list_id=taken.id,
            kind=found.kind,
            model_ids=found.model_ids,
            before=found.before,
            after=found.after,
            direction=found.direction,
            is_warning=is_warning,
            takes_back=self._taken_back_by(found),
            found_at=taken.taken_at,
        )
        state = ItemState.OPEN if is_warning else ItemState.NOTED
        items = [
            Item(id=new_id(), change_id=change.id, affected=one, state=state) for one in affected
        ]
        return change, items

    def _taken_back_by(self, found: Difference) -> str | None:
        """The last change of these models, when this one leads back to where they were before."""
        with self._read() as session:
            earlier = store.changes(session)
        for old in earlier:
            if old.kind is found.kind and set(found.model_ids) & set(old.model_ids):
                leads_back = same(found.kind, old.before, found.after)
                return old.id if leads_back and set(found.model_ids) <= set(old.model_ids) else None
        return None

    def _settle(self, session: Session, change: Change, items: Sequence[Item]) -> None:
        """Close the older tasks that this change makes pointless, or asks again."""
        kinds = {one.id: one.kind for one in store.changes(session)}
        asked = {_about(one.affected) for one in items} if change.is_warning else set()
        taken_back, newer = [], []
        for old in store.items(session, OPEN_STATES):
            if kinds[old.change_id] is not change.kind:
                continue
            if old.affected.model_id not in change.model_ids:
                continue
            if change.takes_back is not None:
                taken_back.append(old.id)
            elif _about(old.affected) in asked:
                newer.append(old.id)
        store.settle(session, taken_back, ItemState.TAKEN_BACK, change.found_at)
        store.settle(session, newer, ItemState.NEWER_CHANGE, change.found_at)

    def _tell(self, session: Session, change: Change, items: Sequence[Item]) -> None:
        self._publish(TOPIC_TERMS_CHANGED, {"change_id": change.id})
        if change.is_warning:
            for project_id in sorted({one.affected.project_id or "" for one in items} - {""}):
                self._tell_project(session, change.id, project_id)

    def _tell_project(self, session: Session, change_id: str, project_id: str) -> None:
        waiting = [
            one
            for one in store.items(session, {ItemState.OPEN})
            if one.affected.project_id == project_id
        ]
        self._publish(
            TOPIC_TERMS_CHANGED,
            {"change_id": change_id, "project_id": project_id, "open": len(waiting)},
        )

    # --- what keeps its terms ------------------------------------------------

    def kept_since(self, model_id: str, moment: datetime) -> Change | None:
        """The first change of these terms after a moment. Its `before` counted at that moment."""
        for change in self._terms_changes:
            if model_id in change.model_ids and change.found_at > moment:
                return change
        return None

    def kept_for_route(self, model_id: str, route_id: str | None = None) -> Change | None:
        """The first change that found this route to the model. Its `before` counts for the route.
        Without the ID of a route, any route to the model counts."""
        return self._routes.get((model_id, route_id))

    # --- reading -------------------------------------------------------------

    @property
    def list_in_use(self) -> TakenList:
        with self._lock:
            return self._newest_or_open()

    def is_old(self) -> bool:
        return self._clock().date() - self._current.released_on > OLD_AFTER

    def lists(self) -> list[TakenList]:
        with self._read() as session:
            return store.lists(session)

    def changes(self) -> list[tuple[Change, list[Item]]]:
        """The newest first, each with what it is about."""
        with self._read() as session:
            by_change: dict[str, list[Item]] = {}
            for one in store.items(session):
                by_change.setdefault(one.change_id, []).append(one)
            return [(one, by_change.get(one.id, [])) for one in store.changes(session)]

    def switched_off_soon(self) -> list[SwitchedOffSoon]:
        """Models with a date within 90 days, and those that are switched off already and that
        a model line still uses."""
        today = self._clock().date()
        found = []
        for entry in self._current.entries.values():
            day = entry.retires_on.value
            if day is None or day > today + SOON:
                continue
            names = tuple(line.name for line in self._reach.lines_with(entry.id))
            if day >= today or names:
                found.append(SwitchedOffSoon(model=entry, on=day, line_names=names))
        return sorted(found, key=lambda one: (one.on, one.model.name))

    # --- decisions -----------------------------------------------------------

    def check_again(self, item_id: str) -> Item:
        """Ask once more whether this use is fine, with the terms of today. It closes the task
        only when it is."""
        item, change = self._item(item_id)
        about = item.affected
        model = self._current.entries.get(about.model_id)
        if model is None:
            raise UnknownModelError(about.model_id)
        if change.kind is ChangeKind.RETIREMENT:
            day = model.retires_on.value
            if day is not None and day <= self._clock().date() + SOON:
                raise StillNotAllowedError(
                    f"{model.name} is still switched off on {day.isoformat()}.",
                    next_step="Choose another model, or accept it with a reason.",
                )
        else:
            answer = self._ask(model, about.purpose, about.project_id, about.line_id)
            if not answer.allowed:
                raise StillNotAllowedError(answer.reason, next_step=answer.next_step)
        return self._decide(replace(item, state=ItemState.CHECKED, reason=None))

    def replace_model(self, item_id: str, replacement: ModelEntry | None, reason: str) -> Item:
        """Note that another model takes its place. The app itself changes no route and no line."""
        item, _ = self._item(item_id)
        if item.affected.kind is ItemKind.DATASET:
            raise DecisionNotValidError(
                "A dataset keeps the rows that it has.",
                next_step="Accept it with a reason, or make a new version with another teacher.",
            )
        if replacement is not None:
            if replacement.id == item.affected.model_id:
                raise DecisionNotValidError("This is the model that is to be replaced.")
            about = item.affected
            answer = self._ask(replacement, about.purpose, about.project_id, about.line_id)
            if not answer.allowed:
                raise DecisionNotValidError(answer.reason, next_step="Choose another model.")
        return self._decide(
            replace(
                item,
                state=ItemState.REPLACE,
                reason=_one_line(reason, needed=False),
                replacement_id=replacement.id if replacement else None,
            )
        )

    def accept(self, item_id: str, reason: str, decided_by: str = "") -> Item:
        """Go on as before. For a dataset it needs the name of whoever judged the terms."""
        item, _ = self._item(item_id)
        name = " ".join(decided_by.split())
        if len(name) > 200:
            raise DecisionNotValidError("The name is longer than 200 characters.")
        if item.affected.kind is ItemKind.DATASET and not name:
            raise DecisionNotValidError(
                "Whether rows from before the change may still be used is a legal question.",
                next_step="Ask your counsel, then enter the name of the person who decided.",
            )
        return self._decide(
            replace(item, state=ItemState.ACCEPTED, reason=_one_line(reason, needed=True)), name
        )

    def _item(self, item_id: str) -> tuple[Item, Change]:
        with self._read() as session:
            item = store.item(session, item_id)
            changes = {one.id: one for one in store.changes(session)}
        if item is None:
            raise ItemNotFoundError("This task is not there any more.")
        if item.state in (ItemState.NOTED, ItemState.TAKEN_BACK, ItemState.NEWER_CHANGE):
            raise DecisionNotValidError(
                "There is nothing to decide here.", next_step="Look at the newest change instead."
            )
        return item, changes[item.change_id]

    def _decide(self, item: Item, name: str = "") -> Item:
        who = name or self._security.identity.current().name
        item = replace(item, decided_by=who, decided_at=self._clock())
        if item.state is not ItemState.REPLACE:
            item = replace(item, replacement_id=None)
        about = item.affected
        with self._session() as session:
            store.save_decision(session, item)
            self._security.audit.record(
                "catalogue.change_decided",
                about.kind.value,
                about.subject_id,
                {
                    "decision": item.state.value,
                    "model_id": about.model_id,
                    "purpose": about.purpose.value,
                    "reason": item.reason or "",
                    "decided_by": who,
                    "replacement_id": item.replacement_id or "",
                    "line_id": about.line_id or "",
                },
                category=AuditCategory.APPROVAL,
                project_id=about.project_id,
                session=session,
            )
            if about.project_id:
                self._tell_project(session, item.change_id, about.project_id)
            else:
                self._publish(TOPIC_TERMS_CHANGED, {"change_id": item.change_id})
        return item

    # --- the address ---------------------------------------------------------

    def address(self) -> UpdateAddress | None:
        with self._read() as session:
            return store.address(session)

    def set_address(self, url: str, *, internal: bool = False) -> UpdateAddress:
        """Saving it is the user's yes to this one connection."""
        found = UpdateAddress(url=checked_url(url))
        old = self.address()
        if old is not None and _place(old.url) != _place(found.url):
            self._take_back_permission(old.url)
        host, port = _place(found.url)
        self._security.egress.allow(
            host, port, EgressPurpose.LIST_UPDATE, internal=internal, note=_NOTE
        )
        with self._session() as session:
            self._note_address("catalogue.update_address_set", host, session)
            store.save_address(session, found)
        return found

    def remove_address(self) -> None:
        old = self.address()
        if old is None:
            return
        with self._session() as session:
            self._note_address("catalogue.update_address_removed", _place(old.url)[0], session)
            store.save_address(session, None)
        self._take_back_permission(old.url)

    def _note_address(self, action: str, host: str, session: Session) -> None:
        self._security.audit.record(
            action,
            "model_list_address",
            "address",
            {"host": host},
            category=AuditCategory.POLICY_CHANGE,
            session=session,
        )

    def _take_back_permission(self, url: str) -> None:
        for rule in self._security.egress.rules():
            if (
                (rule.host, rule.port) == _place(url)
                and rule.purpose is EgressPurpose.LIST_UPDATE
                and rule.note == _NOTE
                and not rule.managed
            ):
                self._security.egress.take_back(rule.id)

    def look(self) -> Taken:
        """Ask the address for a newer list. What went wrong is kept, so that the screen can say
        since when the app has heard nothing."""
        address = self.address()
        if address is None:
            raise NoAddressError("The app does not know where newer lists are.")
        try:
            taken = self.take(self._fetch(address.url), ListSource.ADDRESS)
        except CatalogueError as error:
            self._note_look(address, error.detail)
            raise
        self._note_look(address, None)
        return taken

    def look_if_due(self) -> None:
        """For the clock. A problem is on the screen already, so it stops here."""
        address = self.address()
        if address is None:
            return
        if address.looked_at and self._clock() - address.looked_at < LOOK_EVERY:
            return
        try:
            self.look()
        except CatalogueError as error:
            log.info("No newer list of models: %s", error.code)

    def _note_look(self, address: UpdateAddress, problem: str | None) -> None:
        with self._session() as session:
            store.save_address(session, replace(address, looked_at=self._clock(), problem=problem))

    def _fetch(self, url: str) -> bytes:
        host = _place(url)[0]
        try:
            with (
                self._security.egress.client(EgressPurpose.LIST_UPDATE) as http,
                http.stream("GET", url, timeout=_TIMEOUT, follow_redirects=True) as answer,
            ):
                if not answer.is_success:
                    raise UpdateAwayError(f"{host} answers with the error {answer.status_code}.")
                content = bytearray()
                for part in answer.iter_bytes():
                    content += part
                    if len(content) > MAX_BYTES:
                        raise UpdateError("This file is far too large for a list of models.")
                return bytes(content)
        except EgressRefusedError as error:
            raise UpdateAwayError(error.detail, next_step=error.next_step) from error
        except httpx.HTTPError as error:
            raise UpdateAwayError(f"{host} does not answer.") from error


def _about(found: Affected) -> tuple[str, ...]:
    return (found.kind, found.subject_id, found.model_id, found.purpose)


def _place(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    return parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80)


def _one_line(text: str, *, needed: bool) -> str | None:
    text = " ".join(text.split())
    if needed and not text:
        raise DecisionNotValidError(
            "The decision has no reason.", next_step="Write one sentence that says why."
        )
    if len(text) > 300:
        raise DecisionNotValidError("The reason is longer than 300 characters.")
    return text or None
