"""What the plan says before anything is paid for: warnings, problems and one estimate."""

from __future__ import annotations

import dataclasses
import math
from typing import Any

import pytest

from nx_engine.contracts.compute import FitResult
from nx_engine.contracts.cost import THIS_COMPUTER, BudgetScope
from nx_engine.contracts.llm import ModelRoute, Place
from nx_engine.contracts.pricing import Money, Pricing, PurchasePath
from nx_engine.core import registry
from nx_engine.fakes.catalogue import (
    CONDITIONAL_ID,
    LOCKED_TEACHER_ID,
    OPEN_STUDENT_ID,
    OPEN_TEACHER_ID,
    OTHER_STUDENT_ID,
    UNKNOWN_TERMS_ID,
    make_model,
)
from nx_engine.fakes.compute import FakeCompute, laptop
from nx_engine.fakes.fit import BLOCKED_LINE_ID
from nx_engine.fakes.pricing import SAMPLE_GPU, SAMPLE_GPU_PRICES, SAMPLE_OWN_GPU, FakePricing
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

from .conftest import Bench, Make, codes
from .stand_ins import HOSTED_ID, made_up_price

DOLLAR = 1_000_000


def hosted(choices: dict[str, Any], amount: str = "25.00", **changes: Any) -> dict[str, Any]:
    budget = {"amount": amount, "currency": "USD"}
    return choices | {"teacher_id": HOSTED_ID, "budget": budget} | changes


# --- the first acceptance criterion ------------------------------------------


def test_a_teacher_a_student_prompts_and_a_budget_are_enough(bench: Bench, choices: Make) -> None:
    plan = bench.plan(choices())
    assert plan["problems"] == []
    assert plan["can_start"]
    assert plan["teacher"]["name"] == "Sample Open Teacher 30B"
    assert plan["student"]["name"] == "Sample Open Student 4B"
    assert plan["test_set_name"] == "Sample: Claims triage cases", "the one with the most cases"
    assert plan["sample"]
    assert not bench.security.audit.entries[1:], "a plan changes nothing"


# --- the licence -------------------------------------------------------------


