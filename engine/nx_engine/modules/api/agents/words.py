"""What a person reads before they say yes. Every word comes from the app, and none from the agent."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

from nx_engine.core.errors import InvalidError

from .inside import Inside
from .rules import DELETE_DATASET, LAUNCH, TEST

MOST_FACTS: Final = 12
_API: Final = "/api/v1"


@dataclass(frozen=True, slots=True)
class Words:
    title: str
    facts: Sequence[str]


class NothingToStartError(InvalidError):
    code = "api.nothing_to_start"

    def __init__(self, reason: str) -> None:
        super().__init__(
            reason or "The plan has no model that can start.",
            next_step="Look at the plan again, and choose what can start.",
        )


def words_for(route: str, ids: Mapping[str, str], body: Any, app: Inside) -> Words:
    return _WORDS[route](ids, body, app)


def _launch(_ids: Mapping[str, str], body: Any, app: Inside) -> Words:
    choices: Any = body.get("choices") if isinstance(body, dict) else None
    plan = app.ask("POST", f"{_API}/training/plan", choices)
    confirmed = body.get("confirmed") or []
    starting = [one for one in plan["candidates"] if one["digest"] in confirmed]
    if plan["blocked"] or not starting:
        raise NothingToStartError(plan["blocked"]["detail"] if plan["blocked"] else "")
    line = app.ask("GET", f"{_API}/projects/lines/{choices['line_id']}")
    names = [
        app.ask("GET", f"{_API}/datasets/versions/{stage['dataset_version_id']}")["version"]
        for stage in choices["stages"]
    ]
    facts = [
        f"Model line: {line['name']}",
        *(f"Dataset: {it['dataset_name']}, version {it['number']}" for it in names),
        f"Rows for training: {plan['train_rows']}",
    ]
    for one in starting:
        facts.append(f"{one['model_name']}: {_time_of(one)}, {_cost_of(one)}")
        facts.extend(
            f"Unusual: {it['field']} is {it['value']}. {it['why']}" for it in one["unusual"]
        )
    many = f"{len(starting)} training runs" if len(starting) > 1 else "a training run"
    return Words(f"Start {many} on {plan['target_name']}", facts)


def _test(ids: Mapping[str, str], _body: Any, app: Inside) -> Words:
    version = app.ask("GET", f"{_API}/registry/versions/{ids['version_id']}")
    line = app.ask("GET", f"{_API}/evaluation/lines/{version['line_id']}")
    chosen = line["frontier"]["frontier_model_id"]
    rival = next((it for it in line["models"] if it["model_id"] == chosen), None)
    facts = [
        f"Model line: {version['line_name']}",
        "It runs every test that a release needs, and uses the hidden cases. How often those can be used is "
        "limited.",
    ]
    if rival is None:
        facts.append("No model is chosen that it is compared with.")
    elif rival["hosted"]:
        facts.append(f"{rival['name']} answers the same questions. It costs money for each answer.")
    else:
        facts.append(f"{rival['name']} answers the same questions. It runs on a computer of yours.")
    facts.append("A test can also use a model as a judge, which may cost money. Its budget holds.")
    return Words(f"Test {version['name']}", facts)


def _delete(ids: Mapping[str, str], _body: Any, app: Inside) -> Words:
    found = app.ask("GET", f"{_API}/datasets/versions/{ids['version_id']}")
    version = found["version"]
    return Words(
        f"Delete {version['dataset_name']}, version {version['number']}",
        [f"Rows: {version['row_count']}", "Nobody can bring it back."],
    )


_WORDS: Final[Mapping[str, Callable[[Mapping[str, str], Any, Inside], Words]]] = {
    LAUNCH: _launch,
    TEST: _test,
    DELETE_DATASET: _delete,
}


def _time_of(one: Mapping[str, Any]) -> str:
    if one["low_seconds"] is None or one["high_seconds"] is None:
        return "nobody knows how long"
    low, high = (max(1, round(one[key] / 60)) for key in ("low_seconds", "high_seconds"))
    return f"about {low} minutes" if low == high else f"about {low} to {high} minutes"


def _cost_of(one: Mapping[str, Any]) -> str:
    if one["cost_low_micros"] is None or one["cost_high_micros"] is None:
        return "the app does not know what it costs"
    low, high = (
        f"{Decimal(one[key]) / 1_000_000:.2f}" for key in ("cost_low_micros", "cost_high_micros")
    )
    amount = low if low == high else f"{low} to {high}"
    return f"about {amount} {one['currency'] or ''}".rstrip()
