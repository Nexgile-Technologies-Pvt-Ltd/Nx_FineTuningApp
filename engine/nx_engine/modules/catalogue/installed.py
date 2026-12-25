"""Reads the catalogue file that is installed with the app.

The file holds the facts with their links and dates. Nothing here goes online, so the
catalogue works offline and can always say how old it is.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from importlib import resources
from typing import Any

from nx_engine.contracts.catalogue import (
    Fact,
    Licence,
    LicenceClass,
    LicenceCondition,
    ModelArchitecture,
    ModelEntry,
    ModelKind,
    ModelUse,
)
from nx_engine.modules.catalogue.records import Rule, RuleEffect, RuleField, Scope

FORMAT = 1
_WORDS = re.compile(r"[a-z]+")


class CatalogueFileError(ValueError):
    """The file cannot be used. The message names the entry and the field."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RestrictedFamily:
    """A family of hosted models that people reach under many names."""

    name: str
    words: tuple[str, ...]
    terms: Licence


@dataclass(frozen=True, kw_only=True)
class InstalledCatalogue:
    released_on: date
    edition: int = 1
    """Which list of that day it is, so that a second one on the same day counts as newer."""

    entries: Mapping[str, ModelEntry]
    default_teachers: tuple[str, ...]
    default_embedding: str
    default_rules: tuple[Rule, ...]
    families: tuple[RestrictedFamily, ...]

    @cached_property
    def _names(self) -> Mapping[str, str]:
        names: dict[str, str] = {}
        for entry in self.entries.values():
            for name in (entry.id, entry.repository, *entry.aliases):
                if name is not None:
                    names[name.casefold()] = entry.id
        return names

    def resolve(self, name: str) -> str | None:
        """The ID behind an ID, an alias or a repository name. None when nobody knows it."""
        return self._names.get(name.strip().casefold())

    def family_of(self, name: str) -> RestrictedFamily | None:
        """The restricted family that an unknown name seems to belong to."""
        words = _WORDS.findall(name.casefold())
        for family in self.families:
            if any(word.startswith(family.words) for word in words):
                return family
        return None


def load_installed() -> InstalledCatalogue:
    text = resources.files(__package__).joinpath("data", "catalogue.json").read_text("utf-8")
    return read_catalogue(json.loads(text))


def read_catalogue(data: Mapping[str, Any]) -> InstalledCatalogue:
    """Turn the parsed file into entries. Refuses anything it does not understand."""
    if data.get("format") != FORMAT:
        raise CatalogueFileError(
            f"This catalogue file has format {data.get('format')}, and the app reads {FORMAT}."
        )
    terms = {key: read_licence(key, value) for key, value in data["terms"].items()}
    entries: dict[str, ModelEntry] = {}
    for raw in data["models"]:
        entry = _entry(raw, data["publishers"], terms)
        if entry.id in entries:
            raise CatalogueFileError(f"“{entry.id}” is in the catalogue twice.")
        entries[entry.id] = entry
    released_on = date.fromisoformat(data["released_on"])
    for name in (*data["default_teachers"], data["default_embedding"]):
        if name not in entries:
            raise CatalogueFileError(f"The default model “{name}” is not in the catalogue.")
    return InstalledCatalogue(
        released_on=released_on,
        edition=int(data.get("edition", 1)),
        entries=entries,
        default_teachers=tuple(data["default_teachers"]),
        default_embedding=data["default_embedding"],
        default_rules=tuple(
            Rule(
                id=raw["id"],
                effect=RuleEffect(raw["effect"]),
                field=RuleField(raw["field"]),
                value=raw["value"],
                reason=raw["reason"],
                scope=Scope.workspace(),
                built_in=True,
            )
            for raw in data["default_rules"]
        ),
        families=tuple(
            RestrictedFamily(name=raw["name"], words=tuple(raw["words"]), terms=terms[raw["terms"]])
            for raw in data["restricted_families"]
        ),
    )


