"""A hard case costs both answers. The log, the sums and the ledger have to agree on that.
Every price is made up."""

from __future__ import annotations

import csv
import io
from datetime import timedelta
from typing import Any

import pytest

from nx_engine.contracts.cost import CostFilter
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import (
    DecisionFilter,
    ModelKind,
    UsageGroup,
)
from nx_engine.fakes.pricing import SAMPLE_DIRECT, SAMPLE_LARGE, SAMPLE_OPEN
from nx_engine.modules.router.hard_case_api import get_hard_cases
from nx_engine.modules.router.hard_stats import LEAST_REQUESTS
from nx_engine.modules.router.log_api import LogExportQuery, _as_csv, _Names, get_log_entry
from nx_engine.modules.router.log_history import DEFAULT_DAYS
from nx_engine.modules.router.models import DecisionRow, LogHourRow

from .support import World
from .test_hard_cases import hard
from .test_ledger import dollars
from .test_log import NOW, decision, ids, item, rows_of
from .test_policy import CLAIMS, FRAUD, activate, policy


@pytest.fixture(autouse=True)
def ready(world: World) -> None:
    world.router.change_listen(17860, network_access=False)


@pytest.fixture
def small(world: World) -> str:
    return world.add_model(name="Sample: Small", model_id=SAMPLE_OPEN, price_path=SAMPLE_DIRECT)


@pytest.fixture
def strong(world: World) -> str:
    return world.add_model(
        name="Sample: Strong",
        kind=ModelKind.FRONTIER,
        model_id=SAMPLE_LARGE,
        price_path=SAMPLE_DIRECT,
    )


def asked(number: int, target_id: str, **values: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "input_tokens": 1_000,
        "output_tokens": 100,
        "task": CLAIMS,
        "total_ms": 900.0,
    }
    fields |= {"target_id": target_id, "decision": decision(target_id)} | values
    return item(number, fields.pop("at", NOW), **fields)


def raised(number: int, small: str, strong: str, **values: Any) -> dict[str, Any]:
    hard_case = {
        "rule_id": "unsure",
        "to_target_id": strong,
        "signal": values.pop("signal", "low_confidence"),
        "what": "unsure",
        "value": 0.41,
        "limit": 0.6,
        "outcome": "passed_up",
        "first": {
            "target_id": small,
            "kind": "open",
            "line_id": None,
            "version_id": None,
            "endpoint_id": None,
            "total_ms": 300.0,
            "input_tokens": 1_000,
            "cached_input_tokens": None,
            "output_tokens": 50,
            "usage_estimated": False,
        },
    }
    details = {"hard_case": hard_case, "confidence": 0.41}
    return asked(number, strong, details=details, kind="frontier", **values)


def outcome(number: int, small: str, outcome: str, **more: Any) -> dict[str, Any]:
    hard_case = {"rule_id": "unsure", "to_target_id": "strong", "outcome": outcome, **more}
    return asked(number, small, details={"hard_case": hard_case})


def total(world: World, where: DecisionFilter | None = None) -> Money:
    (row,) = world.router.usage(where)
    assert row.cost is not None
    return row.cost


def test_a_hard_case_is_one_request_and_costs_both_answers(
    world: World, small: str, strong: str
) -> None:
    entries = [asked(1, small), raised(2, small, strong)]
    world.router.store("start-1", entries)
    world.router.ledger.catch_up()

    alone = world.router.get_decision(entries[0]["id"]).cost
    entry = world.router.get_decision(entries[1]["id"])
    assert entry.hard_case is not None
    first = entry.hard_case.first
    assert first is not None
    assert (first.target_id, first.output_tokens, first.total_ms) == (small, 50, 300.0)
    assert alone is not None
    assert entry.cost is not None
    assert first.cost is not None
    # 1,000 × 4 + 100 × 20 dollars for 1M tokens, and the smaller answer of the first model.
    assert entry.cost == dollars("0.006")
    assert 0 < first.cost.total_picos < alone.total_picos
    whole = alone + entry.cost + first.cost
    assert total(world) == whole
    ledger = world.cost.entries(CostFilter()).items
    assert sum(found.amount.total_picos for found in ledger if found.amount) == whole.total_picos

    # One line in the list, one request in each sum, and each model has its own tokens.
    assert len(ids(world)) == 2
    assert world.router.latency(None).requests == 2
    by_model = {r.keys[UsageGroup.TARGET]: r for r in world.router.usage(by=[UsageGroup.TARGET])}
    assert (by_model[small].requests, by_model[small].output_tokens) == (1, 150)
    assert (by_model[strong].requests, by_model[strong].output_tokens) == (1, 100)
    (row,) = world.router.usage()
    assert (row.requests, row.requests_without_tokens, row.failed) == (2, 0, 0)

    # The ledger names the thrown-away answer by an ID of its own. It opens the same entry.
    assert world.router.get_decision(f"{entries[1]['id']}:first") == entry


