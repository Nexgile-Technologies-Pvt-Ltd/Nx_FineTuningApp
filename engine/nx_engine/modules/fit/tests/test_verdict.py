"""The answer of the fit check from the saved data to the start of a run (#63)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from nx_engine.contracts.datasets import (
    CheckResult,
    Datasets,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
    Split,
)
from nx_engine.contracts.evaluation import SubjectKind
from nx_engine.contracts.fit import VERDICT_DECIDED, Fit, RunBlockedError, RunKind
from nx_engine.contracts.security import AuditFilter, Security
from nx_engine.core import events, registry
from nx_engine.fakes.datasets import CHAT_VERSION_ID, FakeDatasets
from nx_engine.fakes.projects import ARCHIVED_LINE_ID, CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.fit.service import FitService
from nx_engine.modules.fit.tests.test_estimate import HAIKU, inputs
from nx_engine.modules.fit.tests.world import URL, Options

GOOD = {
    "narrowness": "one",
    "facts": "stable",
    "form": "fixed",
    "citation": "no",
    "per_person": "no",
    "rules": "settled",
}


class Check:
    """Does what the screens do, on a task for which every rule speaks for tuning."""

    def __init__(self, options: Options) -> None:
        self.options = options
        self.client = options.client
        options.evaluation.by_kind = {
            SubjectKind.STOCK_MODEL: (100, 0, 4_000),
            SubjectKind.RETRIEVAL: (100, 0, 40_000),
        }
        options.evaluation.by_prompt = {
            "Decide the claim.": (190, 0, 40_000),
            "Decide it in one word.": (120, 0, 40_000),
        }
        self.prompt_ids = [options.prompt(text) for text in options.evaluation.by_prompt]

    def test(self) -> dict[str, Any]:
        current, better = self.prompt_ids
        return self.options.start(prompt_id=current, improved_prompt_id=better)

    def estimate(self, **changes: Any) -> dict[str, Any]:
        body = {"line_id": CLAIMS_LINE_ID, "inputs": inputs(**changes)}
        answer = self.client.post(f"{URL}/estimates", json=body)
        assert answer.status_code == 201, answer.text
        return dict(answer.json())

    def decide(self, **answers: str) -> dict[str, Any]:
        body = {"line_id": CLAIMS_LINE_ID, "answers": {**GOOD, **answers}}
        answer = self.client.post(f"{URL}/verdicts", json=body)
        assert answer.status_code == 201, answer.text
        return dict(answer.json())

    def get(self, path: str, **params: str) -> Any:
        answer = self.client.get(f"{URL}{path}", params={"line_id": CLAIMS_LINE_ID, **params})
        assert answer.status_code == 200, answer.text
        return answer.json()

    def overrule(self) -> dict[str, Any]:
        body = {
            "line_id": CLAIMS_LINE_ID,
            "approver": "Sample Approver",
            "kind": "privacy",
            "reason": "This text must not leave the company.",
            "ends_on": str(datetime.now(UTC).date() + timedelta(days=30)),
        }
        answer = self.client.post(f"{URL}/overrides", json=body)
        assert answer.status_code == 201, answer.text
        return dict(answer.json())


@pytest.fixture
def check(options: Options) -> Check:
    return Check(options)


@pytest.fixture
def yes(check: Check) -> Check:
    check.test()
    check.estimate()
    found = check.decide()
    assert found["verdict"] == "fine_tune", found["decided_by"]
    return check


def test_the_verdict_reads_the_test_the_estimate_and_the_examples_by_itself(check: Check) -> None:
    test, estimate = check.test(), check.estimate()
    found = check.decide()
    assert (found["verdict"], found["is_no"]) == ("fine_tune", False)
    facts = found["facts"]
    assert (facts["test"]["id"], facts["estimate"]["id"]) == (test["id"], estimate["id"])
    assert facts["examples"]["dataset_version_id"] == CHAT_VERSION_ID
    assert facts["examples"]["usable"] == 110  # 120 rows, and 10 of them are for testing
    assert facts["owner"]
    assert [(one["kind"], one["state"], one["passed"]) for one in facts["test"]["options"]] == [
        ("current_prompt", "passes", 190),
        ("improved_prompt", "fails", 120),
        ("small_model", "fails", 100),
        ("retrieval", "fails", 100),
    ]
    assert found["changed_since"] == []
    for kind in RunKind:
        start = registry.get(Fit).may_start(CLAIMS_LINE_ID, kind).require()
        assert (start.code, start.verdict_id) == ("fits", found["id"])
        assert start.estimate_id == estimate["id"]


def test_the_same_input_gives_the_same_answer_again(yes: Check) -> None:
    first, second = yes.decide(rules="changing"), yes.decide(rules="changing")
    assert first["id"] != second["id"]
    for one in (first, second):
        del one["id"], one["decided_at"]
    assert first == second
    assert first["verdict"] == "not_yet"
    assert {finding["rule"] for finding in first["findings"]} >= {"rules_are_settled", "has_owner"}
    assert len(yes.get("/verdicts")) == 3


@pytest.mark.parametrize("question", GOOD)
def test_an_unknown_answer_is_not_yet_and_no_guess(yes: Check, question: str) -> None:
    found = yes.decide(**{question: "unknown"})
    assert found["verdict"] == "not_yet"
    assert len(found["missing"]) == 1
    assert found["decided_by"]["outcome"] == "unknown"
    with pytest.raises(RunBlockedError) as refused:
        registry.get(Fit).may_start(CLAIMS_LINE_ID, RunKind.TUNE).require()
    assert refused.value.code == "fit.verdict_is_no"


def test_distil_when_the_examples_are_missing_and_the_large_model_may_teach(check: Check) -> None:
    check.test()
    check.estimate()
    cast(FakeDatasets, registry.get(Datasets)).delete_version(CHAT_VERSION_ID)
    found = check.decide()
    assert found["verdict"] == "distil"
    assert found["facts"]["teacher"]["model_id"] == "sample-local"
    assert found["next_step"]["action"] == "open_distill"


# --- examples


def test_rows_that_cannot_be_used_do_not_count(yes: Check) -> None:
    datasets = cast(FakeDatasets, registry.get(Datasets))
    rows = list(datasets.iter_rows(CHAT_VERSION_ID, split=Split.TRAIN))
    # eleven training rows are test cases by now
    yes.options.evaluation.hidden_rows = {row.row_id for row in rows[:11]}
    found = yes.decide()
    assert found["facts"]["examples"]["usable"] == 99
    assert found["verdict"] == "distil"  # a passing model may write more of them
    version = datasets.get_version(CHAT_VERSION_ID)
    checked = {CheckResult.FAILED: 7, CheckResult.PASSED: 113}
    datasets.versions[CHAT_VERSION_ID] = replace(version, rows_by_check=checked)
    assert yes.decide()["facts"]["examples"]["usable"] == 92


@pytest.mark.parametrize(
    ("answer", "suggests", "words"),
    [
        (lambda n: f'{{"claim": {n}, "accept": true}}', "fixed", "30 of 30 answers are JSON"),
        (lambda n: ("yes", "no")[n % 2], "fixed", "30 answers use only 2 different texts."),
        (lambda n: f"Sample text {n}" + "." * n, None, "Half of 30 answers have"),
    ],
)
def test_the_examples_say_what_the_answers_look_like(
    check: Check, answer: Callable[[int], str], suggests: str | None, words: str
) -> None:
    datasets = cast(FakeDatasets, registry.get(Datasets))
    for version in datasets.list_versions(line_id=CLAIMS_LINE_ID):
        datasets.delete_version(version.id)
    draft = datasets.create_draft(
        project_id=CLAIMS_PROJECT_ID, name="Sample: Answers", line_id=CLAIMS_LINE_ID
    )
    datasets.add_rows(
        draft.id,
        [
            NewRow(
                kind=RowKind.CHAT,
                origin=RowOrigin.PERSON,
                category="Motor",
                messages=(
                    Message(role="user", content=f"Question {number}"),
                    Message(role="assistant", content=answer(number)),
                ),
            )
            for number in range(30)
        ],
    )
    hints = {one["about"]: one for one in check.get("/verdicts/questions")["hints"]}
    assert words in hints["form"]["text"]
    assert hints["form"]["suggests"] == suggests
    assert hints["narrowness"]["text"] == "The examples have 1 category: “Motor”."


def test_the_form_starts_with_the_last_answers(yes: Check) -> None:
    assert yes.get("/verdicts/questions")["answers"] == GOOD
    yes.decide(rules="changing")
    assert yes.get("/verdicts/questions")["answers"]["rules"] == "changing"


# --- limits


def set_limits(check: Check, reason: str = "Made up.", **limits: int) -> Any:
    body = {"project_id": CLAIMS_PROJECT_ID, "limits": limits, "reason": reason}
    return check.client.post(f"{URL}/limits", json=body)


def test_a_new_limit_changes_later_answers_and_is_in_the_activity_log(yes: Check) -> None:
    before = yes.get("/verdicts")[0]
    assert yes.get("/limits", project_id=CLAIMS_PROJECT_ID) == {
        "usable_examples": 100,
        "test_cases": 30,
    }
    assert set_limits(yes, usable_examples=500, test_cases=30).status_code == 200
    after = yes.get(f"/verdicts/{before['id']}")
    assert after["changed_since"] == ["The limits of the rules have changed."]
    assert after["limits"] == before["limits"]
    found = yes.decide()
    shown = {one["rule"]: one for one in found["findings"]}
    assert shown["enough_examples"]["limit"] == "at least 500"
    [entry] = registry.get(Security).audit.search(AuditFilter(action="fit.limits_changed")).entries
    assert entry.object_id == CLAIMS_PROJECT_ID
    assert "500" in repr(entry)
    assert "Made up." in repr(entry)


def test_a_limit_needs_a_reason_and_a_sensible_number(check: Check) -> None:
    refused = set_limits(check, reason=" ", usable_examples=5, test_cases=5)
    assert (refused.status_code, refused.json()["code"]) == (422, "fit.limits_reason_needed")
    assert set_limits(check, usable_examples=0, test_cases=5).status_code == 422


# --- what changed since


def test_an_old_answer_says_what_changed_since(yes: Check) -> None:
    old = yes.get("/verdicts")[0]
    yes.estimate(months=6)
    yes.test()
    datasets = cast(FakeDatasets, registry.get(Datasets))
    version = datasets.get_version(CHAT_VERSION_ID)
    datasets.versions[CHAT_VERSION_ID] = replace(version, row_count=130)
    found = yes.get(f"/verdicts/{old['id']}")
    assert found["changed_since"] == [
        "There is a newer estimate of cost and payback.",
        "The cheaper options were tested again.",
        "The examples have changed. Now 120 are usable.",
    ]
    start = yes.get("/start-check")
    assert start["allowed"] is True
    assert start["notes"] == ["The answer is out of date.", *found["changed_since"]]
    assert yes.decide()["changed_since"] == []


# --- the start of a run


@pytest.mark.parametrize(
    ("change", "code", "overrules"),
    [
        ({"replaces": HAIKU}, "no_saving", "no_payback"),
        ({"volume": None}, "saving_unknown", "not_yet"),
        (
            {"volume": "800000000", "volume_high": "1200000000"},
            "saving_uncertain",
            "no_payback",
        ),
    ],
)
def test_a_newer_estimate_without_a_saving_blocks_in_spite_of_a_yes(
    yes: Check, change: dict[str, Any], code: str, overrules: str
) -> None:
    yes.estimate(**change)
    blocked = yes.get("/start-check")
    assert (blocked["allowed"], blocked["code"]) == (False, code)
    assert yes.overrule()["overrules"] == overrules
    assert yes.get("/start-check")["code"] == "overruled"


def test_the_override_ends_when_the_answer_becomes_yes(yes: Check) -> None:
    yes.estimate(replaces=HAIKU)
    assert yes.decide()["verdict"] == "no_payback"
    override = yes.overrule()
    yes.estimate()
    assert yes.decide()["verdict"] == "fine_tune"
    assert yes.get("/start-check")["code"] == "fits"
    [kept] = yes.get("/overrides")
    assert (kept["id"], kept["active"]) == (override["id"], False)
    assert kept["closed_because"].startswith("The answer changed: Fine-tune.")
    # it does not come back with the next "no"
    yes.estimate(replaces=HAIKU)
    assert yes.get("/start-check")["allowed"] is False


def test_an_override_does_not_count_against_another_no(yes: Check) -> None:
    yes.estimate(replaces=HAIKU)
    yes.decide()
    yes.overrule()
    found = yes.decide(facts="fast")
    assert found["verdict"] == "use_retrieval"
    assert yes.get("/start-check")["allowed"] is False
    [kept] = yes.get("/overrides")
    assert kept["active"] is False


# --- the record


def test_each_answer_is_in_the_activity_log_and_sent_as_an_event(
    check: Check, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(events, "publish", lambda topic, data: sent.append((topic, dict(data))))
    found = check.decide()
    assert (VERDICT_DECIDED, {"line_id": CLAIMS_LINE_ID, "verdict_id": found["id"]}) in sent
    [entry] = registry.get(Security).audit.search(AuditFilter(action="fit.verdict_decided")).entries
    assert entry.object_id == found["id"]
    assert found["verdict"] in repr(entry)


def test_an_archived_line_gets_no_new_answer(check: Check) -> None:
    body = {"line_id": ARCHIVED_LINE_ID, "answers": GOOD}
    assert check.client.post(f"{URL}/verdicts", json=body).status_code in (403, 409)


def test_an_answer_that_does_not_exist(check: Check) -> None:
    answer = check.client.get(f"{URL}/verdicts/{CLAIMS_LINE_ID}")
    assert (answer.status_code, answer.json()["code"]) == (404, "fit.verdict_not_found")


def test_the_contract_gives_the_same_answer_as_the_routes(yes: Check) -> None:
    fit = registry.get(Fit)
    assert isinstance(fit, FitService)
    latest = fit.latest_verdict(CLAIMS_LINE_ID)
    assert latest is not None
    assert latest == fit.verdicts(CLAIMS_LINE_ID)[0]
    assert latest.id == yes.get("/verdicts")[0]["id"]
    assert latest.decided_by.rule == "tuning_fits"