def _entry(
    raw: Mapping[str, Any], publishers: Mapping[str, Any], terms: Mapping[str, Licence]
) -> ModelEntry:
    where = raw["id"]
    try:
        publisher = publishers[raw["publisher"]]
        parameters: Fact[int] = _fact(where, raw.get("parameters"))
        licence = terms[raw["terms"]] if "terms" in raw else raw.get("weights_licence")
        return ModelEntry(
            id=where,
            name=raw["name"],
            kind=ModelKind(raw["kind"]),
            use=ModelUse(raw["use"]),
            provider=raw.get("provider"),
            publisher=_fact(where, publisher["name"]),
            origin_country=_fact(where, publisher["country"]),
            parameters=parameters,
            active_parameters=(
                _fact(where, raw["active_parameters"]) if "active_parameters" in raw else parameters
            ),
            context_length=_fact(where, raw.get("context_length")),
            download_bytes=_fact(where, raw.get("download_bytes")),
            gpu_need=_fact(where, raw.get("gpu_need")),
            max_output_tokens=_fact(where, raw.get("max_output_tokens")),
            architecture=_architecture(raw.get("architecture")),
            weights_licence=(
                licence
                if licence is None or isinstance(licence, Licence)
                else read_licence(where, licence)
            ),
            code_licence=(
                read_licence(where, raw["code_licence"]) if raw.get("code_licence") else None
            ),
            further_terms=tuple(terms[key] for key in raw.get("further_terms", ())),
            repository=raw.get("repository"),
            revision=raw.get("revision"),
            aliases=tuple(raw.get("aliases", ())),
            trained_on_restricted_output=_fact(where, raw.get("trained_on_restricted_output")),
            retires_on=read_date(where, raw.get("retires_on")),
        )
    except (KeyError, TypeError, ValueError) as error:
        if isinstance(error, CatalogueFileError):
            raise
        raise CatalogueFileError(f"The entry “{where}” cannot be read: {error!r}") from error


def _fact(where: str, raw: Mapping[str, Any] | None) -> Fact[Any]:
    """A known value needs a link and a date. A missing one stays "unknown"."""
    if raw is None:
        return Fact()
    if raw["value"] is not None and not (raw.get("source_url") and raw.get("read_on")):
        raise CatalogueFileError(f"A fact of “{where}” has no link or no date.")
    return Fact(
        value=raw["value"],
        source_url=raw.get("source_url"),
        read_on=date.fromisoformat(raw["read_on"]) if raw.get("read_on") else None,
        note=raw.get("note"),
    )


def read_date(where: str, raw: Mapping[str, Any] | None) -> Fact[date]:
    fact = _fact(where, raw)
    return Fact(
        value=date.fromisoformat(fact.value) if fact.value else None,
        source_url=fact.source_url,
        read_on=fact.read_on,
        note=fact.note,
    )


def read_licence(where: str, raw: Mapping[str, Any]) -> Licence:
    try:
        return Licence(
            name=raw["name"],
            licence_class=LicenceClass(raw["class"]),
            version=raw["version"],
            url=raw["url"],
            read_on=date.fromisoformat(raw["read_on"]),
            summary=raw.get("summary", ""),
            conditions=_conditions(raw.get("conditions", ())),
        )
    except (KeyError, ValueError) as error:
        raise CatalogueFileError(f"The licence of “{where}” cannot be read: {error!r}") from error


def _conditions(raw: Sequence[Mapping[str, str]]) -> tuple[LicenceCondition, ...]:
    return tuple(
        LicenceCondition(id=item["id"], text=item["text"], source_url=item["source_url"])
        for item in raw
    )


def _architecture(raw: Mapping[str, Any] | None) -> ModelArchitecture | None:
    if raw is None:
        return None
    return ModelArchitecture(**{**raw, "read_on": date.fromisoformat(raw["read_on"])})
