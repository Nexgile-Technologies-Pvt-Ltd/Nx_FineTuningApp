"""Estimates, the block on runs that cannot pay, and overrides, through the routes (#61)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute
from nx_engine.contracts.datasets import Datasets, NewRow
from nx_engine.contracts.fit import Fit, RunBlockedError, RunKind
from nx_engine.contracts.pricing import Pricing
from nx_engine.contracts.security import AuditFilter, Security
from nx_engine.core import registry
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.datasets import CHAT_VERSION_ID, FakeDatasets
from nx_engine.fakes.projects import ARCHIVED_LINE_ID, CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.fit.service import FitService
from nx_engine.modules.fit.tests.world import forget

URL = "/api/v1/fit"
BILLION = 1_000_000_000
OPUS = {"model": "claude-opus-5-6", "path": "direct:anthropic"}
HAIKU = {"model": "claude-haiku-5-5", "path": "direct:anthropic"}
H100 = {"gpu": "nvidia-h100-sxm5", "path": "own_gpu:modal"}


def usd(amount: float) -> dict[str, str]:
    return {"amount_micros": str(round(amount * 1_000_000)), "currency": "USD"}


def inputs(**changes: Any) -> dict[str, Any]:
    """Opus against two H100 that can carry a lot, with 100 USD for each of 3 runs."""
    serving = {**H100, "tokens_per_second": "100000", **changes.pop("serving", {})}
    training = {"low": usd(100), "note": "Made up.", **changes.pop("training", {})}
    return {
        "volume": str(2 * BILLION),
        "replaces": OPUS,
        "serving": serving,
        "training": training,
        **changes,
    }


class Estimates:
    """Does what the screen does."""

    def __init__(self, client: TestClient) -> None:
        self.client = client

    def post(self, kind: str, line_id: str = CLAIMS_LINE_ID, **changes: Any) -> Any:
        body = {"line_id": line_id, "inputs": inputs(**changes)}
        return self.client.post(f"{URL}/estimates{kind}", json=body)

    def preview(self, **changes: Any) -> dict[str, Any]:
        answer = self.post("/preview", **changes)
        assert answer.status_code == 200, answer.text
        return dict(answer.json()["result"])

    def save(self, **changes: Any) -> dict[str, Any]:
        answer = self.post("", **changes)
        assert answer.status_code == 201, answer.text
        return dict(answer.json())

    def decide(self) -> dict[str, Any]:
        """Ask for the answer, without any answer to the questions."""
        body = {"line_id": CLAIMS_LINE_ID, "answers": {}}
        answer = self.client.post(f"{URL}/verdicts", json=body)
        assert answer.status_code == 201, answer.text
        return dict(answer.json())

    def get(self, estimate_id: str) -> dict[str, Any]:
        return dict(self.client.get(f"{URL}/estimates/{estimate_id}").json())

    def start(self) -> dict[str, Any]:
        found = self.client.get(f"{URL}/start-check", params={"line_id": CLAIMS_LINE_ID})
        assert found.status_code == 200, found.text
        return dict(found.json())

    def overrule(self, **changes: Any) -> Any:
        body = {
            "line_id": CLAIMS_LINE_ID,
            "approver": "Sample Approver",
            "kind": "privacy",
            "reason": "This text must not leave the company.",
            "ends_on": str(datetime.now(UTC).date() + timedelta(days=30)),
            **changes,
        }
        return self.client.post(f"{URL}/overrides", json=body)


@pytest.fixture
def estimates(client: TestClient) -> Estimates:
    registry.current().provide(Datasets, FakeDatasets())
    forget()
    return Estimates(client)


@pytest.fixture
def no(estimates: Estimates) -> dict[str, Any]:
    """An estimate without a saving, and the "no" that follows from it."""
    estimate = estimates.save(replaces=HAIKU)
    assert estimates.decide()["verdict"] == "no_payback"
    return estimate


# --- the acceptance criteria


@pytest.mark.parametrize(
    ("replaces", "words"),
    [
        (OPUS, "870 million"),
        ({"model": "claude-sonnet-5-6", "path": "direct:anthropic"}, "1.74 billion"),
        ({"model": "openai/gpt-oss-120b", "path": "direct:fireworks"}, "26.1 billion"),
        (HAIKU, "34.8 billion"),
    ],
)
def test_the_published_break_even_numbers(
    estimates: Estimates, replaces: dict[str, str], words: str
) -> None:
    # like the requirement, this only assumes that two GPUs can carry the load
    found = estimates.preview(replaces=replaces, serving={"tokens_per_second": None})
    assert found["break_even"]["text"] == f"{words} tokens a month, with 2 GPUs"
    assert found["cases"][1]["serving_per_month"] == usd(6263.40)


def test_a_run_without_a_saving_needs_a_recorded_override(
    estimates: Estimates, no: dict[str, Any]
) -> None:
    fit = registry.get(Fit)
    assert no["result"]["outcome"] == "does_not_pay"
    blocked = estimates.start()
    assert (blocked["allowed"], blocked["code"]) == (False, "verdict_is_no")
    assert blocked["estimate_id"] == no["id"]
    assert "6,263 USD a month" in blocked["reason"]
    assert "34.9 billion tokens a month" in blocked["reason"]
    for kind in RunKind:
        with pytest.raises(RunBlockedError) as refused:
            fit.may_start(CLAIMS_LINE_ID, kind).require()
        assert refused.value.code == "fit.verdict_is_no"

    override = estimates.overrule().json()

    allowed = estimates.start()
    assert (allowed["allowed"], allowed["code"]) == (True, "overruled")
    assert allowed["override_id"] == override["id"]
    # the reason to tune is privacy, and the override records it
    assert (override["kind"], override["overrules"]) == ("privacy", "no_payback")
    assert override["estimate_id"] == no["id"]
    assert "privacy" in allowed["reason"]
    assert allowed["notes"][:2] == [allowed["reason"], blocked["reason"]]
    logged = registry.get(Security).audit.search(AuditFilter(action="fit.override_recorded"))
    assert logged.entries[0].object_id == override["id"]


def test_it_includes_idle_gpu_time_and_says_that_staff_time_is_left_out(
    estimates: Estimates,
) -> None:
    found = estimates.preview()
    # two GPUs are paid for 730 hours, and they work in 0.4% of them
    assert found["cases"][1]["serving_per_month"] == usd(6263.40)
    assert found["cases"][1]["busy_percent"] == pytest.approx(0.4)
    assert found["assumptions"][0] == (
        "All 730 hours a month are paid, also those in which the GPUs are idle."
    )
    assert "The time of your staff." in found["left_out"]


# --- what is worked out


def test_three_cases_with_the_payback_time(estimates: Estimates) -> None:
    found = estimates.preview(training={"low": usd(1000), "high": usd(2000), "runs": 3})
    low, expected, high = found["cases"]
    assert [case["volume"] for case in found["cases"]] == [
        "1500000000",
        "2000000000",
        "2500000000",
    ]
    assert expected["replaced_per_month"] == usd(14_400)
    assert expected["saving_per_month"] == usd(8136.60)
    assert (low["one_time"], expected["one_time"], high["one_time"]) == (
        usd(6000),
        usd(4500),
        usd(3000),
    )
    assert expected["net"] == usd(8136.60 * 12 - 4500)
    assert expected["payback_months"] == pytest.approx(0.55)
    assert found["outcome"] == "pays"
    assert found["headline"] == "Tuning pays back in less than a month."
    assert found["replaced_price"]["source_url"].startswith("https://")
    assert found["replaced_price"]["amount"] == usd(7.20)


def test_every_assumption_can_be_changed(estimates: Estimates) -> None:
    before = estimates.preview()["cases"][1]
    changes: list[dict[str, Any]] = [
        {"volume": str(3 * BILLION)},
        {"input_share": "0.5"},
        {"serving": {"at_least": 3}},
        {"serving": {"hours_per_month": "365"}},
        {"serving": {"other_per_month": usd(50)}},
        {"serving": {"gpu": "nvidia-l40s"}},
        {"serving": {"tokens_per_second": "500"}},
        {"serving": {"peak_factor": "1000"}},
        {"training": {"runs": 5}},
        {"training": {"low": usd(7)}},
        {"other_one_time": usd(500)},
        {"months": 6},
    ]
    for change in changes:
        assert estimates.preview(**change)["cases"][1] != before, change


def test_the_training_cost_comes_from_the_compute_module(
    estimates: Estimates, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry.get(Compute), "estimate", FakeCompute().estimate)
    model = next(one for one in registry.get(Catalogue).list_models() if one.architecture)
    training = {"low": None, "model_id": model.id, "average_tokens": 400}
    found = estimates.preview(training=training, dataset_version_id=CHAT_VERSION_ID)
    # the stand-in says 1 to 2 USD for one run, and 3 runs are planned
    assert found["training"]["low"] == usd(3)
    assert found["training"]["high"] == usd(6)
    assert found["training"]["basis"] == "Estimate for one run: Sample data"


def test_a_size_that_is_not_known_becomes_a_question(estimates: Estimates) -> None:
    training = {"low": None, "model_id": "no-such-model", "average_tokens": 400}
    found = estimates.preview(training=training, dataset_version_id=CHAT_VERSION_ID)
    assert found["outcome"] == "unknown"
    assert [question["about"] for question in found["questions"]] == ["training_cost"]


def test_a_saved_estimate_is_kept_and_a_preview_is_not(estimates: Estimates) -> None:
    estimates.preview()
    first = estimates.save()
    second = estimates.save(months=6)
    listed = estimates.client.get(
        f"{URL}/estimates", params={"line_id": CLAIMS_LINE_ID, "limit": 1}
    )
    assert [item["id"] for item in listed.json()["items"]] == [second["id"]]
    more = estimates.client.get(
        f"{URL}/estimates",
        params={"line_id": CLAIMS_LINE_ID, "cursor": listed.json()["next_cursor"]},
    )
    assert [item["id"] for item in more.json()["items"]] == [first["id"]]
    assert estimates.get(first["id"]) == first
    logged = registry.get(Security).audit.search(AuditFilter(action="fit.estimate_saved"))
    assert [entry.object_id for entry in logged.entries] == [second["id"], first["id"]]
    estimates.decide()
    # a run keeps this ID, so that the estimate can be compared with the real cost later
    assert registry.get(Fit).may_start(CLAIMS_LINE_ID, RunKind.TUNE).estimate_id == second["id"]


def test_an_archived_line_gets_no_new_estimate(estimates: Estimates) -> None:
    refused = estimates.post("", ARCHIVED_LINE_ID)
    assert refused.status_code == 409


def test_the_lines_to_choose_from(client: TestClient) -> None:
    lines = client.get(f"{URL}/lines", params={"project_id": CLAIMS_PROJECT_ID}).json()
    assert [line["is_archived"] for line in lines] == [False, False, True]
    assert lines[0]["id"] == CLAIMS_LINE_ID


# --- the corner cases


def test_an_unknown_volume_is_asked_for_with_the_volume_that_pays_back(
    estimates: Estimates,
) -> None:
    found = estimates.preview(volume=None)
    assert found["outcome"] == "unknown"
    assert found["cases"] == []
    assert found["headline"] == "How many tokens does this task use in a month?"
    # 6,263.40 + 300 ÷ 12 USD a month, at 7.20 USD for 1M tokens
    assert found["detail"] == "It pays back from 873 million tokens a month."
    estimates.save(volume=None)
    shown = {one["rule"]: one for one in estimates.decide()["findings"]}
    assert shown["saving_is_positive"]["outcome"] == "unknown"
    assert shown["saving_is_positive"]["points_to"] == "not_yet"


def test_an_unknown_price_is_asked_for(estimates: Estimates) -> None:
    unknown = {"model": "no-such-model", "path": "direct:nobody"}
    found = estimates.preview(replaces=unknown)
    assert (found["outcome"], found["questions"][0]["about"]) == ("unknown", "replaced_price")
    assert found["break_even"] is None
    found = estimates.preview(replaces=None)
    assert found["headline"] == "Which model does this work today?"
    found = estimates.preview(serving={"gpu": None})
    assert [question["about"] for question in found["questions"]] == ["gpu_price"]


@pytest.mark.parametrize(
    ("rate", "cost", "words"),
    [(0, 0.0, "count as free"), (1.5, 2190.0, "internal rate that you entered")],
)
def test_a_gpu_that_the_customer_owns(
    estimates: Estimates, rate: float, cost: float, words: str
) -> None:
    found = estimates.preview(replaces=HAIKU, serving={"own_hourly": usd(rate)})
    assert found["cases"][1]["serving_per_month"] == usd(cost)
    assert any(words in sentence for sentence in found["assumptions"])
    if rate == 0:
        assert found["outcome"] == "pays"


def test_another_currency_is_refused_and_not_converted(estimates: Estimates) -> None:
    rate = {"amount_micros": "1000000", "currency": "EUR"}
    refused = estimates.post("/preview", serving={"own_hourly": rate})
    assert refused.status_code == 422
    assert refused.json()["code"] == "fit.other_currency"


def test_a_peak_that_two_gpus_cannot_carry_needs_more(estimates: Estimates) -> None:
    # 2 billion tokens are 761 a second on average, and 2,283 at the busiest time
    found = estimates.preview(serving={"tokens_per_second": "500"})
    assert found["peak_tokens_per_second"] == "2283"
    assert found["cases"][1]["gpus"] == 5
    assert found["gpu_note"] == (
        "One GPU carries 438 million tokens a month, with room for a busiest time of 3 times the "
        "average. So 2 billion tokens need 5 GPUs, and not 2."
    )


def test_more_tokens_do_not_help_when_a_gpu_never_pays(estimates: Estimates) -> None:
    found = estimates.preview(replaces=HAIKU, serving={"tokens_per_second": "500"})
    assert found["outcome"] == "does_not_pay"
    assert found["break_even"]["tokens"] is None
    assert "More tokens do not help" in found["detail"]


def test_a_speed_that_nobody_measured_is_not_a_yes(estimates: Estimates) -> None:
    saved = estimates.save(serving={"tokens_per_second": None})
    found = saved["result"]
    assert found["outcome"] == "uncertain"
    assert found["headline"] == "It is not known whether 2 GPUs can carry the load."
    assert "2,283 tokens a second" in found["detail"]
    assert estimates.start()["allowed"] is False


def test_a_saving_only_in_the_high_case_is_uncertain(estimates: Estimates) -> None:
    found = estimates.save(volume="800000000", volume_high="1200000000")["result"]
    assert found["outcome"] == "uncertain"
    assert found["headline"] == "It is uncertain whether tuning pays back."
    assert "only in the high case, with 1.2 billion tokens a month" in found["detail"]
    decided = estimates.decide()
    assert decided["verdict"] == "no_payback"
    assert decided["headline"] == "Do not fine-tune. It is not certain that it would pay back."


def test_a_dataset_that_grew_marks_the_estimate(estimates: Estimates) -> None:
    datasets = cast(FakeDatasets, registry.get(Datasets))
    saved = estimates.save(dataset_version_id=CHAT_VERSION_ID)
    assert saved["changed_since"] == []
    version = datasets.get_version(CHAT_VERSION_ID)
    draft = datasets.create_draft(
        project_id=version.project_id, line_id=version.line_id, parent_version_id=version.id
    )
    assert estimates.get(saved["id"])["changed_since"] == []  # nothing has grown yet
    datasets.add_rows(
        draft.id,
        [
            NewRow(
                kind=row.kind, messages=(*row.messages[:-1], row.messages[-1]), origin=row.origin
            )
            for row in datasets.iter_rows(CHAT_VERSION_ID)
        ]
        * 2,
    )
    found = estimates.get(saved["id"])
    assert len(found["changed_since"]) == 1
    assert "newer version" in found["changed_since"][0]
    assert found["result"] == saved["result"]


def test_a_new_price_marks_the_estimate(estimates: Estimates) -> None:
    saved = estimates.save()
    today = str(datetime.now(UTC).date())
    old = registry.get(Pricing).price(OPUS["model"], OPUS["path"], datetime.now(UTC)).require()
    added = estimates.client.post(
        "/api/v1/pricing/prices",
        json={
            "item": OPUS["model"],
            "path": OPUS["path"],
            "currency": "USD",
            "starts_on": today,
            "read_on": today,
            "source_note": "Made up",
            "rates": [{"input": "1", "output": "2"}],
            "replace_id": old.id if str(old.starts_on) == today else None,
            "reason": "Made up",
        },
    )
    assert added.status_code == 201, added.text
    assert estimates.get(saved["id"])["changed_since"] == ["The price of claude-opus-5-6 changed."]


# --- overrides


def test_a_line_without_an_answer_is_blocked_and_cannot_be_overruled(
    estimates: Estimates,
) -> None:
    assert estimates.start()["code"] == "no_verdict"
    estimates.save()
    assert estimates.start()["code"] == "no_verdict"
    refused = estimates.overrule()
    assert (refused.status_code, refused.json()["code"]) == (409, "fit.nothing_to_overrule")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"reason": "  "}, "fit.override_reason_needed"),
        ({"approver": " "}, "fit.override_name_needed"),
        ({"ends_on": "2020-01-01"}, "fit.override_end_invalid"),
        ({"ends_on": "2099-01-01"}, "fit.override_end_invalid"),
    ],
)
def test_an_override_needs_a_name_a_reason_and_an_end(
    estimates: Estimates, no: dict[str, Any], change: dict[str, str], code: str
) -> None:
    assert no
    refused = estimates.overrule(**change)
    assert (refused.status_code, refused.json()["code"]) == (422, code)
    assert estimates.start()["allowed"] is False


def test_an_override_can_be_ended_and_replaced(estimates: Estimates, no: dict[str, Any]) -> None:
    assert no
    first = estimates.overrule().json()
    second = estimates.overrule(kind="speed", reason="Answers have to come in 200 ms.").json()
    assert estimates.start()["override_id"] == second["id"]
    url = f"{URL}/overrides"
    again = estimates.client.post(f"{url}/{first['id']}/end", json={"reason": "Not needed."})
    assert again.json()["code"] == "fit.override_over"
    ended = estimates.client.post(f"{url}/{second['id']}/end", json={"reason": "Not needed."})
    assert (ended.status_code, ended.json()["active"]) == (200, False)
    assert estimates.start()["code"] == "verdict_is_no"


@pytest.fixture
def clock(workspace: object) -> tuple[FitService, Callable[[int], None]]:
    """The service itself, with a clock that a test can move by days."""
    assert workspace
    now = [datetime(2026, 12, 28, 23, 30, tzinfo=UTC)]
    service = FitService(now=lambda: now[0])

    def move(days: int) -> None:
        now[0] += timedelta(days=days)

    return service, move


def test_an_override_that_ended_blocks_again(
    clock: tuple[FitService, Callable[[int], None]],
) -> None:
    from nx_engine.contracts.fit import OverrideReason
    from nx_engine.modules.fit.estimate.inputs import FitEstimateInputs
    from nx_engine.modules.fit.verdict.facts import FitTaskAnswers

    service, move = clock
    values = FitEstimateInputs.model_validate(inputs(replaces=HAIKU))
    service.estimates.save(CLAIMS_LINE_ID, values)
    service.verdict_service.decide(CLAIMS_LINE_ID, FitTaskAnswers())
    service.overrule(
        CLAIMS_LINE_ID,
        approver="Sample Approver",
        kind=OverrideReason.PRIVACY,
        reason="Made up.",
        ends_on=date(2026, 12, 29),
    )
    move(1)  # the last day counts until 24:00 UTC
    assert service.may_start(CLAIMS_LINE_ID, RunKind.TUNE).allowed
    move(1)
    blocked = service.may_start(CLAIMS_LINE_ID, RunKind.TUNE)
    assert (blocked.allowed, blocked.code) == (False, "override_ended")
    assert "ended on 2026-12-29" in blocked.reason
    assert service.active_override(CLAIMS_LINE_ID) is None
    assert len(service.overrides(CLAIMS_LINE_ID)) == 1


# --- the first values


def import_use(client: TestClient, path: Path) -> None:
    file = client.post(f"{URL}/usage/files", json={"path": str(path)}).json()
    body = {"file_id": file["id"], "project_id": CLAIMS_PROJECT_ID, "mapping": file["mapping"]}
    started = client.post(f"{URL}/usage/imports", json=body)
    assert started.status_code == 202, started.text
    while client.get(f"{URL}/usage/imports/{started.json()['id']}").json()["state"] == "running":
        pass


def test_the_first_values_come_from_the_imported_use(estimates: Estimates, tmp_path: Path) -> None:
    lines = ["date,task,model,requests,input tokens,output tokens,cached tokens"]
    # 73 days with 10,000 input and 2,500 output tokens, of which one day has ten times as much
    for number in range(73):
        day = date(2026, 10, 1) + timedelta(days=number)
        times = 10 if number == 5 else 1
        lines.append(
            f"{day},Letters,claude-opus-5-6,{4 * times},{8000 * times},{2000 * times},{800 * times}"
        )
    lines.append("2026-10-01,Letters,claude-haiku-5-5,1,100,50,0")
    lines.append("2026-10-01,Other,claude-opus-5-6,1,100,50,0")
    path = tmp_path / "use.csv"
    path.write_text("\n".join(lines), encoding="utf-8")
    import_use(estimates.client, path)

    url = f"{URL}/estimates/proposal"
    asked = estimates.client.get(url, params={"line_id": CLAIMS_LINE_ID}).json()
    assert asked["tasks"] == ["Letters", "Other"]
    assert asked["inputs"]["volume"] is None

    params = {"line_id": CLAIMS_LINE_ID, "task": "Letters"}
    found = estimates.client.get(url, params=params).json()
    values = found["inputs"]
    # 820,000 tokens in 73 days are 341,667 in a month of 365 ÷ 12 days
    assert values["volume"] == "341667"
    assert values["input_share"] == "0.8000"
    assert values["cached_share_of_input"] == "0.1000"
    assert values["typical_input_tokens"] == 2000
    assert values["replaces"] == OPUS
    assert values["serving"]["peak_factor"] == "8.9"
    assert values["dataset_version_id"] == CHAT_VERSION_ID
    assert any("claude-haiku-5-5" in note for note in found["notes"])

    saved = estimates.save(volume="341667", task="Letters")
    assert saved["changed_since"] == []
    path.write_text("\n".join([*lines, "2026-12-20,Letters,x,1,1,1,0"]), encoding="utf-8")
    import_use(estimates.client, path)
    assert estimates.get(saved["id"])["changed_since"] == [
        "Newer token use was imported from use.csv."
    ]