def test_a_file_has_the_sum_of_the_screen(world: World, small: str, strong: str) -> None:
    world.router.store("start-1", [asked(1, small), raised(2, small, strong)])
    world.router.ledger.catch_up()
    where = LogExportQuery().where()
    lines = _as_csv(world.router.log.everything(where), _Names(world.router))
    table = list(csv.DictReader(io.StringIO("".join(lines))))
    assert [row["hard_case"] for row in table] == ["", "passed_up"]
    assert table[1]["first_output_tokens"] == "50"
    amounts = [row[name] for row in table for name in ("cost", "first_cost") if row[name]]
    assert sum(dollars(amount).total_picos for amount in amounts) == total(world).total_picos


def test_the_share_of_each_task_names_its_signs_and_its_cost(
    world: World, small: str, strong: str
) -> None:
    activate(world, policy(hard_cases=(hard(strong, warn_above_percent=30),)))
    world.now = NOW + timedelta(hours=1)
    entries = [asked(n, small) for n in range(1, 32)]
    entries += [raised(n, small, strong) for n in range(32, 46)]
    entries += [
        raised(46, small, strong, signal="failed_check"),
        outcome(47, small, "not_allowed", signal="low_confidence"),
        outcome(48, small, "failed", signal="unfamiliar"),
        outcome(49, small, "next_question", signal="low_confidence"),
        outcome(50, strong, "stays"),
        asked(51, small, details={"confidence": None}),
        # A test does not change the share.
        raised(52, small, strong, is_test=True),
        asked(53, small, task=FRAUD),
    ]
    world.router.store("start-1", entries)
    world.router.ledger.catch_up()

    claims, fraud = get_hard_cases(world.router).tasks
    assert (claims.task, claims.requests, claims.raised) == (CLAIMS, 51, 16)
    assert (claims.share_percent, claims.warn_above_percent) == (31.4, 30)
    assert claims.is_too_many
    assert claims.signals == {"low_confidence": 16, "failed_check": 1, "unfamiliar": 1}
    assert (claims.not_allowed, claims.failed, claims.waiting) == (1, 1, 1)
    assert claims.without_confidence == 1
    assert (claims.rule_name, claims.model_name) == ("Unsure", "Sample: Strong")
    assert claims.cost_is_complete
    (whole,), (stronger,), (unused,) = claims.cost, claims.cost_of_stronger, claims.cost_of_unused
    assert stronger.amount_micros == 96_000  # 16 × 0.006 dollars
    assert 0 < unused.amount_micros < stronger.amount_micros < whole.amount_micros
    # A task with a rule is there without any hard case, too.
    assert (fraud.task, fraud.raised, fraud.is_too_many) == (FRAUD, 0, False)


def test_few_requests_give_no_warning(world: World, small: str, strong: str) -> None:
    activate(world, policy(hard_cases=(hard(strong),)))
    world.now = NOW
    world.router.store("start-1", [raised(n, small, strong) for n in range(1, LEAST_REQUESTS)])
    found = next(t for t in get_hard_cases(world.router).tasks if t.task == CLAIMS)
    assert (found.share_percent, found.is_too_many) == (100, False)
    world.router.store("start-1", [raised(LEAST_REQUESTS, small, strong)])
    found = next(t for t in get_hard_cases(world.router).tasks if t.task == CLAIMS)
    assert found.is_too_many


def test_the_share_stays_when_old_entries_become_sums(
    world: World, small: str, strong: str
) -> None:
    world.router.store("start-1", [asked(1, small), raised(2, small, strong)])
    world.router.ledger.catch_up()
    world.now = NOW + timedelta(days=DEFAULT_DAYS + 1)
    before = world.router.hard_cases(days=365), total(world)
    assert before[0][0].raised == 1
    assert world.router.history.summarise() == 3
    assert rows_of(world, DecisionRow) == 0
    assert rows_of(world, LogHourRow) == 3
    assert (world.router.hard_cases(days=365), total(world)) == before


def test_an_unknown_price_is_said(world: World, small: str) -> None:
    strong = world.add_model(name="Sample: No price", kind=ModelKind.FRONTIER)
    world.now = NOW
    world.router.store("start-1", [raised(1, small, strong)])
    world.router.ledger.catch_up()
    (found,) = world.router.hard_cases(days=30)
    assert not found.cost_is_complete
    assert found.cost_of_stronger == ()
    assert found.rule is None


def test_the_log_names_a_stronger_model_that_was_not_allowed(
    world: World, small: str, strong: str
) -> None:
    """It is not in the list of models that this decision looked at."""
    one = raised(1, small, strong)
    hard_case = one["details"]["hard_case"] | {"outcome": "not_allowed", "first": None}
    one |= {"target_id": small, "decision": decision(small)}
    world.router.store("start-1", [one | {"details": {"hard_case": hard_case}}])
    shown = get_log_entry(ids(world)[0], world.router).hard_case
    assert shown is not None
    assert (shown.to_target_name, shown.first) == ("Sample: Strong", None)
