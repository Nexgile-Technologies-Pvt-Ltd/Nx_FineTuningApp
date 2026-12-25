"""Reads and writes the tables of the updates. It holds no rules of its own."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import DecisionCode, Purpose
from nx_engine.modules.catalogue.models import ChangeItemRow, ChangeRow, ListRow, UpdateAddressRow
from nx_engine.modules.catalogue.updates.records import (
    Affected,
    Change,
    Item,
    ItemKind,
    ItemState,
    ListSource,
    TakenList,
    UpdateAddress,
)
from nx_engine.modules.catalogue.updates.terms import (
    ChangeKind,
    Terms,
    TermsDirection,
    from_json,
    to_json,
)

_ONLY = "address"


# --- reading -----------------------------------------------------------------

_NEWEST_FIRST = (ListRow.released_on.desc(), ListRow.edition.desc(), ListRow.id.desc())
"""By the day of the list, so that a computer with a wrong clock changes nothing."""


def newest_list(session: Session) -> tuple[TakenList, dict[str, Terms]] | None:
    row = session.scalars(select(ListRow).order_by(*_NEWEST_FIRST)).first()
    if row is None:
        return None
    models = {key: from_json(key, raw) for key, raw in json.loads(row.models).items()}
    return _list(row), models


def lists(session: Session) -> list[TakenList]:
    return [_list(row) for row in session.scalars(select(ListRow).order_by(*_NEWEST_FIRST))]


def changes(session: Session) -> list[Change]:
    """The newest first."""
    query = select(ChangeRow).order_by(ChangeRow.found_at.desc(), ChangeRow.id.desc())
    return [
        Change(
            id=row.id,
            list_id=row.list_id,
            kind=ChangeKind(row.kind),
            model_ids=tuple(json.loads(row.model_ids)),
            before=from_json(row.id, json.loads(row.before)),
            after=from_json(row.id, json.loads(row.after)),
            direction=TermsDirection(row.direction),
            is_warning=row.is_warning,
            takes_back=row.takes_back,
            found_at=row.found_at,
        )
        for row in session.scalars(query)
    ]


def items(session: Session, states: Collection[ItemState] = ()) -> list[Item]:
    query = select(ChangeItemRow).order_by(ChangeItemRow.subject_name, ChangeItemRow.id)
    if states:
        query = query.where(ChangeItemRow.state.in_([state.value for state in states]))
    return [_item(row) for row in session.scalars(query)]


def item(session: Session, item_id: str) -> Item | None:
    row = session.get(ChangeItemRow, item_id)
    return None if row is None else _item(row)


def address(session: Session) -> UpdateAddress | None:
    row = session.get(UpdateAddressRow, _ONLY)
    if row is None:
        return None
    return UpdateAddress(url=row.url, looked_at=row.looked_at, problem=row.problem)


def _list(row: ListRow) -> TakenList:
    return TakenList(
        id=row.id,
        released_on=row.released_on,
        edition=row.edition,
        source=ListSource(row.source),
        key_id=row.key_id,
        taken_at=row.taken_at,
        taken_by=row.taken_by,
    )


def _item(row: ChangeItemRow) -> Item:
    return Item(
        id=row.id,
        change_id=row.change_id,
        affected=Affected(
            kind=ItemKind(row.kind),
            subject_id=row.subject_id,
            subject_name=row.subject_name,
            line_id=row.line_id,
            project_id=row.project_id,
            model_id=row.model_id,
            purpose=Purpose(row.purpose),
            terms_version=row.terms_version,
            before=DecisionCode(row.before_code) if row.before_code else None,
            after=DecisionCode(row.after_code) if row.after_code else None,
            last_used_at=row.last_used_at,
        ),
        state=ItemState(row.state),
        decided_by=row.decided_by,
        decided_at=row.decided_at,
        reason=row.reason,
        replacement_id=row.replacement_id,
    )


# --- writing: each one runs inside a transaction of the service ----------------


def add_list(session: Session, taken: TakenList, models: Mapping[str, Terms]) -> None:
    session.add(
        ListRow(
            id=taken.id,
            released_on=taken.released_on,
            edition=taken.edition,
            source=taken.source.value,
            key_id=taken.key_id,
            models=json.dumps({key: to_json(one) for key, one in models.items()}),
            taken_at=taken.taken_at,
            taken_by=taken.taken_by,
        )
    )


def add_change(session: Session, change: Change, found: Sequence[Item]) -> None:
    session.add(
        ChangeRow(
            id=change.id,
            list_id=change.list_id,
            kind=change.kind.value,
            model_ids=json.dumps(change.model_ids),
            before=json.dumps(to_json(change.before)),
            after=json.dumps(to_json(change.after)),
            direction=change.direction.value,
            is_warning=change.is_warning,
            takes_back=change.takes_back,
            found_at=change.found_at,
        )
    )
    for one in found:
        about = one.affected
        session.add(
            ChangeItemRow(
                id=one.id,
                change_id=one.change_id,
                kind=about.kind.value,
                subject_id=about.subject_id,
                subject_name=about.subject_name,
                line_id=about.line_id,
                project_id=about.project_id,
                model_id=about.model_id,
                purpose=about.purpose.value,
                terms_version=about.terms_version,
                before_code=about.before.value if about.before else None,
                after_code=about.after.value if about.after else None,
                last_used_at=about.last_used_at,
                state=one.state.value,
            )
        )


def settle(session: Session, item_ids: Collection[str], state: ItemState, at: datetime) -> None:
    """A newer list answers these, and nobody has to decide any more."""
    session.execute(
        update(ChangeItemRow)
        .where(ChangeItemRow.id.in_(item_ids))
        .values(state=state.value, decided_at=at)
    )


def save_decision(session: Session, decided: Item) -> None:
    row = session.get_one(ChangeItemRow, decided.id)
    row.state = decided.state.value
    row.decided_by = decided.decided_by
    row.decided_at = decided.decided_at
    row.reason = decided.reason
    row.replacement_id = decided.replacement_id


def save_address(session: Session, found: UpdateAddress | None) -> None:
    if found is None:
        row = session.get(UpdateAddressRow, _ONLY)
        if row is not None:
            session.delete(row)
        return
    session.merge(
        UpdateAddressRow(id=_ONLY, url=found.url, looked_at=found.looked_at, problem=found.problem)
    )
