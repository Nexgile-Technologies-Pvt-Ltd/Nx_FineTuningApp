"""The report on what was missed, and the recall on the made-up fixture texts."""

from __future__ import annotations

import pytest

from nx_engine.modules.curation.privacy.detect import Detector
from nx_engine.modules.curation.privacy.measure import (
    Mark,
    RecallReport,
    SampleDocument,
    measure,
    wilson,
)
from nx_engine.modules.curation.privacy.rules import PrivacyRules

from .privacy_samples import load_all, read_marked

DETECTOR = Detector(PrivacyRules())


def report(*marked: str) -> RecallReport:
    return measure([read_marked(f"doc-{n}", text, "en") for n, text in enumerate(marked)], DETECTOR)


def test_counts_found_missed_and_false_hits() -> None:
    result = report(
        "Ask ⟦person|Mara Beispiel⟧ at ⟦email|mara@example.com⟧. ⟦person|Qwx⟧ knows.",
        "The host 10.2.3.4 is down.",
    )
    person = result.result("person")
    assert person is not None
    assert (person.marked, person.found, person.recall) == (2, 1, 0.5)
    [miss] = result.misses
    assert (miss.document_id, miss.type, miss.partly_found) == ("doc-0", "person", False)
    host = result.result("ip_address")
    assert host is not None
    assert (host.marked, host.false_hits, host.recall) == (0, 1, None)
    assert [hit.rule for hit in result.false_hits] == ["ipv4"]


def test_a_type_without_a_sample_is_not_measured() -> None:
    result = report("Ask ⟦person|Mara Beispiel⟧.")
    email = result.result("email")
    assert email is not None
    assert email.recall is None
    assert email.recall_range is None
    assert "email" in result.not_measured
    assert "person" not in result.not_measured


def test_an_empty_sample_measures_nothing() -> None:
    result = measure([], DETECTOR)
    assert result.documents == 0
    assert set(result.not_measured) == set(PrivacyRules().types())


def test_half_a_value_counts_as_missed() -> None:
    text = "Ask Mara Beispiel qwx today."
    end = text.index(" today")
    sample = SampleDocument("a", text, (Mark(4, end, "person"),), "en")
    [miss] = measure([sample], DETECTOR).misses
    assert miss.partly_found


def test_a_value_under_another_label_is_found_and_reported() -> None:
    result = report("Write ⟦person|mara@example.com⟧ today.")
    person = result.result("person")
    assert person is not None
    assert (person.found, person.found_as_other_type) == (1, 1)


def test_a_value_split_across_lines_is_found_or_counted_as_missed() -> None:
    result = report("⟦email|mara@exam-\nple.com⟧ and ⟦person|Qw\nxz⟧")
    email, person = result.result("email"), result.result("person")
    assert email is not None
    assert person is not None
    assert (email.found, person.found, person.marked) == (1, 0, 1)


def test_a_small_sample_gives_a_wide_range() -> None:
    low, high = wilson(10, 10)
    assert low == pytest.approx(0.722, abs=0.001)
    assert high == pytest.approx(1.0)
    assert wilson(0, 10)[1] == pytest.approx(0.278, abs=0.001)


# ---- The fixture texts. The numbers are published in docs/decisions/E10.3.md. --------------

#: Lowest recall that a change may leave behind, on the texts the rules were built with.
FLOOR = {
    "person": 0.85,
    "email": 1.0,
    "phone": 0.9,
    "address": 1.0,
    "date_of_birth": 1.0,
    "id_number": 1.0,
    "bank_account": 1.0,
    "payment_card": 1.0,
    "ip_address": 1.0,
    "password": 1.0,
    "access_key": 1.0,
}


def test_recall_on_the_fixture_does_not_fall() -> None:
    result = measure(load_all(), DETECTOR)
    for type, floor in FLOOR.items():
        row = result.result(type)
        assert row is not None
        assert row.recall is not None
        assert row.recall >= floor, type
    assert not result.false_hits


def test_recall_on_texts_the_rules_were_not_written_for() -> None:
    result = measure(load_all("second"), DETECTOR)
    person = result.result("person")
    assert person is not None
    assert person.recall is not None
    assert person.recall >= 0.8
    for type in ("email", "address", "bank_account", "password", "access_key"):
        row = result.result(type)
        assert row is not None
        assert row.recall == 1.0, type
