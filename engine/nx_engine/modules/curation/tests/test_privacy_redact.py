"""Removing finds, steady stand-ins, and the way back to the original text."""

from __future__ import annotations

from itertools import pairwise

import pytest
from hypothesis import given
from hypothesis import strategies as st

from nx_engine.modules.curation.privacy.detect import Detector, join_overlaps
from nx_engine.modules.curation.privacy.redact import RedactedText, harmed_ranges, redact
from nx_engine.modules.curation.privacy.rules import PrivacyAction, PrivacyRules
from nx_engine.modules.curation.privacy.types import DataType, Finding

KEY = b"made-up project key for the tests"


def run(text: str, key: bytes = KEY, **actions: PrivacyAction) -> RedactedText:
    rules = PrivacyRules(actions=actions)
    return redact(text, Detector(rules).find(text), rules, key)


def test_labels() -> None:
    result = run("Ask Mara Beispiel at mara@example.com or mara@example.com.")
    assert result.text == "Ask [PERSON] at [EMAIL] or [EMAIL]."
    assert result.counts == {"email": 2, "person": 1}
    assert result.hold_for == ()


def test_keep_and_hold() -> None:
    result = run(
        "Mara Beispiel, 219-09-9999, 10.2.3.4",
        ip_address=PrivacyAction.KEEP,
        id_number=PrivacyAction.HOLD,
    )
    assert result.text == "[PERSON], [ID_NUMBER], 10.2.3.4"
    assert result.hold_for == ("id_number",)
    assert result.kept == {"ip_address": 1}


# ---- The same person gets the same stand-in across documents ------------------------------


def stand_ins(text: str, key: bytes = KEY) -> list[str]:
    result = run(
        text,
        key,
        person=PrivacyAction.STAND_IN,
        email=PrivacyAction.STAND_IN,
        phone=PrivacyAction.STAND_IN,
    )
    return [result.text[item.start : item.end] for item in result.replacements]


def test_same_person_same_stand_in_across_documents() -> None:
    [first] = stand_ins("Mara Beispiel wrote the policy.")
    texts = [
        "The visit by Mara Beispiel is on Monday.",
        "Beispiel, Mara (claims)",
        "We thank Dr. Mara Beispiel for the visit.",
        "MARA BEISPIEL",
    ]
    for text in texts:
        assert stand_ins(text) == [first], text
    assert first.startswith("[PERSON ")
    assert "Mara" not in first


def test_a_short_form_follows_the_full_name_in_the_same_document() -> None:
    full, title, given_name = stand_ins("Mara Beispiel came. Ms Beispiel left. Mara slept.")
    assert full == title == given_name


def test_a_short_form_that_fits_two_people_gets_its_own_stand_in() -> None:
    mara, tobias, unclear = stand_ins("Mara Beispiel and Tobias Beispiel came. Mr Beispiel left.")
    assert len({mara, tobias, unclear}) == 3


def test_spaces_and_signs_do_not_change_a_stand_in() -> None:
    [first] = stand_ins("Call +49 30 5550100 now")
    assert stand_ins("Call +49-30-5550100 now") == [first]
    assert stand_ins("Call +49 30 5550101 now") != [first]


def test_another_project_gets_other_stand_ins() -> None:
    assert stand_ins("Mara Beispiel") != stand_ins("Mara Beispiel", b"the key of another project")


def test_stand_ins_need_a_key() -> None:
    with pytest.raises(ValueError, match="key"):
        stand_ins("Mara Beispiel", b"")


# ---- Corner case: removing a value makes the sentence useless ------------------------------


def test_flags_a_sentence_that_lost_its_meaning() -> None:
    result = run("The rule is simple. Call Mara Beispiel, +49 30 5550100. Then wait an hour.")
    assert [result.text[a:b].strip() for a, b in harmed_ranges(result)] == [
        "Call [PERSON], [PHONE]."
    ]


def test_a_sentence_with_enough_words_is_not_flagged() -> None:
    result = run("The branch sends each claim above 5,000 euros to Mara Beispiel within a week.")
    assert harmed_ranges(result) == ()
    assert harmed_ranges(run("Nothing to remove here.")) == ()


# ---- Positions ------------------------------------------------------------------------


@st.composite
def text_and_finds(draw: st.DrawFn) -> tuple[str, tuple[Finding, ...]]:
    text = draw(st.text(min_size=1, max_size=80))
    finds = draw(
        st.lists(
            st.tuples(
                st.integers(0, len(text) - 1),
                st.integers(1, 12),
                st.sampled_from(list(DataType)),
            ),
            max_size=6,
        )
    )
    found = [Finding(a, min(len(text), a + n), str(t), "test") for a, n, t in finds]
    return text, tuple(join_overlaps(found))


@given(text_and_finds())
def test_everything_outside_the_finds_stays_and_maps_back(
    case: tuple[str, tuple[Finding, ...]],
) -> None:
    text, found = case
    assert all(a.end <= b.start for a, b in pairwise(found))
    result = redact(text, found, PrivacyRules())
    assert len(result.replacements) == len(found)
    assert result.to_source(0, len(result.text)) == (0, len(text))
    inside = {place for item in found for place in range(item.start, item.end)}
    for place in range(len(text)):
        new = result.from_source(place)
        if place not in inside:
            assert result.text[new] == text[place]
            assert result.to_source(new, new + 1) == (place, place + 1)
    for item, change in zip(found, result.replacements, strict=True):
        assert result.to_source(change.start, change.end) == (item.start, item.end)
        assert result.to_source(change.start + 1, change.end - 1) == (item.start, item.end)


@given(st.text(max_size=200))
def test_no_text_breaks_the_detectors(text: str) -> None:
    rules = PrivacyRules()
    found = Detector(rules).find(text)
    assert all(0 <= item.start < item.end <= len(text) for item in found)
    redact(text, found, rules)
