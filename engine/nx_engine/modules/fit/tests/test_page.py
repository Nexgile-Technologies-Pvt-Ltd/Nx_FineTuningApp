"""The verdict in plain words, as a file, and the overrides around it (#64). Everything is made up."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import timedelta
from html import unescape
from html.parser import HTMLParser

import pytest

from nx_engine.contracts.fit import OVERRIDE_CHANGED, Outcome, Verdict
from nx_engine.contracts.projects import Projects
from nx_engine.core import events, registry
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.fit.tests import samples
from nx_engine.modules.fit.tests.test_estimate import HAIKU
from nx_engine.modules.fit.tests.test_verdict import Check, check, yes  # noqa: F401
from nx_engine.modules.fit.tests.world import URL
from nx_engine.modules.fit.verdict.page import verdict_page
from nx_engine.modules.fit.verdict.rules import RULES


def text(page: str) -> str:
    return re.sub(
        r"\s+", " ", unescape(re.sub(r"<style>.*?</style>|<[^>]+>", " ", page, flags=re.S))
    )


# --- the page itself


@pytest.mark.parametrize("verdict", Verdict)
def test_the_page_says_the_rule_the_fact_and_the_next_step_in_words(verdict: Verdict) -> None:
    saved = samples.samples()[verdict]
    found = saved.verdict
    assert found.verdict is verdict
    page = text(verdict_page(saved, samples.around()))
    for words in (found.headline, found.decided_by.title, found.decided_by.detail):
        assert words in page
    assert found.next_step.text in page
    assert all(one.detail in page for one in found.findings)
    if verdict.is_no:
        assert found.headline.startswith("Do not fine-tune")
        assert found.decided_by.outcome is Outcome.FAILED
        assert re.search(r"\d", found.decided_by.detail), "the number behind the rule"
    # a stable name of the program is never shown
    names = [rule.name for rule in RULES] + [one.value for one in Verdict if "_" in one.value]
    assert not [name for name in names if name in page]
    assert "Sample data" in page
    assert "Sample data" not in text(verdict_page(saved, samples.around(made_up=False)))


def test_the_page_says_what_changed_and_who_overruled_it() -> None:
    saved = samples.saved(
        samples.CHANGES[Verdict.NO_PAYBACK], changed_since=("The price of sample-large changed.",)
    )
    active = samples.override(verdict_id=saved.verdict.id)
    ended = samples.override(id="01900000-0000-7000-8000-000000000201", approver="Sample Earlier")
    page = text(verdict_page(saved, samples.around(overrides=(active, ended), active=active)))
    assert "This answer is out of date The price of sample-large changed." in page
    assert "Sample Approver answers for it until 2026-12-31, because of privacy." in page
    assert "Counts now" in page
    assert "Sample Earlier Privacy These letters must not leave the company." in page
    later = samples.around(newer=samples.DAY + timedelta(days=3))
    page = text(verdict_page(saved, later))
    assert "There is a newer answer It was decided 2026-12-23 at 10:00 UTC." in page
    assert "out of date" not in page


class _Tags(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.found.append((tag, dict(attrs)))


def test_text_from_outside_stays_text_and_the_page_loads_nothing() -> None:
    evil = '<script src="https://example.com"></script><img onerror="x">'
    saved = samples.samples()[Verdict.NO_PAYBACK]
    override = samples.override(approver=evil, reason=evil, verdict_id=saved.verdict.id)
    page = verdict_page(
        saved, samples.around(line=evil, project=evil, overrides=(override,), active=override)
    )
    tags = _Tags()
    tags.feed(page)
    assert not {"script", "img", "link", "a", "iframe"} & {tag for tag, _ in tags.found}
    assert not [name for _, attrs in tags.found for name in attrs if name in ("src", "href")]
    assert evil in unescape(page)


def test_the_samples_of_the_browser_tests_are_what_the_rules_say() -> None:
    assert samples.FILE.read_text(encoding="utf-8") == samples.content(), (
        "Run: uv run python -m nx_engine.modules.fit.tests.samples"
    )


# --- the routes


@pytest.fixture
def no(yes: Check) -> Check:  # noqa: F811
    yes.estimate(replaces=HAIKU)
    assert yes.decide()["verdict"] == "no_payback"
    return yes


def test_an_answer_can_be_saved_as_a_web_page(no: Check) -> None:
    override = no.overrule()
    newest = no.get("/verdicts")[0]
    answer = no.client.get(f"{URL}/verdicts/{newest['id']}/page")
    assert answer.status_code == 200
    assert answer.headers["content-type"] == "text/html; charset=utf-8"
    assert answer.headers["content-disposition"].startswith('attachment; filename="Fit check ')
    page = text(answer.text)
    line = registry.get(Projects).get_line(CLAIMS_LINE_ID)
    assert line.name in page
    assert newest["headline"] in page
    assert f"{override['approver']} answers for it" in page
    # an earlier answer says that it is no longer the newest one
    earlier = no.get("/verdicts")[1]
    page = text(no.client.get(f"{URL}/verdicts/{earlier['id']}/page").text)
    assert "There is a newer answer" in page
    assert "answers for it" not in page
    assert no.client.get(f"{URL}/verdicts/{CLAIMS_LINE_ID}/page").status_code == 404


def test_an_answer_cannot_be_deleted_or_changed(no: Check) -> None:
    newest = no.get("/verdicts")[0]
    for method in ("DELETE", "PUT", "PATCH", "POST"):
        assert no.client.request(method, f"{URL}/verdicts/{newest['id']}").status_code == 405
    assert no.get("/verdicts")[0] == newest


def test_every_screen_of_a_line_can_show_its_override(
    no: Check, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []
    monkeypatch.setattr(events, "publish", lambda topic, data: sent.append(topic))

    def active() -> list[dict[str, str]]:
        url = f"{URL}/overrides/active"
        return list(no.client.get(url, params={"project_id": CLAIMS_PROJECT_ID}).json())

    assert active() == []
    override = no.overrule()
    assert sent.count(OVERRIDE_CHANGED) == 1
    [shown] = active()
    assert (shown["line_id"], shown["approver"]) == (CLAIMS_LINE_ID, override["approver"])
    # a module that starts runs shows the notes, so they say who overruled what
    notes = no.get("/start-check")["notes"]
    assert notes[0].startswith(f"{override['approver']} has overruled the “no” until ")
    ended = no.client.post(f"{URL}/overrides/{override['id']}/end", json={"reason": "Made up."})
    assert ended.status_code == 200
    assert active() == []
    assert sent.count(OVERRIDE_CHANGED) == 2


def test_a_newer_estimate_that_pays_ends_the_override(yes: Check) -> None:  # noqa: F811
    """The answer of the rules was "yes" all the time. Only the estimate stood against it."""
    yes.estimate(replaces=HAIKU)
    override = yes.overrule()
    yes.estimate(replaces=HAIKU)  # still a "no", so it goes on
    assert yes.get("/start-check")["code"] == "overruled"
    yes.estimate()
    assert yes.get("/start-check")["code"] == "fits"
    [kept] = yes.get("/overrides")
    assert (kept["id"], kept["active"]) == (override["id"], False)
    assert kept["closed_because"].startswith("The answer changed: ")


def _all_words() -> Iterator[str]:
    for saved in samples.samples().values():
        yield saved.verdict.headline
        yield saved.verdict.next_step.text


def test_one_example_is_not_called_examples() -> None:
    assert not [words for words in _all_words() if re.search(r"\b1 (more )?\w+s\b", words)]
