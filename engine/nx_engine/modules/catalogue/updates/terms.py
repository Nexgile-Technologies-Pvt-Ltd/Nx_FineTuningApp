"""What the catalogue says about the terms of a model, and what is different in a newer list."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum
from typing import Any

from nx_engine.contracts.catalogue import Fact, Licence, LicenceClass, ModelEntry
from nx_engine.modules.catalogue.gate import STRICTNESS
from nx_engine.modules.catalogue.installed import InstalledCatalogue, read_date, read_licence


class ChangeKind(StrEnum):
    TERMS = "terms"
    """A licence of open weights, or the terms of a provider."""

    RETIREMENT = "retirement"
    """The day on which a provider switches a model off."""


class TermsDirection(StrEnum):
    STRICTER = "stricter"
    MORE_OPEN = "more_open"
    OTHER = "other"
    """A new version with the same effect, as far as the catalogue can tell."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Terms:
    """Everything about one model that a newer list may change."""

    weights: Licence | None
    code: Licence | None = None
    further: tuple[Licence, ...] = ()
    retires_on: Fact[date]

    @property
    def licences(self) -> tuple[Licence, ...]:
        return tuple(one for one in (self.weights, self.code, *self.further) if one is not None)


@dataclass(frozen=True, slots=True, kw_only=True)
class Difference:
    """One change. Models with the same change are together, such as all of one provider."""

    kind: ChangeKind
    model_ids: tuple[str, ...]
    before: Terms
    after: Terms

    @property
    def direction(self) -> TermsDirection:
        if self.kind is ChangeKind.RETIREMENT:
            return _compare_dates(self.before.retires_on.value, self.after.retires_on.value)
        return _compare_licences(self.before, self.after)


def terms_of(entry: ModelEntry) -> Terms:
    return Terms(
        weights=entry.weights_licence,
        code=entry.code_licence,
        further=entry.further_terms,
        retires_on=entry.retires_on,
    )


def put(entry: ModelEntry, terms: Terms) -> ModelEntry:
    """The entry with other terms. Everything else stays, above all the commit of its files."""
    return replace(
        entry,
        weights_licence=terms.weights,
        code_licence=terms.code,
        further_terms=terms.further,
        retires_on=terms.retires_on,
    )


def with_terms(
    installed: InstalledCatalogue, known: Mapping[str, Terms], released_on: date, edition: int
) -> InstalledCatalogue:
    """The models of the app with the terms of a list, and with its day."""
    entries = {
        key: put(entry, known[key]) if key in known else entry
        for key, entry in installed.entries.items()
    }
    return replace(installed, entries=entries, released_on=released_on, edition=edition)


def differences(before: Mapping[str, Terms], after: Mapping[str, Terms]) -> list[Difference]:
    """What changed for the models that are in both. When only the day differs on which somebody
    read a page again, nothing changed."""
    found: dict[tuple[ChangeKind, str, str], Difference] = {}

    def add(kind: ChangeKind, model_id: str, old: Terms, new: Terms, key: tuple[str, str]) -> None:
        known = found.get((kind, *key))
        models = (*(known.model_ids if known else ()), model_id)
        found[(kind, *key)] = Difference(kind=kind, model_ids=models, before=old, after=new)

    for model_id in sorted(before.keys() & after.keys()):
        old, new = before[model_id], after[model_id]
        if not same(ChangeKind.TERMS, old, new):
            key = (repr(licences_key(old)), repr(licences_key(new)))
            add(ChangeKind.TERMS, model_id, old, new, key)
        if not same(ChangeKind.RETIREMENT, old, new):
            days = (str(old.retires_on.value), str(new.retires_on.value))
            add(ChangeKind.RETIREMENT, model_id, old, new, days)
    return list(found.values())


def licences_key(terms: Terms) -> tuple[object, ...]:
    """Two terms with the same key say the same. Links, dates and our summary do not count."""
    return (_key(terms.weights), _key(terms.code), tuple(_key(one) for one in terms.further))


def same(kind: ChangeKind, one: Terms, other: Terms) -> bool:
    if kind is ChangeKind.RETIREMENT:
        return one.retires_on.value == other.retires_on.value
    return licences_key(one) == licences_key(other)


def _key(licence: Licence | None) -> tuple[object, ...] | None:
    if licence is None:
        return None
    return (
        licence.name,
        licence.licence_class.value,
        licence.version,
        tuple((condition.id, condition.text) for condition in licence.conditions),
    )


def _compare_licences(before: Terms, after: Terms) -> TermsDirection:
    old, new = _strictness(before), _strictness(after)
    asked = {(c.id, c.text) for one in before.licences for c in one.conditions}
    asks = {(c.id, c.text) for one in after.licences for c in one.conditions}
    if new > old or asks - asked:
        return TermsDirection.STRICTER
    if new < old or asked - asks:
        return TermsDirection.MORE_OPEN
    return TermsDirection.OTHER


def _strictness(terms: Terms) -> int:
    if terms.weights is None:
        return STRICTNESS[LicenceClass.UNKNOWN]
    return max(STRICTNESS[one.licence_class] for one in terms.licences)


def is_permissive(terms: Terms) -> bool:
    return _strictness(terms) == STRICTNESS[LicenceClass.PERMISSIVE]


def _compare_dates(before: date | None, after: date | None) -> TermsDirection:
    if after is None or (before is not None and after > before):
        return TermsDirection.MORE_OPEN
    return TermsDirection.STRICTER


# --- as text in the database -------------------------------------------------


def to_json(terms: Terms) -> dict[str, Any]:
    """The same words as in the catalogue file, so that one reader is enough."""
    found: dict[str, Any] = {
        "weights": _licence(terms.weights),
        "code": _licence(terms.code),
        "further": [_licence(one) for one in terms.further],
    }
    day = terms.retires_on
    if day != Fact():
        found["retires_on"] = {
            "value": day.value.isoformat() if day.value else None,
            "source_url": day.source_url,
            "read_on": day.read_on.isoformat() if day.read_on else None,
            "note": day.note,
        }
    return found


def from_json(where: str, raw: Mapping[str, Any]) -> Terms:
    def read(one: Mapping[str, Any] | None) -> Licence | None:
        return None if one is None else read_licence(where, one)

    return Terms(
        weights=read(raw["weights"]),
        code=read(raw["code"]),
        further=tuple(read_licence(where, one) for one in raw["further"]),
        retires_on=read_date(where, raw.get("retires_on")),
    )


def _licence(licence: Licence | None) -> dict[str, Any] | None:
    if licence is None:
        return None
    return {
        "name": licence.name,
        "class": licence.licence_class.value,
        "version": licence.version,
        "url": licence.url,
        "read_on": licence.read_on.isoformat(),
        "summary": licence.summary,
        "conditions": [
            {"id": one.id, "text": one.text, "source_url": one.source_url}
            for one in licence.conditions
        ],
    }


def of_all(entries: Iterable[ModelEntry]) -> dict[str, Terms]:
    return {entry.id: terms_of(entry) for entry in entries}
