"""Finds out which licence an imported model has, from its description and its licence text.

The app only recognises the unchanged text of a few licences. Everything else counts as a
licence with limits: a person has to read and approve it, and even then the model may not teach.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from nx_engine.contracts.catalogue import Licence, LicenceClass, LicenceCondition

APPROVED_BY_THE_CUSTOMER = "licence-approved"
"""The condition that a person confirms for a licence that the app does not know."""

_FRONT_MATTER = re.compile(r"\A\ufeff?---\s*\n(.*?)\n---\s*(\n|\Z)", re.DOTALL)


@dataclass(frozen=True, slots=True)
class _Known:
    name: str
    version: str
    card_names: tuple[str, ...]
    """How model cards on Hugging Face name it."""

    begins: str
    ends: str
    digest: str
    """SHA-256 of the words from `begins` to `ends`, in small letters and without other signs."""

    summary: str = "The licence sets no limit on training with the model's output."


KNOWN = (
    _Known(
        name="Apache-2.0",
        version="2.0",
        card_names=("apache-2.0",),
        begins="terms and conditions for use reproduction and distribution",
        ends="end of terms and conditions",
        digest="d8221a4f10c01c6fa5390685929a5ce31d7264a024162fd3dd4d805c57ce0f43",
    ),
    _Known(
        name="MIT",
        version="unchanged MIT text",
        card_names=("mit",),
        begins="permission is hereby granted free of charge to any person obtaining a copy",
        ends="or other dealings in the software",
        digest="0cf21bdfd1964a97a8615e128534845826afbc887edc95aa5c925cbf64386b5c",
    ),
    _Known(
        name="OpenMDW-1.1",
        version="1.1",
        card_names=("openmdw-1.1",),
        begins="openmdw license agreement version 1 1",
        ends="use thereof or other dealings therein",
        digest="28510ebcc3e07e1e872d9ae99c5310039d446b46bcfed448148495c05e42a7d0",
        summary="The licence says that it sets no restriction on any use of the outputs.",
    ),
)
_MOST_WORDS_AROUND = 260
"""The appendix of the Apache licence has about 190 words, and a title with names a few more."""

_SETS_TERMS = frozenset(
    [
        "additional",
        "restriction",
        "restrictions",
        "restricted",
        "prohibited",
        "commercial",
        "noncommercial",
        "must",
        "shall",
        "revenue",
        "exceeds",
        "notwithstanding",
        "addendum",
        "supplemental",
    ]
)
"""Words that do not stand around an unchanged licence text, and do stand in added terms."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LicenceFound:
    """What the files say. `licence` is None when they say nothing."""

    licence: Licence | None
    note: str
    """How the app came to this answer, in one sentence."""


def words_of(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def recognise(text: str) -> _Known | None:
    """The licence whose complete, unchanged text this is."""
    words = words_of(text)
    for known in KNOWN:
        start = words.find(known.begins)
        if start < 0:
            continue
        stop = words.find(known.ends, start) + len(known.ends)
        body = words[start:stop]
        around = f"{words[:start]} {words[stop:]}".split()
        if (
            hashlib.sha256(body.encode()).hexdigest() == known.digest
            and len(around) <= _MOST_WORDS_AROUND
            and not _SETS_TERMS.intersection(around)
        ):
            return known
    return None


def read_card(text: str) -> dict[str, str]:
    """The simple `name: value` lines at the top of a model card. Nothing more is needed here."""
    match = _FRONT_MATTER.match(text)
    if match is None:
        return {}
    found = {}
    for line in match[1].splitlines():
        name, colon, value = line.partition(":")
        if colon and re.fullmatch(r"[a-z_]+", name) and value.strip():
            found[name] = value.strip().strip("\"'")
    return found


def find_licence(
    texts: Sequence[tuple[str, str]],
    card: Mapping[str, Any],
    *,
    link: str,
    commit: str | None,
    read_on: date,
    said: str | None = None,
) -> LicenceFound:
    """`texts` are the licence files with their names. `card` is the head of the model card.
    `said` is what the user wrote about a model whose files name no licence."""
    if commit:
        version = f"as published at commit {commit[:12]}"
    elif texts:
        whole = "\0".join(text for _, text in texts)
        version = f"text {hashlib.sha256(whole.encode()).hexdigest()[:12]}"
    else:
        version = f"as named on {read_on.isoformat()}"
    named = str(card.get("license") or "").strip()
    own_name = str(card.get("license_name") or "").strip()
    by_card = next((known for known in KNOWN if named.lower() in known.card_names), None)
    by_text = [(name, recognise(text)) for name, text in texts if is_main_text(name)]
    same = {known.name for _, known in by_text if known is not None}

    if by_text and all(known is not None for _, known in by_text) and len(same) == 1:
        text_name, known = by_text[0]
        assert known is not None
        if not named or by_card is known or named.lower() == "other":
            return LicenceFound(
                licence=_permissive(known, f"{link}{text_name}", read_on),
                note=f"“{text_name}” is the unchanged text of {known.name}.",
            )
    elif not by_text and by_card is not None:
        return LicenceFound(
            licence=_permissive(by_card, f"{link}README.md", read_on),
            note=f"The model card names {by_card.name}. There is no file with the licence text.",
        )
    if not by_text and not named and not said:
        return LicenceFound(licence=None, note="The files name no licence.")
    name = own_name or (named if named.lower() != "other" else "") or said or "Own licence"
    where = by_text[0][0] if by_text else "README.md"
    if by_card is not None and by_text:
        note = (
            f"The model card names {by_card.name}, and “{where}” says something else. "
            "The text counts, so read it."
        )
        name = f"Changed or added terms in {where}"
    elif said and not named and not by_text:
        note = "The files name no licence. This name comes from the person who imports the model."
    else:
        note = "The app does not know this licence, so a person has to read it."
    return LicenceFound(
        licence=_with_limits(name[:120], f"{link}{where}", version, read_on), note=note
    )


def is_main_text(name: str) -> bool:
    """Whether this file is the licence itself, and not a notice or a usage policy beside it."""
    return re.match(r"(licen[cs]e|copying)", name, re.IGNORECASE) is not None


def _permissive(known: _Known, link: str, read_on: date) -> Licence:
    return Licence(
        name=known.name,
        licence_class=LicenceClass.PERMISSIVE,
        version=known.version,
        url=link,
        read_on=read_on,
        summary=known.summary,
    )


def _with_limits(name: str, link: str, version: str, read_on: date) -> Licence:
    return Licence(
        name=name,
        licence_class=LicenceClass.RESTRICTED,
        version=version,
        url=link,
        read_on=read_on,
        summary="The app does not know this licence. Until a legal approval is attached, the "
        "answers of this model may not become training data.",
        conditions=(
            LicenceCondition(
                id=APPROVED_BY_THE_CUSTOMER,
                text="Our company has read this licence and approved the use of this model.",
                source_url=link,
            ),
        ),
    )
