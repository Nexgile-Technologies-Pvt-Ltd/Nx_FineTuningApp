"""The answer of the fit check is worked out again when what it rests on has changed (#66).

All models, volumes, prices and people that are not in the price book are made up.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.catalogue import Catalogue, Fact, ModelKind
from nx_engine.contracts.fit import LINE_CHECKED, Verdict
from nx_engine.contracts.pricing import Pricing
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import VersionStatus
from nx_engine.contracts.security import THE_APP, AuditFilter, Security
from nx_engine.core import events, registry
from nx_engine.fakes.catalogue import make_model
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID, FakeRegistry
from nx_engine.fakes.router import FakeRouter
from nx_engine.modules.fit.service import FitService
from nx_engine.modules.fit.tests.test_estimate import HAIKU, OPUS, import_use, inputs
from nx_engine.modules.fit.tests.test_verdict import Check
from nx_engine.modules.fit.tests.world import URL, Here, Options, forget


class Watched(Check):
    """A line that is worth tuning, and a clock that a test can move."""

    def __init__(self, options: Options) -> None:
        super().__init__(options)
        self.now = datetime.now(UTC)
        self.service: FitService = forget()
        self.service._now = self.service.usage._now = lambda: self.now
        self.versions: FakeRegistry | None = None
        self.router: FakeRouter | None = None
        self.rebuild()

    def rebuild(self) -> None:
        """Take the neighbours again. Of the registry and the gateway only what the test gives."""
        forget()
        self.service.watch._versions = lambda: self.versions
        self.service.watch._gateway = lambda: self.router

    def price(
        self, blended: str, model: dict[str, str] = OPUS, *, days_from_now: int = 0
    ) -> dict[str, Any]:
        """Enter a new price, the same for input and output, so that every mix costs the same."""
        at = self.now + timedelta(days=days_from_now)
        old = registry.get(Pricing).price(model["model"], model["path"], at).require()
        day, today = str(at.date()), str(self.now.date())
        answer = self.client.post(
            "/api/v1/pricing/prices",
            json={
                "item": model["model"],
                "path": model["path"],
                "currency": "USD",
                "starts_on": day,
                "read_on": today,
                "source_note": "Made up",
                "rates": [{"input": blended, "output": blended}],
                "replace_id": old.id if str(old.starts_on) == day else None,
                "reason": "Made up",
            },
        )
        assert answer.status_code == 201, answer.text
        return dict(answer.json())

    def look(self, days: int = 0) -> list[dict[str, Any]]:
        """Let days pass, look as the app does every hour, and return all checks."""
        self.now += timedelta(days=days)
        self.service.watch.look()
        return self.checks()

    def checks(self) -> list[dict[str, Any]]:
        return list(self.get("/checks"))

    def watch(self) -> dict[str, Any]:
        return dict(self.get("/watch"))

    def alerts(self) -> list[dict[str, Any]]:
        answer = self.client.get(f"{URL}/alerts", params={"project_id": CLAIMS_PROJECT_ID})
        return list(answer.json())

    def answers(self) -> list[str]:
        return [one["verdict"] for one in self.get("/verdicts")]

    def freeze(self, reason: str = "") -> Any:
        body = {"line_id": CLAIMS_LINE_ID, "reason": reason}
        return self.client.post(f"{URL}/baselines", json=body)

    def go_live(self) -> FakeRegistry:
        """A made-up tuned version answers real users."""
        self.versions = FakeRegistry()
        live = self.versions.live(CLAIMS_LINE_ID)
        assert live is not None and live.id == LIVE_VERSION_ID
        return self.versions


def worth_tuning(line: Watched) -> Watched:
    """2 billion tokens a month at 7.20 USD against two H100, so the answer is yes."""
    line.price("7.20")
    line.test()
    line.estimate()
    assert line.decide()["verdict"] == "fine_tune"
    return line


@pytest.fixture
def new(options: Options) -> Watched:
    """Without an answer."""
    return Watched(options)


@pytest.fixture
def line(new: Watched) -> Watched:
    return worth_tuning(new)


# --- a new check


def test_a_price_cut_starts_a_new_check_on_the_day_it_counts(line: Watched) -> None:
    assert line.look() == []
    line.price("1.00", days_from_now=1)
    assert line.look() == []  # the new price counts from tomorrow
    [check] = line.look(days=1)
    assert (check["answer_before"], check["answer"]) == ("fine_tune", "no_payback")
    [change] = check["changes"]
    assert change["text"] == (
        "The price of claude-opus-5-6 fell by 86%, from 7.20 USD for 1M tokens to 1.00 USD for 1M "
        "tokens."
    )
    assert (check["by_hand"], check["problem"], check["advice"]) == (False, None, None)
    assert line.answers() == ["no_payback", "fine_tune"]
    assert line.get("/verdicts")[0]["id"] == check["verdict_id"]
    assert line.get("/estimates")["items"][0]["id"] == check["estimate_id"]
    assert line.get("/start-check")["code"] == "verdict_is_no"
    assert len(line.look(days=1)) == 1  # the same price does not start another one


def test_the_log_says_that_the_app_did_it_by_itself(line: Watched) -> None:
    line.price("1.00")
    line.look()
    audit = registry.get(Security).audit
    for action in ("fit.line_checked", "fit.verdict_decided", "fit.estimate_saved"):
        entry = audit.search(AuditFilter(action=action)).entries[0]
        assert entry.actor == THE_APP, action
    assert entry.project_id == CLAIMS_PROJECT_ID


@pytest.mark.parametrize(("price", "checks"), [("6.48", 0), ("7.92", 0), ("6.47", 1), ("7.93", 1)])
def test_only_a_change_by_more_than_the_limit_counts(
    line: Watched, price: str, checks: int
) -> None:
    line.price(price)
    assert len(line.look()) == checks
    [value] = [one for one in line.watch()["values"] if one["about"] == "replaced_price"]
    assert value["counts"] is False  # either it is small, or the answer has it now
    assert line.answers()[0] == "fine_tune"


def test_small_steps_add_up(line: Watched) -> None:
    line.price("6.80")
    assert line.look() == []
    line.price("6.40")
    [check] = line.look()
    assert "fell by 11%, from 7.20 USD" in check["changes"][0]["text"]


def test_a_project_can_set_its_own_limit(line: Watched) -> None:
    url, params = f"{URL}/watch/limit", {"project_id": CLAIMS_PROJECT_ID}
    assert line.client.get(url, params=params).json() == {"change_percent": 10}
    changed = line.client.post(url, json={**params, "change_percent": 50})
    assert changed.json() == {"change_percent": 50}
    assert line.watch()["limit_percent"] == 50
    line.price("4.00")
    assert line.look() == []
    line.price("3.00")
    assert len(line.look()) == 1
    assert line.client.post(url, json={**params, "change_percent": 0}).status_code == 422
    entries = registry.get(Security).audit.search(AuditFilter(action="fit.watch_changed"))
    assert len(entries.entries) == 1


def test_a_mistake_that_is_corrected_leaves_two_checks_and_no_alert(line: Watched) -> None:
    line.price("1.00")
    line.look()
    [alert] = line.alerts()
    assert alert["headline"] == "The answer is “No payback” now"
    line.price("7.20")
    second, first = line.look()
    assert (first["answer"], second["answer"]) == ("no_payback", "fine_tune")
    assert "rose by 620%" in second["changes"][0]["text"]
    assert line.answers() == ["fine_tune", "no_payback", "fine_tune"]
    assert line.alerts() == []


def test_an_alert_comes_once_and_ends_when_somebody_has_seen_it(line: Watched) -> None:
    line.price("1.00")
    [check] = line.look()
    [alert] = line.alerts()
    assert (alert["check_id"], alert["line_id"]) == (check["id"], CLAIMS_LINE_ID)
    assert "The answer was “Fine-tune”, and it is “No payback” now." in alert["detail"]
    line.price("0.80")
    newest, _ = line.look()
    [alert] = line.alerts()  # still one, about the newest check
    assert alert["check_id"] == newest["id"]
    url = f"{URL}/checks/{newest['id']}/seen"
    seen = line.client.post(url, json={"note": "We stop here."}).json()
    assert (seen["note"], seen["seen_at"] is not None) == ("We stop here.", True)
    assert line.alerts() == []
    assert all(one["seen_at"] for one in line.checks())
    line.price("0.60")
    assert len(line.look()) == 3
    assert line.alerts() == []  # the same answer as the one that somebody has seen
    assert line.client.post(f"{URL}/checks/{CLAIMS_LINE_ID}/seen", json={}).status_code == 404


def test_whoever_decides_by_hand_has_seen_the_alert(line: Watched) -> None:
    line.price("1.00")
    line.look()
    assert len(line.alerts()) == 1
    line.decide()
    assert line.alerts() == []
    line.price("0.80")
    line.look()
    assert line.alerts() == []


def test_a_check_ends_an_override_that_was_for_another_answer(line: Watched) -> None:
    line.price("1.00")
    line.look()
    line.overrule()
    line.price("0.80")
    line.look()  # the same “no”, so the override goes on
    assert line.get("/start-check")["code"] == "overruled"
    line.price("7.20")
    line.look()
    [ended] = line.get("/overrides")
    assert ended["closed_because"].startswith("The answer changed: ")


def test_the_cheapest_model_that_passes_is_watched_too(new: Watched) -> None:
    models(new)
    new.price("7.20")
    new.price("6.90", HAIKU)
    current, better = new.prompt_ids
    new.options.start(model_id=HAIKU["model"], prompt_id=current, improved_prompt_id=better)
    new.estimate()  # it replaces Opus, and Haiku passes the test
    assert new.decide()["verdict"] == "fine_tune"
    assert new.look() == []
    new.price("1.00", HAIKU)
    [check] = new.look()
    assert [one["text"] for one in check["changes"]] == [
        "The price of Haiku fell by 86%, from 6.90 USD for 1M tokens to 1.00 USD for 1M tokens."
    ]
    assert check["answer"] == "no_payback"


# --- models


def models(line: Watched, **changes: Any) -> None:
    """The catalogue with the replaced model and a base model, after a change."""
    revision = changes.pop("revision", "a" * 40)
    here = Here(
        (
            make_model("sample-local", name="Sample Local 30B", parameters=30_000_000_000),
            make_model("sample-small", name="Sample Small 3B", parameters=3_000_000_000),
            replace(make_model("sample-base", name="Sample Base"), revision=revision),
            make_model(HAIKU["model"], name="Haiku", kind=ModelKind.HOSTED, parameters=None),
            replace(
                make_model(OPUS["model"], name="Opus", kind=ModelKind.HOSTED, parameters=None),
                **changes,
            ),
        )
    )
    registry.current().provide(Catalogue, here)
    line.rebuild()


@pytest.fixture
def with_base(new: Watched) -> Watched:
    models(new)
    new.price("7.20")
    new.test()
    new.estimate(training={"model_id": "sample-base"})
    assert new.decide()["verdict"] == "fine_tune"
    assert new.look() == []
    return new


def test_other_files_of_the_base_model_start_a_check(with_base: Watched) -> None:
    models(with_base, revision="b" * 40)
    [check] = with_base.look()
    text = "Sample Base has other files in the catalogue now (bbbbbbb)."
    assert [one["text"] for one in check["changes"]] == [text]
    assert len(with_base.look()) == 1


def test_a_model_that_its_provider_ends_starts_a_check_twice(with_base: Watched) -> None:
    """When the day becomes known, and on that day."""
    ends = with_base.now.date() + timedelta(days=5)
    models(with_base, retires_on=Fact(value=ends))
    [check] = with_base.look()
    assert check["changes"][0]["text"] == f"The provider of Opus ends it on {ends}."
    assert len(with_base.look(days=4)) == 1
    second, _ = with_base.look(days=1)
    assert second["changes"][0]["text"] == f"The provider of Opus ended it on {ends}."
    assert len(with_base.look(days=1)) == 2


# --- volume


def use(days: int, last: date, tokens: Any) -> list[str]:
    lines = ["date,task,model,requests,input tokens,output tokens,cached tokens"]
    for number in range(days):
        count = tokens(number)
        day = last - timedelta(days=number)
        lines.append(f"{day},Letters,{OPUS['model']},10,{count * 8 // 10},{count * 2 // 10},0")
    return lines


USUAL = 66_000_000  # a day, about 2 billion a month


@pytest.fixture
def measured(new: Watched, tmp_path: Path) -> Iterator[tuple[Watched, Any]]:
    """A line whose volume comes from the imported token use."""
    path, imported = tmp_path / "use.csv", list[str]()
    first_day = new.now.date() - timedelta(days=1)

    def add(days: int, last: date, tokens: Any) -> None:
        for one in imported:
            new.client.post(f"{URL}/usage/imports/{one}/remove", json={"reason": "Made up."})
        imported.clear()
        path.write_text("\n".join(use(days, last, tokens)), encoding="utf-8")
        import_use(new.client, path)
        params = {"project_id": CLAIMS_PROJECT_ID}
        found = new.client.get(f"{URL}/usage/imports", params=params).json()
        imported.append(next(one["id"] for one in found if one["state"] == "done"))

    new.price("7.20")
    add(91, first_day, lambda _: USUAL)
    new.test()
    params = {"line_id": CLAIMS_LINE_ID, "task": "Letters"}
    values = new.client.get(f"{URL}/estimates/proposal", params=params).json()["inputs"]
    assert values["volume_note"].startswith("From the token use of 91 days")
    chosen = inputs()
    values["serving"], values["training"] = chosen["serving"], chosen["training"]
    new.estimate(**{**values, "dataset_version_id": None})
    assert new.decide()["verdict"] == "fine_tune"
    assert new.look() == []
    yield new, add


def test_a_holiday_does_not_decide(measured: tuple[Watched, Any]) -> None:
    line, add = measured
    line.now += timedelta(days=7)
    add(98, line.now.date() - timedelta(days=1), lambda ago: USUAL // 10 if ago < 7 else USUAL)
    assert line.look() == []
    watch = line.watch()
    assert "The app uses the average of these 91 days" in watch["volume_note"]
    assert "The last 28 days alone had 17% less. That can be a holiday" in watch["volume_note"]
    [volume] = [one for one in watch["values"] if one["about"] == "volume"]
    assert (round(volume["percent"]), volume["counts"]) == (-7, False)


def test_a_volume_that_stays_low_starts_a_check_with_the_longer_average(
    measured: tuple[Watched, Any],
) -> None:
    line, add = measured
    line.now += timedelta(days=60)
    add(151, line.now.date() - timedelta(days=1), lambda ago: USUAL // 100 if ago < 60 else USUAL)
    [check] = line.look()
    [change] = check["changes"]
    assert (change["about"], check["answer"]) == ("volume", "no_payback")
    # 31 of 91 days with the usual use, and 60 with a hundredth of it
    expected = round((31 * USUAL + 60 * (USUAL // 100)) * 365 / 12 / 91)
    estimate = line.get("/estimates")["items"][0]
    assert abs(int(estimate["inputs"]["volume"]) - expected) < 1000
    assert "The last 28 days alone had 97% less." in check["volume_note"]


def test_a_volume_that_somebody_entered_is_not_followed(line: Watched) -> None:
    watch = line.watch()
    assert "entered by hand" in watch["volume_note"]
    [volume] = [one for one in watch["values"] if one["about"] == "volume"]
    assert (volume["now"], volume["counts"]) == ("not measured", False)


def test_the_gateway_measures_the_volume_once_the_line_answers(line: Watched) -> None:
    router = FakeRouter()
    entries = [one for one in router.entries if one.line_id == CLAIMS_LINE_ID and one.input_tokens]
    sample = entries[0]
    task = sample.decision.task
    router.entries[:] = [
        replace(
            sample,
            id=f"made-up-{number}",
            at=line.now - timedelta(days=number, hours=1),
            line_id=CLAIMS_LINE_ID if number < 40 else None,  # another model answered before
            input_tokens=8_000_000,
            output_tokens=2_000_000,
            is_test=False,
        )
        for number in range(60)
    ]
    line.router = router
    assert task
    [check] = line.look()
    assert check["changes"][0]["text"] == (
        "The volume fell by 85%, from 2 billion tokens a month to 304 million tokens a month."
    )
    assert "From the log of the gateway, the 56 days up to" in check["volume_note"]


# --- a tuned model that is live


def test_a_tuned_model_that_no_longer_pays_is_named_with_the_calculation(line: Watched) -> None:
    versions = line.go_live()
    before = dict(versions.versions)
    line.price("1.00")
    [check] = line.look()
    advice = check["advice"]
    assert (advice["outcome"], advice["version_id"]) == ("retire", LIVE_VERSION_ID)
    tuned = int(advice["tuned"]["amount"]["amount_micros"])
    others = [int(one["amount"]["amount_micros"]) for one in advice["others"]]
    assert others[0] == 2_000 * 1_000_000  # 2 billion tokens at 1 USD for 1M
    assert int(advice["difference"]["amount_micros"]) == tuned - others[0]
    assert "2 GPUs at" in advice["tuned"]["how"] and "for 730 hours" in advice["tuned"]["how"]
    assert "The app changes nothing by itself." in advice["next_step"]
    assert any("Training" in note for note in advice["notes"])
    [alert] = line.alerts()
    assert (alert["headline"], alert["advice"]) == ("The tuned model no longer pays", "retire")

    # nothing was switched off
    assert versions.versions == before
    live = versions.live(CLAIMS_LINE_ID)
    assert live is not None and live.status is VersionStatus.LIVE
    versions.versions.pop(live.id)
    assert line.alerts()[0]["advice"] is None  # it is gone, so only the answer is left to tell


def test_a_model_that_still_pays_is_no_news(line: Watched) -> None:
    line.go_live()
    line.price("6.00")
    [check] = line.look()
    assert check["advice"]["outcome"] == "keep"
    assert int(check["advice"]["difference"]["amount_micros"]) < 0
    assert line.alerts() == []


def test_a_model_for_privacy_is_not_judged_by_money(line: Watched) -> None:
    line.price("1.00")
    line.look()
    line.overrule()
    line.go_live()
    line.price("0.80")
    advice = line.look()[0]["advice"]
    assert advice["outcome"] == "keep_for_reason"
    assert "privacy" in advice["headline"]
    assert "Sample Approver wrote on" in advice["detail"]
    assert "“This text must not leave the company.”" in advice["detail"]
    assert advice["next_step"] == "Nothing has to be done while the reason holds."
    line.price("0.60")
    advice = line.look(days=60)[0]["advice"]  # the approval ended after 30 days
    assert advice["outcome"] == "keep_for_reason"
    assert "Ask Sample Approver whether the reason still holds." in advice["next_step"]


def test_a_reason_that_somebody_took_back_does_not_count(line: Watched) -> None:
    line.price("1.00")
    line.look()
    override = line.overrule()
    url = f"{URL}/overrides/{override['id']}/end"
    assert line.client.post(url, json={"reason": "The text is public now."}).status_code == 200
    line.go_live()
    line.price("0.80")
    assert line.look()[0]["advice"]["outcome"] == "retire"


def test_somebody_who_expected_other_numbers_is_told_the_real_ones(line: Watched) -> None:
    line.price("1.00")
    line.look()
    body = {
        "line_id": CLAIMS_LINE_ID,
        "approver": "Sample Approver",
        "kind": "cost",
        "reason": "We expect ten times the volume.",
        "ends_on": str(line.now.date() + timedelta(days=30)),
    }
    assert line.client.post(f"{URL}/overrides", json=body).status_code == 201
    line.go_live()
    line.price("0.80")
    advice = line.look()[0]["advice"]
    assert advice["outcome"] == "retire"
    assert "expected other numbers" in advice["detail"]


# --- by hand, and what can go wrong


def test_a_check_by_hand_counts_without_a_change(line: Watched) -> None:
    body = {"line_id": CLAIMS_LINE_ID}
    answer = line.client.post(f"{URL}/checks", json=body)
    assert answer.status_code == 201
    check = answer.json()
    assert (check["by_hand"], check["changes"], check["answer"]) == (True, [], "fine_tune")
    assert check["seen_at"] and line.alerts() == []
    assert line.answers() == ["fine_tune", "fine_tune"]


def test_another_part_of_the_app_can_ask_for_a_check(line: Watched) -> None:
    said = "The base model Sample 2 passes the test without tuning."
    found = line.service.check_again(CLAIMS_LINE_ID, because=said)
    assert found is not None and found.verdict is Verdict.FINE_TUNE
    [check] = line.checks()
    assert (check["because"], check["by_hand"], check["changes"]) == (said, False, [])
    assert line.alerts() == []  # the answer is the same, so it is no news
    line.price("1.00")
    now = line.service.check_again(CLAIMS_LINE_ID, because=said)
    assert now is not None and now.is_no
    [alert] = line.alerts()
    assert alert["detail"].startswith(said)


def test_asking_for_a_check_never_fails(new: Watched) -> None:
    said = "The base model Sample 2 passes the test without tuning."
    assert new.service.check_again(CLAIMS_LINE_ID, because=said) is None  # no answer yet
    worth_tuning(new)
    projects: Any = registry.get(Projects)
    projects.lines[CLAIMS_LINE_ID] = replace(projects.lines[CLAIMS_LINE_ID], archived_at=new.now)
    assert new.service.check_again(CLAIMS_LINE_ID, because=said) is None
    assert new.service.check_again("no-such-line", because=said) is None


def test_without_an_answer_there_is_nothing_to_check(new: Watched) -> None:
    new.estimate()
    assert new.look() == []
    assert new.watch()["has_answer"] is False
    refused = new.client.post(f"{URL}/checks", json={"line_id": CLAIMS_LINE_ID})
    assert (refused.status_code, refused.json()["code"]) == (409, "fit.nothing_to_check")


def test_a_check_that_fails_says_why_and_is_not_repeated(new: Watched) -> None:
    from nx_engine.contracts.datasets import Datasets
    from nx_engine.fakes.datasets import CHAT_VERSION_ID

    new.price("7.20")
    new.test()
    new.estimate(dataset_version_id=CHAT_VERSION_ID)
    new.decide()
    datasets: Any = registry.get(Datasets)
    datasets.versions.pop(CHAT_VERSION_ID)
    new.price("1.00")
    [check] = new.look()
    assert "could not work out a new answer" in check["problem"]
    assert (check["answer"], check["verdict_id"]) == ("fine_tune", None)
    [alert] = new.alerts()
    assert alert["headline"] == "The answer could not be worked out again"
    assert len(new.look()) == 1
    new.now += timedelta(minutes=1)
    new.estimate()  # another estimate, without the dataset that is gone
    newest, _ = new.look()
    assert (newest["problem"], newest["answer"]) == (None, "no_payback")


def test_one_line_that_fails_does_not_stop_the_others(
    line: Watched, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(_: str) -> None:
        raise RuntimeError("made up")

    monkeypatch.setattr(line.service.watch, "compare", fail)
    line.service.watch.look()
    assert "could not be compared" in caplog.text
    assert line.service.watch.looked_at == line.now


def test_the_app_looks_at_once_when_a_price_changes(ticking: None, line: Watched) -> None:
    """With the real thread. It looks at the start of the app, and then after each new price."""
    seen: list[str] = []
    stop = events.subscribe(
        [LINE_CHECKED], lambda group: seen.extend(event.data["line_id"] for event in group)
    )
    try:
        line.price("1.00")
        for _ in range(200):
            if seen:
                break
            time.sleep(0.05)
    finally:
        stop()
    assert seen == [CLAIMS_LINE_ID]
    assert line.checks()[0]["answer"] == "no_payback"
