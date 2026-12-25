"""Which model gets a request: a table over all kinds of rules, and random policies."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from nx_gateway.decide import (
    Book,
    Candidate,
    Decision,
    Request,
    TaskNotAllowedError,
    Verdict,
    cost_picos,
    decide,
    price_at,
)
from nx_gateway.settings import LOCAL_REGION, Key, Price, Rates, Settings

from .conftest import digest

NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)


def model(target_id: str, **values: Any) -> dict[str, Any]:
    return {
        "id": target_id,
        "name": f"Sample: {target_id}",
        "kind": "open",
        "base_url": "https://models.example/v1",
        "region": "eu",
    } | values


def price(input_micros: int, output_micros: int = 0, **values: Any) -> dict[str, Any]:
    rates = [{"input_micros": input_micros, "output_micros": output_micros}]
    return {
        "id": f"price-{input_micros}",
        "currency": "USD",
        "starts_on": "2026-01-01",
        "rates": rates,
    } | values


def passed(*tasks: str) -> list[dict[str, Any]]:
    return [{"task": task, "evaluation_id": f"run-{task}"} for task in tasks]


#: Every price here is made up.
MODELS = [
    model("usual", kind="frontier", region="us", prices=[price(4_000_000)]),
    model("cheap", region="us", prices=[price(1_000)], proofs=passed("triage")),
    model("tuned", kind="tuned", region=LOCAL_REGION, is_free=True, proofs=passed("triage")),
    model("eu", prices=[price(2_000_000)], proofs=passed("triage")),
    model("unpriced", proofs=passed("triage")),
    model("untested", prices=[price(1)]),
    model(
        "ended",
        proofs=passed("triage"),
        refusal={"code": "router.not_released", "reason": "The release has ended."},
    ),
]
AGENT = {"id": "agent", "slug": "claims", "name": "Sample: Claims agent", "project_id": "p"}


def rule(*candidates: str, **values: Any) -> dict[str, Any]:
    return {"id": "rule", "name": "Triage", "candidates": candidates} | values


def book(
    agent: dict[str, Any] | None = None, targets: list[dict[str, Any]] = MODELS, **policy: Any
) -> Book:
    document = {
        "schema": "nx.gateway/v1",
        "targets": targets,
        "agents": [AGENT | {"target_id": "usual"} | (agent or {})],
        "policy": {
            "version_id": "version",
            "number": 3,
            "tasks": ["triage", "letters"],
            "data_classes": ["public", "personal"],
            "regions": ["eu", "us"],
            "user_groups": ["staff"],
        }
        | policy,
    }
    return Book(Settings.model_validate(document))


def ask(
    book: Book, *, tasks: tuple[str, ...] | None = None, at: datetime = NOW, **values: Any
) -> Decision:
    fields: dict[str, Any] = {"named_task": "triage", "input_tokens": 1_000} | values
    key = Key(id="key", agent_id="agent", digest=digest("sample"), tasks=tasks)
    return decide(book, Request(agent_id="agent", at=at, **fields), key)


def of(decision: Decision, target_id: str) -> Candidate:
    return next(c for c in decision.candidates if c.target_id == target_id)


# Proof, then price


def test_the_cheapest_model_with_proof_gets_the_task() -> None:
    decision = ask(book(rules=[rule("eu", "cheap", "untested")]))
    assert decision.plan == ("cheap", "eu", "usual")
    assert decision.task == "triage"
    assert of(decision, "cheap").verdict is Verdict.CHOSEN
    assert of(decision, "cheap").proof is not None
    assert of(decision, "eu").verdict is Verdict.NOT_NEEDED
    untested = of(decision, "untested")
    assert (untested.verdict, untested.reason_code) == (Verdict.REFUSED, "router.not_passed")
    assert "lowest known price" in decision.reason


def test_a_model_on_this_computer_costs_nothing_extra() -> None:
    decision = ask(book(rules=[rule("cheap", "tuned")]))
    assert decision.plan[0] == "tuned"
    assert of(decision, "tuned").cost_picos == 0


def test_an_unknown_price_never_speaks_for_a_model() -> None:
    decision = ask(book(rules=[rule("unpriced", "eu")]))
    assert decision.plan[:2] == ("eu", "unpriced")
    assert of(decision, "unpriced").cost_picos is None


def test_the_written_order_can_decide_instead_of_the_price() -> None:
    decision = ask(book(rules=[rule("eu", "cheap", choose="in_order")]))
    assert decision.plan[:2] == ("eu", "cheap")
    assert of(decision, "eu").cost_picos is not None


@pytest.mark.parametrize("choose", ["cheapest", "in_order"])
def test_the_last_model_of_a_rule_comes_after_every_other_one(choose: str) -> None:
    decision = ask(book(rules=[rule("cheap", "eu", "unpriced", choose=choose, last="cheap")]))
    assert decision.plan == ("eu", "unpriced", "usual", "cheap")
    assert of(decision, "cheap").reason_code == "router.last_model"
    assert of(decision, "cheap").verdict is Verdict.NOT_NEEDED
    # It stays under the same limits and tests as any other model.
    only = ask(book(rules=[rule("cheap", last="cheap")], limits=[NO_FRONTIER]))
    assert only.plan == ("cheap",)
    assert ask(book(rules=[rule("eu", "ended", last="ended")])).plan == ("eu", "usual")


def test_the_last_model_is_one_of_the_rule() -> None:
    with pytest.raises(ValueError, match="one of its candidates"):
        book(rules=[rule("cheap", last="eu")])


def test_prices_in_two_currencies_are_never_compared() -> None:
    models = [
        model("dollar", prices=[price(9)], proofs=passed("triage")),
        model("euro", prices=[price(1, currency="EUR")], proofs=passed("triage")),
        *MODELS,
    ]
    decision = ask(book(targets=models, rules=[rule("dollar", "euro")]))
    assert decision.plan[:2] == ("dollar", "euro")
    assert of(decision, "dollar").reason_code == "router.currencies_differ"


def test_a_version_that_lost_its_release_gets_nothing() -> None:
    decision = ask(book(rules=[rule("ended")]))
    assert decision.plan == ("usual",)
    assert of(decision, "ended").reason == "The release has ended."


# Where nothing is proven, everything stays where it is


@pytest.mark.parametrize(
    ("policy", "request_values", "words"),
    [
        ({"rules": [rule("untested")]}, {}, "no model of the rule “Triage” may answer"),
        ({"rules": [rule("cheap", when={"tasks": ["letters"]})]}, {}, "no rule fits"),
        ({"rules": [rule("cheap")]}, {"named_task": None}, "no task was named"),
        ({"rules": [rule("cheap")]}, {"named_task": "other"}, "the policy does not know"),
        ({}, {}, "no rule fits the task “triage”"),
    ],
)
def test_without_proof_the_usual_model_answers(
    policy: dict[str, Any], request_values: dict[str, Any], words: str
) -> None:
    decision = ask(book(**policy), **request_values)
    assert decision.plan == ("usual",)
    assert words in decision.reason
    assert decision.unknown_task is (request_values.get("named_task") == "other")


def test_a_gateway_without_a_policy_passes_requests_through() -> None:
    document = book().settings.model_dump(by_alias=True) | {"policy": None}
    decision = ask(Book(Settings.model_validate(document)))
    assert decision.plan == ("usual",)
    assert decision.policy_version_id is None


def test_a_tuned_model_never_gets_a_task_it_was_not_tested_for() -> None:
    settings = book({"target_id": "tuned"})
    assert ask(settings, named_task="triage").plan == ("tuned",)
    assert ask(settings, named_task=None).plan == ("tuned",)
    decision = ask(settings, named_task="letters")
    assert decision.plan == ()
    assert of(decision, "tuned").reason_code == "router.not_passed"


# Hard limits


EU_ONLY = {
    "id": "limit",
    "name": "Personal data stays in the EU",
    "when": {"data_classes": ["personal"]},
    "regions": ["eu"],
}
NO_FRONTIER = {"id": "limit-2", "name": "No frontier models", "kinds": ["open", "tuned"]}


def test_a_hard_limit_wins_over_the_price() -> None:
    policy = book(rules=[rule("cheap", "eu")], limits=[EU_ONLY])
    decision = ask(policy, data_class="personal")
    assert decision.plan == ("eu",)
    assert decision.limit_ids == ("limit",)
    assert of(decision, "cheap").reason_code == "router.region_not_allowed"
    assert of(decision, "usual").verdict is Verdict.REFUSED
    assert ask(policy, data_class="public").plan == ("cheap", "eu", "usual")


@pytest.mark.parametrize("data_class", [None, "", "Personal", "personal ", "something else"])
def test_a_missing_or_unknown_value_counts_as_the_strictest(data_class: str | None) -> None:
    policy = book(rules=[rule("cheap", "eu")], limits=[EU_ONLY])
    assert ask(policy, data_class=data_class).plan == ("eu",)


def test_the_region_of_the_request_is_a_hard_limit() -> None:
    policy = book(rules=[rule("cheap", "eu", "tuned", choose="in_order")])
    assert ask(policy, region="eu").plan == ("eu", "tuned")
    assert ask(policy, region="mars").plan == ("tuned",)


def test_a_model_in_an_unknown_region_never_satisfies_a_region_limit() -> None:
    nowhere = [model("usual", region=None)]
    decision = ask(book(targets=nowhere, limits=[EU_ONLY]), data_class="personal")
    assert decision.plan == ()
    assert "unknown region" in of(decision, "usual").reason


def test_a_kind_of_model_can_be_forbidden() -> None:
    decision = ask(book(rules=[rule("cheap")], limits=[NO_FRONTIER]))
    assert decision.plan == ("cheap",)
    assert of(decision, "usual").reason_code == "router.kind_not_allowed"


def test_no_model_is_allowed() -> None:
    decision = ask(book(limits=[EU_ONLY]), data_class="personal")
    assert decision.plan == ()
    assert decision.reason == "No model is allowed for this request."


# Rules, tasks and keys


def test_the_written_order_decides_between_two_rules_and_both_are_named() -> None:
    first = rule("eu", id="first", name="First")
    second = rule("cheap", id="second", name="Second")
    decision = ask(book(rules=[first, rule("cheap", id="x", when={"agents": ["b"]}), second]))
    assert decision.rule_ids == ("first", "second")
    assert decision.plan[0] == "eu"
    assert "“First” decided" in decision.reason
    assert "1 more fit" in decision.reason


@pytest.mark.parametrize(
    ("when", "values", "fits"),
    [
        ({"agents": ["agent"]}, {}, True),
        ({"agents": ["other"]}, {}, False),
        ({"tasks": ["triage"]}, {}, True),
        ({"tasks": ["letters"]}, {}, False),
        ({"data_classes": ["public"]}, {"data_class": "public"}, True),
        ({"data_classes": ["public"]}, {}, False),
        ({"regions": ["eu"]}, {"region": "eu"}, True),
        ({"regions": ["us"]}, {"region": "eu"}, False),
        ({"user_groups": ["staff"]}, {"user_group": "staff"}, True),
        ({"user_groups": ["staff"]}, {"user_group": "guests"}, False),
        ({"tasks": ["triage"], "regions": ["us"]}, {"region": "eu"}, False),
    ],
)
def test_a_rule_fits_by_each_field(
    when: dict[str, Any], values: dict[str, Any], fits: bool
) -> None:
    decision = ask(book(rules=[rule("eu", when=when)]), **values)
    assert decision.rule_ids == (("rule",) if fits else ())


def test_what_is_set_for_the_agent_counts_more_than_what_it_says() -> None:
    policy = book({"data_class": "personal"}, rules=[rule("cheap", "eu")], limits=[EU_ONLY])
    assert ask(policy, data_class="public").plan == ("eu",)


def test_a_rule_recognises_a_task_that_nobody_named() -> None:
    policy = book(
        rules=[rule("eu")],
        task_rules=[
            {"id": "t1", "task": "letters", "agents": ["other"]},
            {"id": "t2", "task": "letters", "has_tools": True},
            {"id": "t3", "task": "triage", "names": ["old-model-name"]},
        ],
    )
    assert ask(policy, named_task="old-model-name").task == "triage"
    assert ask(policy, named_task="old-model-name", has_tools=True).task == "letters"
    assert ask(policy, named_task="unheard").task is None


def test_the_key_decides_which_task_it_is() -> None:
    policy = book(rules=[rule("cheap", when={"tasks": ["triage"]})])
    # A key for one task: another name does not lead to another model.
    decision = ask(policy, named_task="letters", tasks=("triage",))
    assert (decision.task, decision.plan[0]) == ("triage", "cheap")
    assert ask(policy, named_task="triage", tasks=("triage", "letters")).task == "triage"
    with pytest.raises(TaskNotAllowedError):
        ask(policy, named_task="triage", tasks=("letters", "other"))
    with pytest.raises(TaskNotAllowedError):
        ask(policy, named_task="unheard", tasks=("letters", "other"))


# Prices


def test_the_price_of_the_day_counts() -> None:
    prices = [price(9), price(5, id="new", starts_on="2027-01-01")]
    target = Settings.model_validate(
        {"schema": "nx.gateway/v1", "targets": [model("m", prices=prices)]}
    ).targets[0]
    before, after = datetime(2026, 12, 31, 23, 59, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)
    first, second = price_at(target, before), price_at(target, after)
    assert first is not None
    assert second is not None
    assert (first.id, second.id) == ("price-9", "new")
    assert price_at(target, datetime(2025, 1, 1, tzinfo=UTC)) is None


def test_two_prices_from_the_same_day_are_no_price() -> None:
    target = Settings.model_validate(
        {
            "schema": "nx.gateway/v1",
            "targets": [model("m", prices=[price(9), price(5)])],
        }
    ).targets[0]
    assert price_at(target, NOW) is None


def test_the_cost_is_exact_and_knows_long_prompts_and_the_cache() -> None:
    sample = Price(
        id="p",
        currency="USD",
        starts_on=date(2026, 1, 1),
        rates=(
            Rates(input_micros=3, output_micros=15, cached_input_micros=1),
            Rates(over_input_tokens=1_000, input_micros=6, output_micros=30),
        ),
    )
    assert cost_picos(sample, 1_000, 10, 400) == 600 * 3 + 400 * 1 + 10 * 15
    assert cost_picos(sample, 1_001, 10, 1) == 1_001 * 6 + 10 * 30


# Random policies


NAMES = ("a", "b", "c")
some = st.lists(st.sampled_from(NAMES), max_size=2, unique=True)
value = st.sampled_from([*NAMES, "unknown", None])
kinds = st.sampled_from(["tuned", "open", "frontier"])


@st.composite
def cases(draw: st.DrawFn) -> tuple[Book, Request]:
    targets = [
        model(
            f"m{number}",
            kind=draw(kinds),
            region=draw(st.sampled_from([*NAMES, LOCAL_REGION, None])),
            proofs=passed(*draw(some)),
            prices=draw(st.lists(st.integers(0, 9).map(price), max_size=1)),
        )
        for number in range(draw(st.integers(1, 5)))
    ]
    ids = [t["id"] for t in targets]
    when = st.fixed_dictionaries(
        {"tasks": some, "data_classes": some, "regions": some, "user_groups": some}
    )
    limits = [
        {"id": f"l{n}", "name": f"L{n}", "when": draw(when), "regions": draw(some)}
        | ({"kinds": draw(st.lists(kinds, max_size=2))} if draw(st.booleans()) else {})
        for n in range(draw(st.integers(0, 3)))
    ]
    rules: list[dict[str, Any]] = [
        {
            "id": f"r{n}",
            "name": f"R{n}",
            "when": draw(when),
            "candidates": draw(st.lists(st.sampled_from(ids), min_size=1, unique=True)),
            "choose": draw(st.sampled_from(["cheapest", "in_order"])),
        }
        for n in range(draw(st.integers(0, 3)))
    ]
    for one in rules:
        one["last"] = draw(st.none() | st.sampled_from(one["candidates"]))
    document = {
        "schema": "nx.gateway/v1",
        "targets": targets,
        "agents": [AGENT | {"target_id": draw(st.sampled_from(ids))}],
        "policy": {
            "version_id": "v",
            "number": 1,
            "tasks": NAMES,
            "data_classes": NAMES,
            "regions": NAMES,
            "user_groups": NAMES,
            "limits": limits,
            "rules": rules,
        },
    }
    if len(ids) > 1 and draw(st.booleans()):
        old, new = draw(st.permutations(ids))[:2]
        document["moves"] = [
            {
                "id": "move",
                "step": 1,
                "task": draw(st.sampled_from(NAMES)),
                "from_target_id": old,
                "to_target_id": new,
                "percent": draw(st.integers(1, 100)),
            }
        ]
    request = Request(
        agent_id="agent",
        conversation="c-1",
        at=NOW,
        named_task=draw(value),
        data_class=draw(value),
        region=draw(value),
        user_group=draw(value),
    )
    return Book(Settings.model_validate(document)), request


@given(cases())
@settings(max_examples=1_500, deadline=None)
def test_no_random_policy_breaks_a_limit_or_skips_the_tests(case: tuple[Book, Request]) -> None:
    """Written apart from the code: it goes through each allowed model and each limit."""
    book, request = case
    policy = book.settings.policy
    assert policy is not None
    decision = decide(book, request)
    task = request.named_task if request.named_task in NAMES else None
    said = {
        "tasks": task,
        "data_classes": request.data_class,
        "regions": request.region,
        "user_groups": request.user_group,
    }
    for target_id in decision.plan:
        target = book.targets[target_id]
        outside = target.region != LOCAL_REGION
        if request.region is not None and outside:
            assert target.region == request.region
        for limit in policy.limits:
            spared = any(
                getattr(limit.when, name)
                and said[name] in set(NAMES) - {*getattr(limit.when, name)}
                for name in said
            )
            if spared:
                continue
            if outside and limit.regions is not None:
                assert target.region in limit.regions
            if limit.kinds is not None:
                assert target.kind in limit.kinds
        if target_id != book.agents["agent"].target_id or target.kind == "tuned":
            assert task is None or task in {p.task for p in target.proofs}
            assert task is not None or target_id == book.agents["agent"].target_id
    assert sum(c.verdict is Verdict.CHOSEN for c in decision.candidates) == bool(decision.plan)
    assert len(set(decision.plan)) == len(decision.plan)
    last = next((r.last for r in policy.rules if r.id in decision.rule_ids), None)
    if last in decision.plan and decision.moving is None:
        assert decision.plan[-1] == last
    if decision.moving is not None:
        move = book.settings.moves[0]
        assert task == move.task
        assert decision.plan[0] in (move.from_target_id, move.to_target_id)
        without = Book(book.settings.model_copy(update={"moves": ()}))
        assert {*decide(without, request).plan} | {move.to_target_id} >= {*decision.plan}
    assert decide(book, request) == decision
