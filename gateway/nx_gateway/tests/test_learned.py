"""A small model chooses between the models of a rule. Every weight and price here is made up."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nx_gateway.decide import LEARNED, Book, Decision, Request, Verdict, decide
from nx_gateway.familiar import hashes_of, learn, words_of
from nx_gateway.learned import Chances, chances_for, facts_of, numbers_of
from nx_gateway.settings import WORD_NUMBERS, Learned, Settings
from nx_gateway.timing import percentile

from .conftest import Gateway, Models, target
from .test_conversations import price as rates
from .test_decide import AGENT, NOW, model, of, passed, price, rule

EASY, HARD = "What is the number of my claim please", "Compare both contracts and explain them"
QUESTIONS = [f"{EASY} {n}" for n in range(40)] + [f"{HARD} {n}" for n in range(40)]
CENT = 10_000 * 1_000_000


def router_model(
    chances: Mapping[str, Mapping[str, float | tuple[float, ...]]], **values: Any
) -> dict[str, Any]:
    """``chances`` says for each model how much a word speaks for a good answer. A tuple has
    another number for each vote."""
    votes = values.get("votes", 4)
    weights = bytearray(WORD_NUMBERS * len(chances) * votes)
    for at, words in enumerate(chances.values()):
        for word, weight in words.items():
            each = weight if isinstance(weight, tuple) else (weight,) * votes
            [number] = numbers_of(hashes_of([word]))
            for vote, one in enumerate(each):
                place = number * len(chances) * votes + at * votes + vote
                weights[place] = round(one * 10) % 256
    columns = len(chances) * votes
    familiar = learn(QUESTIONS)
    assert familiar is not None
    return {
        "id": "learned",
        "task": "triage",
        "better": [{"rule_id": "rule", "target_ids": list(chances)}],
        "models": [{"target_id": name} for name in chances],
        "votes": votes,
        "least_confidence": 0.75,
        "wrong_picos": CENT,
        "currency": "USD",
        "familiar": familiar.model_dump(),
        "words": base64.b64encode(weights).decode(),
        "scales": [0.1] * columns,
        "starts": [0.0] * columns,
        "facts": [[0.0] * 3] * columns,
    } | values


#: The small model answers what has the word "claim", and the big one everything.
MIXED = {"small": {"claim": 9, "contracts": -9}, "big": {"claim": 9, "contracts": 9}}
MODELS = [
    model("usual", kind="frontier", region="us"),
    model("small", region="us", prices=[price(1_000)], proofs=passed("triage")),
    model("big", region="us", prices=[price(1_000_000)], proofs=passed("triage")),
    model("third", region="us", prices=[price(500)], proofs=passed("triage")),
]


def book(
    learned: Mapping[str, Any] | None = None,
    *,
    rules: list[dict[str, Any]] | None = None,
    targets: list[dict[str, Any]] = MODELS,
    moves: tuple[dict[str, Any], ...] = (),
    **policy: Any,
) -> Book:
    document = {
        "schema": "nx.gateway/v1",
        "targets": targets,
        "agents": [AGENT | {"target_id": "usual"}],
        "policy": {
            "version_id": "version",
            "number": 3,
            "tasks": ["triage"],
            "data_classes": ["personal"],
            "rules": rules or [rule("small", "big")],
        }
        | policy,
        "moves": moves,
        "learned": [learned or router_model(MIXED)],
    }
    return Book(Settings.model_validate(document))


def ask(book: Book, text: str, **values: Any) -> Decision:
    fields: dict[str, Any] = {"named_task": "triage", "input_tokens": 1_000} | values
    request = Request(agent_id="agent", at=NOW, **fields)
    return decide(book, request, chances_for=lambda learned: chances_for(learned, text))


# The question


def test_the_same_question_always_has_the_same_chances() -> None:
    learned = Learned.model_validate(router_model(MIXED))
    first, second = chances_for(learned, EASY), chances_for(learned, f"  {EASY.upper()}\n")
    assert first.of["small"][0] == pytest.approx(second.of["small"][0], abs=0.01)
    assert min(first.of["small"]) > 0.9 > 0.1 > max(chances_for(learned, HARD).of["small"])
    assert min(chances_for(learned, HARD).of["big"]) > 0.9


def test_the_facts_about_a_question_stay_between_zero_and_one() -> None:
    for text in ("", "a", "7 8 9", "word " * 50_000, "\n" * 200_000, "日本語のテキスト"):
        assert all(0 <= fact <= 1 for fact in facts_of(text, words_of(text)))
    assert facts_of("claim 12", words_of("claim 12"))[1] == 0.5


def test_a_question_without_words_has_no_chances_from_words() -> None:
    learned = Learned.model_validate(router_model(MIXED))
    assert set(chances_for(learned, "?!").of["small"]) == {0.5}


def test_weights_that_are_not_complete_are_refused() -> None:
    whole = router_model(MIXED)
    for broken in (
        {"words": whole["words"][:-8]},
        {"starts": [0.0]},
        {"facts": [[0.0] * 2] * 8},
        {"models": [{"target_id": "small"}, {"target_id": "small"}]},
        {"wrong_picos": 0},
    ):
        with pytest.raises(ValueError):
            Learned.model_validate(whole | broken)


# The choice


def test_each_question_goes_to_the_model_with_the_best_answer_for_its_price() -> None:
    easy, hard = ask(book(), EASY), ask(book(), HARD)
    assert (easy.plan[0], hard.plan[0]) == ("small", "big")
    chosen = of(hard, "big")
    assert (chosen.verdict, chosen.reason_code) == (Verdict.CHOSEN, LEARNED)
    assert hard.reason.startswith("The router model chose “Sample: big” from the rule “Triage”.")
    assert hard.advice is not None and hard.advice.decided
    assert hard.advice.confidence == 1 and hard.advice.chances["big"] > 0.9
    # Without the question, as in the test field, the rule decides.
    request = Request(agent_id="agent", at=NOW, named_task="triage", input_tokens=1_000)
    assert decide(book(), request).plan == ("small", "big", "usual")


def test_a_wrong_answer_that_costs_little_does_not_pay_for_the_better_model() -> None:
    cheap = router_model(MIXED, wrong_picos=1_000)
    assert ask(book(cheap), HARD).plan[0] == "small"


def test_what_the_answers_cost_in_the_tests_counts_for_the_price() -> None:
    """It writes ten times as much as usual, so its better answers do not pay."""
    dear = router_model(MIXED, wrong_picos=2 * 10**9)
    assert ask(book(dear), HARD).plan[0] == "big"
    dear["models"][1]["cost_factor"] = 10
    assert ask(book(dear), HARD).plan[0] == "small"


def test_the_longest_answer_that_an_agent_allows_says_nothing_about_the_price() -> None:
    settings = book(router_model(MIXED, wrong_picos=2 * 10**9))
    assert ask(settings, HARD, max_output_tokens=100_000).plan[0] == "big"


# The hard limits come first


@pytest.mark.parametrize(
    ("limits", "target_changes"),
    [
        ([{"id": "eu", "name": "Only EU", "regions": ["eu"]}], {}),
        ([{"id": "own", "name": "No open models", "kinds": ["tuned"]}], {}),
        ([], {"refusal": {"code": "router.licence", "reason": "The licence does not allow it."}}),
        ([], {"proofs": []}),
    ],
)
def test_a_forbidden_model_is_never_chosen(
    limits: list[dict[str, Any]], target_changes: dict[str, Any]
) -> None:
    """The router model is sure that the big one is right, and it does not help."""
    small = MODELS[1] | {"region": "eu", "kind": "tuned"}
    targets = [MODELS[0], small, MODELS[2] | target_changes, MODELS[3]]
    decision = ask(book(targets=targets, limits=limits), HARD)
    assert decision.plan[0] == "small" and "big" not in decision.plan
    assert of(decision, "big").verdict is Verdict.REFUSED
    # Nothing was left to choose from, so nobody read the question.
    assert decision.advice is None


def test_a_budget_still_counts_after_the_choice() -> None:
    settings = book().settings.model_dump(by_alias=True, mode="json")
    settings["budgets"] = {
        "each": [
            {
                "id": "b",
                "name": "Sample",
                "agent_id": "agent",
                "currency": "USD",
                "limit_picos": 10**8,
                "used_picos": 0,
            }
        ]
    }
    decision = ask(Book(Settings.model_validate(settings)), HARD)
    assert decision.plan[0] == "small"
    assert "A budget does not allow “Sample: big” now." in decision.reason


# When the rule decides


def test_when_the_votes_do_not_agree_the_rule_decides() -> None:
    unsure = router_model({"small": {"claim": (9, 9, -9, -9)}, "big": {"claim": 9}})
    decision = ask(book(unsure), EASY)
    assert decision.plan == ("small", "big", "usual")
    assert decision.advice is not None
    assert (decision.advice.confidence, decision.advice.decided) == (0.5, False)
    assert decision.reason.endswith("The router model was not sure, so the rule decided.")


def test_a_question_unlike_the_tests_goes_by_the_rule() -> None:
    decision = ask(book(), "Bonjour contracts, pourriez vous traduire cette lettre entière")
    assert decision.plan[0] == "small"
    assert decision.advice is not None and not decision.advice.is_familiar
    assert "does not know such questions, so the rule decided." in decision.reason


def test_a_rule_that_the_router_model_did_not_beat_decides_alone() -> None:
    other = book(rules=[rule("small", "big", id="other")])
    assert ask(other, HARD).plan[0] == "small"
    assert ask(other, HARD).advice is None


def test_it_rests_where_it_was_not_compared_with_the_rule() -> None:
    """Here a limit leaves other models than those of its exam."""
    three = {**MIXED, "third": {"claim": 9}}
    better = [{"rule_id": "rule", "target_ids": ["small", "third"]}]
    learned = router_model(three, better=better)
    decision = ask(book(learned, rules=[rule("small", "big", "third")]), HARD)
    assert decision.advice is None and decision.plan[0] == "third"
    limits = [{"id": "own", "name": "Own", "when": {"data_classes": ["personal"]}}]
    limits[0]["kinds"] = ["tuned"]
    targets = [MODELS[0], *(m | {"kind": "tuned"} for m in (MODELS[1], MODELS[3])), MODELS[2]]
    asked = book(learned, rules=[rule("small", "big", "third")], targets=targets, limits=limits)
    assert ask(asked, EASY, data_class="personal").advice is not None


def test_it_rests_while_the_task_moves() -> None:
    move = {
        "id": "move",
        "step": 1,
        "task": "triage",
        "from_target_id": "small",
        "to_target_id": "big",
        "percent": 1,
    }
    decision = ask(book(moves=(move,)), HARD, id="request")
    assert decision.advice is None and decision.moving is not None


def test_prices_in_another_currency_cannot_be_compared() -> None:
    other = MODELS[2] | {"prices": [price(1_000_000, currency="EUR")]}
    decision = ask(book(targets=[MODELS[0], MODELS[1], other, MODELS[3]]), HARD)
    assert decision.advice is None and decision.plan[0] == "small"


def test_it_only_chooses_between_the_models_that_the_rule_names() -> None:
    """The usual model of the agent, and a model that is kept for the end, only help out."""
    learned = router_model({**MIXED, "usual": {"claim": 9, "contracts": 9}})
    usual = MODELS[0] | {"proofs": passed("triage"), "prices": [price(1)]}
    assert ask(book(learned, targets=[usual, *MODELS[1:]]), HARD).advice is None
    # Without its tests, a model of the rule is only there because the agent usually has it.
    failed = [MODELS[1], MODELS[2] | {"proofs": []}, MODELS[0], MODELS[3]]
    settings = book(targets=failed).settings
    agents = tuple(a.model_copy(update={"target_id": "big"}) for a in settings.agents)
    asked = ask(Book(settings.model_copy(update={"agents": agents})), HARD)
    assert (asked.plan, asked.advice) == (("small", "big"), None)
    for last, first in (("big", "small"), (None, "big")):
        kept = book(rules=[rule("small", "big", last=last)])
        assert ask(kept, HARD).plan[0] == first


# A new model joins


def test_a_model_without_results_gets_no_traffic() -> None:
    """It is the cheapest one and it passed the tests, so the rule alone would take it."""
    rules = [rule("third", "small", "big")]
    for text in (EASY, HARD, "Quite another question about something else entirely"):
        decision = ask(book(rules=rules), text)
        assert decision.plan == (decision.plan[0], *decision.plan[1:-1], "third")
        assert decision.plan[0] in ("small", "big")
        assert of(decision, "third").reason_code == "router.no_results_yet"
    # Also when nobody reads the question.
    request = Request(agent_id="agent", at=NOW, named_task="triage", input_tokens=1_000)
    assert decide(book(rules=rules), request).plan[-1] == "third"


def test_a_new_version_is_not_judged_by_the_results_of_the_old_one() -> None:
    """It passed its own tests, so the rule can send requests to it."""
    learned = router_model(MIXED)
    learned["models"][1]["version_id"] = "v3"
    rules = [rule("big", "small", choose="in_order")]
    old = [*MODELS[:2], MODELS[2] | {"version_id": "v3"}, MODELS[3]]
    assert ask(book(learned, rules=rules, targets=old), HARD).plan[0] == "big"
    new = [*MODELS[:2], MODELS[2] | {"version_id": "v4"}, MODELS[3]]
    decision = ask(book(learned, rules=rules, targets=new), HARD)
    assert decision.plan == ("big", "small", "usual")
    assert decision.advice is None


def test_without_any_known_model_the_rule_decides_as_before() -> None:
    decision = ask(book(rules=[rule("third")]), HARD)
    assert decision.plan == ("third", "usual")
    assert of(decision, "third").reason_code == "router.price"


# The time


def test_the_choice_takes_far_less_than_the_limit() -> None:
    """NFR-6 allows 100 ms at the 95th percentile for everything that the gateway adds."""
    models = [model(f"m{n}", prices=[price(n + 1)], proofs=passed("triage")) for n in range(8)]
    learned = router_model({f"m{n}": {"claim": n} for n in range(8)}, votes=10)
    many = book(learned, rules=[rule(*(m["id"] for m in models))], targets=[MODELS[0], *models])
    times = []
    for n in range(40):
        text = " ".join(
            f"word{chr(97 + k % 26)}{chr(97 + (k * n) % 26)}{k % 700}" for k in range(3_000)
        )
        started = datetime.now(UTC)
        decision = ask(many, f"claim {text}")
        times.append((datetime.now(UTC) - started) / timedelta(milliseconds=1))
        assert decision.advice is not None
    slowest = percentile(sorted(times), 95)
    assert slowest is not None and slowest < 100


# In the running gateway


@pytest.fixture
async def two(gateway: Gateway, models: Models) -> Gateway:
    document = gateway.document
    _, url = await models.start("second")
    document["targets"].append(target("target-2", url, prices=rates(20)))
    document["targets"][0]["prices"] = rates(1)
    for one in document["targets"]:
        one["proofs"] = [{"task": "triage", "evaluation_id": "run"}]
    document["policy"] = {
        "version_id": "v",
        "number": 1,
        "tasks": ["triage"],
        "rules": [{"id": "rule", "name": "Rule", "candidates": ["target-1", "target-2"]}],
    }
    chances = {"target-1": MIXED["small"], "target-2": MIXED["big"]}
    known = [{"target_id": name, "version_id": "version-1"} for name in chances]
    document["learned"] = [router_model(chances, models=known, wrong_picos=100 * CENT)]
    gateway.apply()
    return gateway


@pytest.mark.anyio
async def test_a_real_request_is_read_and_its_text_is_not_kept(two: Gateway) -> None:
    marker = "MARKER7Q"
    headers = {"x-nx-task": "triage"}
    for text in (EASY, f"{HARD}. {HARD} {marker}"):
        answer = await two.ask(messages=[{"role": "user", "content": text}], headers=headers)
        assert answer.status_code == 200
    easy, hard = await two.entries(2)
    assert (easy["target_id"], hard["target_id"]) == ("target-1", "target-2")
    said = hard["details"]["router_model"]
    assert said["learned_id"] == "learned" and said["decided"] and said["confidence"] == 1
    assert said["chances"]["target-2"] > 0.9 > 0.1 > said["chances"]["target-1"]
    assert marker not in json.dumps(hard) and marker.lower() not in json.dumps(hard)


@pytest.mark.anyio
async def test_a_conversation_stays_with_the_model_that_it_got(two: Gateway) -> None:
    headers = {"x-nx-task": "triage", "x-nx-conversation": "one"}
    for text in (HARD, EASY):
        await two.ask(messages=[{"role": "user", "content": text}], headers=headers)
    first, second = await two.entries(2)
    assert (first["target_id"], second["target_id"]) == ("target-2", "target-2")
    assert "router_model" not in second["details"]


@pytest.mark.anyio
async def test_a_router_model_that_breaks_leaves_the_rule(
    two: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(learned: Learned, text: str) -> Chances:
        raise RuntimeError(text)

    monkeypatch.setattr("nx_gateway.proxy.chances_for", broken)
    headers = {"x-nx-task": "triage"}
    answer = await two.ask(messages=[{"role": "user", "content": HARD}], headers=headers)
    assert answer.status_code == 200
    [entry] = await two.entries(1)
    assert entry["target_id"] == "target-1" and "router_model" not in entry["details"]