@pytest.mark.parametrize("model", [LOCKED_TEACHER_ID, UNKNOWN_TERMS_ID, CONDITIONAL_ID])
def test_a_locked_teacher_cannot_be_chosen_and_the_reason_is_shown(
    bench: Bench, choices: Make, model: str
) -> None:
    options = bench.get("/options", project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    shown = {one["id"]: one for one in options["teachers"]}
    assert shown[model]["blocked_reason"]
    assert shown[model]["blocked_next_step"]
    assert shown[OPEN_TEACHER_ID]["blocked_reason"] is None

    body = choices(teacher_id=model)
    plan = bench.plan(body)
    assert codes(plan)[0].startswith("catalogue.")
    assert plan["problems"][0]["detail"] == shown[model]["blocked_reason"]
    refused = bench.post("/runs", {"choices": body, "confirmed": plan["digest"]}, status=409)
    assert refused["code"] == codes(plan)[0]


def test_an_approved_teacher_can_be_chosen(bench: Bench, choices: Make) -> None:
    bench.catalogue.approve(HOSTED_ID, line_id=CLAIMS_LINE_ID)
    plan = bench.plan(hosted(choices()))
    assert plan["can_start"], plan["problems"]
    assert not plan["teacher"]["stays_here"], "the screen says that the texts leave the computer"


def test_a_hosted_model_is_no_student(bench: Bench) -> None:
    options = bench.get("/options", project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    assert HOSTED_ID not in [one["id"] for one in options["students"]]


# --- corner cases ------------------------------------------------------------


@pytest.mark.parametrize(
    ("teacher", "student", "words"),
    [
        (OTHER_STUDENT_ID, OPEN_STUDENT_ID, "is larger than the teacher"),
        (OPEN_STUDENT_ID, OPEN_STUDENT_ID, "are the same model"),
        ("sample-twin", OPEN_STUDENT_ID, "is as large as the teacher"),
    ],
)
def test_a_student_as_large_as_the_teacher_gives_a_warning(
    bench: Bench, choices: Make, teacher: str, student: str, words: str
) -> None:
    twin = make_model("sample-twin", parameters=4_000_000_000)
    bench.catalogue.models[twin.id] = twin
    bench.catalogue.put_local_files(twin.id, bench.catalogue.local_files(OPEN_TEACHER_ID).folder)
    plan = bench.plan(choices(teacher_id=teacher, student_id=student))
    assert words in " ".join(plan["warnings"])
    assert plan["can_start"], plan["problems"]
    usual = bench.plan(choices())
    assert "teacher" not in " ".join(w for w in usual["warnings"] if "large" in w)


def test_fewer_than_100_prompts_give_a_warning_with_the_reason(bench: Bench, choices: Make) -> None:
    few = bench.plan(choices(prompts=99))
    warning = next(w for w in few["warnings"] if w.startswith("99 prompts are few"))
    assert "sees too little of the task" in warning
    assert few["can_start"]
    enough = bench.plan(choices(prompts=100))
    assert not any("are few" in w for w in enough["warnings"])


def test_a_teacher_that_does_not_fit_offers_a_server_or_another_teacher(
    bench: Bench, choices: Make
) -> None:
    bench.catalogue.too_large.add(OPEN_TEACHER_ID)
    bench.catalogue.approve(HOSTED_ID)
    plan = bench.plan(choices())
    (problem,) = plan["problems"]
    assert problem["code"] == "distill.teacher_does_not_fit"
    assert "GPU server" in problem["next_step"]
    offered = plan["alternatives"]
    assert [one["id"] for one in offered] == [HOSTED_ID], "allowed, able, and no smaller model"
    assert all(one["blocked_reason"] is None for one in offered)

    bench.llm.routes[OPEN_TEACHER_ID] = ModelRoute(
        place=Place.CONNECTION,
        detail="The connection “Sample GPU server” answers.",
        stays_here=True,
        price_path="own_gpu:sample-datacentre",
        parallel=4,
    )
    assert "distill.teacher_does_not_fit" not in codes(bench.plan(choices()))


def test_a_teacher_that_nothing_can_run_says_how_to_connect_it(bench: Bench, choices: Make) -> None:
    bench.catalogue.approve(HOSTED_ID)
    bench.llm.routes[HOSTED_ID] = ModelRoute(
        place=Place.NOWHERE, detail="Nothing is connected.", next_step="Add a connection."
    )
    plan = bench.plan(hosted(choices()))
    assert plan["problems"] == [
        {
            "code": "distill.teacher_not_connected",
            "detail": "Nothing is connected.",
            "next_step": "Add a connection.",
        }
    ]
    assert [one["id"] for one in plan["alternatives"]] == [OPEN_TEACHER_ID]


# --- the budget --------------------------------------------------------------


def dollars(cost: dict[str, Any]) -> tuple[int, int]:
    """Low and high, in millionths. Large numbers travel as text."""
    assert cost["currency"] == "USD"
    return int(cost["low_micros"]), int(cost["high_micros"])


def test_one_estimate_with_teacher_and_training(bench: Bench, choices: Make) -> None:
    """400 prompts of 18 tokens at 1.00, and answers of up to 1,024 tokens at 10.00 a million, with
    up to 4,096 for the reasoning steps that a hosted model may need. The stand-in says 1 to 2
    dollars for the training."""
    bench.catalogue.approve(HOSTED_ID)
    plan = bench.plan(hosted(choices(prompts=400)))
    estimate = plan["estimate"]
    teacher = estimate["teacher"]
    assert (teacher["prompts"], teacher["answers"]) == (400, 400)
    asked = 400 * (len("Sample question 00000 about a claim?") // 4 + 8)
    assert int(teacher["input_tokens"]) == asked
    assert int(teacher["high_output_tokens"]) == 400 * (1024 + 4096)
    low, high = asked + 400 * 1024 * 10 // 8, asked + 400 * (1024 + 4096) * 10
    assert dollars(teacher["cost"]) == (low, high)
    assert dollars(estimate["training"]["cost"]) == (DOLLAR, 2 * DOLLAR)
    # Before that, the teacher answers the test set. Its questions count as long as the prompts.
    cases = bench.evaluation.get_test_set(plan["test_set_id"]).open_cases
    asked = cases * asked // 400
    test_low, test_high = (
        asked + cases * 1024 * 10 // 8,
        asked + cases * (1024 + 4096) * 10,
    )
    assert estimate["test"]["cases"] == cases
    assert dollars(estimate["test"]["cost"]) == (test_low, test_high)
    assert dollars(estimate["total"]) == (
        low + test_low + DOLLAR,
        high + test_high + 2 * DOLLAR,
    )
    assert estimate["budget"]["covers_all"] is True


def test_the_budget_does_not_pay_for_the_test(bench: Bench, choices: Make) -> None:
    """It covers the answers and the training to the cent, and the test comes on top."""
    bench.catalogue.approve(HOSTED_ID)
    estimate = bench.plan(hosted(choices(prompts=400)))["estimate"]
    needed = dollars(estimate["teacher"]["cost"])[1] + 2 * DOLLAR
    enough = {"amount": f"{math.ceil(needed / 10_000) / 100:.2f}", "currency": "USD"}
    plan = bench.plan(hosted(choices(prompts=400, budget=enough)))
    assert plan["can_start"], plan["problems"]
    assert dollars(plan["estimate"]["total"])[1] > needed


def test_a_teacher_on_this_computer_costs_nothing(bench: Bench, choices: Make) -> None:
    estimate = bench.plan(choices())["estimate"]
    assert dollars(estimate["teacher"]["cost"]) == (0, 0)
    assert dollars(estimate["total"]) == (DOLLAR, 2 * DOLLAR)


def test_a_budget_for_a_part_offers_a_sample_or_a_higher_budget(
    bench: Bench, choices: Make
) -> None:
    """The training needs up to 2.00, so 1.00 of the 3.00 is left, and the teacher needs 20.49."""
    bench.catalogue.approve(HOSTED_ID)
    body = hosted(choices(prompts=400), "3.00")
    plan = bench.plan(body)
    assert codes(plan) == ["distill.budget_covers_part"]
    part = plan["estimate"]["budget"]
    assert part["covers_all"] is False
    assert 0 < part["covers_prompts"] < 400
    assert str(part["covers_prompts"]) in plan["problems"][0]["next_step"]
    assert part["needed"] in plan["problems"][0]["next_step"]

    sample = bench.plan(body | {"use_prompts": part["covers_prompts"]})
    assert sample["can_start"], sample["problems"]
    one_more = bench.plan(body | {"use_prompts": part["covers_prompts"] + 1})
    assert codes(one_more) == ["distill.budget_covers_part"], "the offer is the largest sample"
    assert bench.plan(hosted(body, part["needed"]))["can_start"]
    less = f"{float(part['needed']) - 0.01:.2f}"
    assert not bench.plan(hosted(body, less))["can_start"], "the offer is the smallest budget"

    assert plan["can_accept_part"]
    assert bench.plan(body | {"accept_part": True})["can_start"], "it stops when it is used up"


def test_a_budget_that_is_too_small_even_for_short_answers(bench: Bench, choices: Make) -> None:
    bench.catalogue.approve(HOSTED_ID)
    body = hosted(choices(prompts=400), "2.20")
    plan = bench.plan(body)
    assert codes(plan) == ["distill.budget_too_small"]
    assert not plan["can_accept_part"]
    assert not bench.plan(body | {"accept_part": True})["can_start"]
    nothing = bench.plan(hosted(body, "1.00"))
    assert nothing["estimate"]["budget"]["covers_prompts"] == 0
    assert "sample of" not in nothing["problems"][0]["next_step"]


def test_a_price_that_nobody_knows_stops_the_start(bench: Bench, choices: Make) -> None:
    bench.catalogue.approve(HOSTED_ID)
    registry.current().provide(Pricing, FakePricing(token_prices=[]))
    plan = bench.plan(hosted(choices()))
    assert codes(plan) == ["distill.price_unknown"]
    assert plan["estimate"]["teacher"]["cost"]["high_micros"] is None
    assert plan["estimate"]["total"]["high_micros"] is None


def test_a_budget_in_another_currency_is_not_compared(bench: Bench, choices: Make) -> None:
    bench.catalogue.approve(HOSTED_ID)
    registry.current().provide(Pricing, FakePricing(token_prices=[made_up_price(currency="EUR")]))
    assert codes(bench.plan(hosted(choices()))) == ["distill.budget_currency"]


# --- a teacher that is paid by the hour ----------------------------------------


def by_the_hour(bench: Bench, *, path: str = SAMPLE_OWN_GPU, count: int = 1) -> None:
    """The made-up price of this GPU is 4.00 for an hour."""
    bench.llm.routes[OPEN_TEACHER_ID] = ModelRoute(
        place=Place.CONNECTION,
        detail="The connection “Sample server” answers.",
        price_path=path,
        gpu=SAMPLE_GPU,
        gpu_count=count,
        parallel=4,
    )


def test_a_teacher_by_the_hour_can_start_and_the_budget_stops_it(
    bench: Bench, choices: Make
) -> None:
    by_the_hour(bench, count=2)
    plan = bench.plan(choices(budget={"amount": "25.00", "currency": "USD"}))
    assert plan["can_start"], plan["problems"]
    teacher = plan["estimate"]["teacher"]
    assert teacher["by_the_hour"]
    assert teacher["cost"]["high_micros"] is None, "nobody knows how many hours it needs"
    assert "8.00 USD for an hour of 2 × sample-gpu" in teacher["cost"]["basis"]
    assert plan["estimate"]["total"]["high_micros"] is None
    assert "paid by the hour" in plan["estimate"]["total"]["basis"]
    # The training needs up to 2.00, so 23.00 of the 25.00 is left.
    assert any("asks when it has used 23.00 USD" in warning for warning in plan["warnings"])


def test_the_ledger_gets_the_limit_of_a_teacher_by_the_hour(bench: Bench, choices: Make) -> None:
    by_the_hour(bench)
    run = bench.start(choices(budget={"amount": "25.00", "currency": "USD"}))
    ((limit, _),) = bench.cost.budgets(BudgetScope.JOB, run["id"])
    assert limit.limit == Money.from_decimal("23", "USD")


def test_a_budget_that_the_training_uses_up_leaves_nothing_for_the_hours(
    bench: Bench, choices: Make
) -> None:
    by_the_hour(bench)
    plan = bench.plan(choices(budget={"amount": "2.00", "currency": "USD"}))
    assert codes(plan) == ["distill.budget_too_small"]
    assert "nothing is left for the teacher" in plan["problems"][0]["detail"]


def test_a_budget_in_another_currency_cannot_count_hours(bench: Bench, choices: Make) -> None:
    by_the_hour(bench)
    plan = bench.plan(choices(budget={"amount": "25.00", "currency": "EUR"}))
    assert codes(plan) == ["distill.budget_currency"]


def test_a_rented_gpu_without_a_price_stops_the_start(bench: Bench, choices: Make) -> None:
    by_the_hour(bench, path="own_gpu:another-place")
    assert codes(bench.plan(choices())) == ["distill.price_unknown"]


def test_this_computer_is_free_until_its_gpu_has_a_price(bench: Bench, choices: Make) -> None:
    by_the_hour(bench, path=THIS_COMPUTER)
    teacher = bench.plan(choices())["estimate"]["teacher"]
    assert not teacher["by_the_hour"]
    assert dollars(teacher["cost"]) == (0, 0)
    (price,) = SAMPLE_GPU_PRICES
    here = dataclasses.replace(price, path=PurchasePath.parse(THIS_COMPUTER))
    registry.current().provide(Pricing, FakePricing(gpu_prices=[here]))
    assert bench.plan(choices())["estimate"]["teacher"]["by_the_hour"]


# --- what else stands in the way ---------------------------------------------


def test_a_line_without_a_test_set_cannot_start(bench: Bench, choices: Make) -> None:
    bench.evaluation.test_sets.clear()
    assert codes(bench.plan(choices())) == ["distill.no_test_set"]


def test_the_fit_check_has_a_say(bench: Bench, choices: Make) -> None:
    body = {"line_id": BLOCKED_LINE_ID, "name": "A", "file_name": "a.txt"}
    made = bench.post("/prompt-sets/from-file", body | {"content_base64": "T25lPw=="}, status=201)
    plan = bench.plan(choices(prompts=made["id"], line_id=BLOCKED_LINE_ID))
    assert "fit.verdict_is_no" in codes(plan)


def test_files_that_are_not_here_have_to_be_fetched_first(bench: Bench, choices: Make) -> None:
    del bench.catalogue._folders[OPEN_STUDENT_ID]
    plan = bench.plan(choices())
    assert len(plan["problems"]) == 1
    assert "Sample Open Student 4B" in plan["problems"][0]["detail"]
    assert not plan["student"]["files_here"]


def test_without_a_gpu_the_student_needs_a_server(
    bench: Bench, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bench.compute, "machine", laptop())
    assert "distill.no_gpu" in codes(bench.plan(choices()))


def test_a_training_that_does_not_fit_can_be_overruled_with_a_reason(
    bench: Bench, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bench.compute, "forced_fit", FitResult.DOES_NOT_FIT)
    body = choices()
    plan = bench.plan(body)
    assert codes(plan) == ["compute.does_not_fit"]
    assert plan["can_override"]
    assert bench.plan(body | {"override_reason": "I know this GPU."})["can_start"]


def test_long_prompts_are_announced(bench: Bench, choices: Make) -> None:
    long = bench.add_file("word " * 40_000 + "\nShort?")["id"]
    words = " ".join(bench.plan(choices(prompts=long))["warnings"])
    assert "more than the 32,768 that Sample Open Teacher 30B takes" in words
    assert "A row can be longer than" in words


def test_unknown_choices_are_named(bench: Bench, choices: Make) -> None:
    body = choices()
    assert (
        "sample-nobody"
        in bench.post("/plan", body | {"teacher_id": "sample-nobody"}, status=404)["detail"]
    )
    assert (
        bench.post("/plan", body | {"target_id": "gone"}, status=422)["code"]
        == "distill.target_not_found"
    )
    assert bench.post("/plan", body | {"studnet_id": "x"}, status=422)


def test_a_model_without_a_fixed_commit_is_refused(bench: Bench, choices: Make) -> None:
    student = bench.catalogue.models[OTHER_STUDENT_ID]
    bench.catalogue.models[student.id] = dataclasses.replace(student, revision=None)
    refused = bench.post("/plan", choices(student_id=student.id), status=422)
    assert refused["code"] == "distill.model_without_commit"


def test_an_estimate_that_compute_cannot_give_leaves_the_sum_open(
    bench: Bench, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nx_engine.contracts.compute import ComputeError

    def nobody_knows(*_: object, **__: object) -> None:
        raise ComputeError("Not built yet.")

    monkeypatch.setattr(FakeCompute, "estimate", nobody_knows)
    plan = bench.plan(choices())
    assert plan["can_start"]
    assert plan["estimate"]["total"]["high_micros"] is None
    assert any("not known" in warning for warning in plan["warnings"])
