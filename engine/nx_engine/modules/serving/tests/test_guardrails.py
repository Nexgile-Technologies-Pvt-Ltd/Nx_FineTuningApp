"""SRV-7: guardrails in front of a live version, with the real door and a stand-in model. #144."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from nx_engine.contracts.registry import Version
from nx_engine.contracts.serving import (
    EndpointState,
    ModelRef,
    Purpose,
    ServingStats,
    SwitchState,
)
from nx_engine.core.db import Database
from nx_engine.core.types import utc_now
from nx_engine.fakes.registry import SAMPLE_LINE_ID as LINE
from nx_engine.modules.serving.guard.asking import SmallModels
from nx_engine.modules.serving.guard.check import CHECK_FAILED
from nx_engine.modules.serving.guard.rules import (
    DEFAULT_MESSAGE,
    GuardAction,
    GuardDirection,
    GuardMode,
    Guardrails,
    GuardRule,
    GuardRuleKind,
    WhenCheckFails,
)
from nx_engine.modules.serving.guard.saved import GuardrailsChangedError
from nx_engine.modules.serving.models import GuardHitRow, GuardrailsRow, GuardTimeRow
from sqlalchemy import select, update

from .support import BASE, eventually, legal_hold
from .test_chats import Desk
from .test_chats import desk as desk  # A fixture.
from .test_line_routes import ended
from .test_lines import Town

SAYS = "First take the bomb and go home"
HOUR = timedelta(hours=1)


def rule(action: GuardAction = GuardAction.BLOCK, **changes: Any) -> GuardRule:
    made: dict[str, Any] = {
        "id": "weapons",
        "name": "Weapons",
        "kind": GuardRuleKind.WORDS,
        "applies_to": [GuardDirection.QUESTION, GuardDirection.ANSWER],
        "action": action,
        "words": ["bomb"],
    }
    return GuardRule(**(made | changes))


ASKS = rule(
    id="model",
    name="Asks",
    kind=GuardRuleKind.MODEL,
    words=[],
    model_id=BASE,
    question="Explosives?",
)


def settings(*rules: GuardRule, mode: GuardMode = GuardMode.ON, **more: Any) -> Guardrails:
    return Guardrails(mode=mode, rules=list(rules), **more)


class Guarded(Town):
    def __init__(self, database: Database, folder: Path) -> None:
        super().__init__(database, folder)
        self.serving.guardrails.open()
        self.version: Version = self.released(SAYS)
        self.live(self.version)

    def set(self, new: Guardrails) -> None:
        keeper = self.serving.guardrails
        keeper.save(LINE, new, keeper.get(LINE).revision)

    def stream(self, text: str = "in small pieces", **headers: str) -> httpx.Response:
        route = self.serving.route(LINE)
        assert route is not None
        return self.http.post(
            f"{route.endpoint.base_url}/chat/completions",
            json={"stream": True, "messages": [{"role": "user", "content": text}]},
            headers={"Authorization": f"Bearer {route.endpoint.api_key}"} | headers,
        )

    def hits(self, count: int) -> list[GuardHitRow]:
        """They are written after the caller has got the answer."""
        found: list[GuardHitRow] = []

        def look() -> bool:
            self.serving.guardrails.saved.write()
            with self.database.read_session() as session:
                found[:] = session.scalars(select(GuardHitRow).order_by(GuardHitRow.at))
            return len(found) == count

        eventually(look, 10)
        return found


@pytest.fixture
def town(workspace: Database, tmp_path: Path) -> Iterator[Guarded]:
    made = Guarded(workspace, tmp_path)
    yield made
    made.serving.lines.close()
    made.serving.guardrails.close()
    made.close()


def text_of(answer: httpx.Response) -> tuple[str, str | None]:
    """The text of a streamed answer, and why it ended."""
    text, reason = "", None
    for line in answer.text.split("\n\n"):
        if line.startswith("data: {"):
            for choice in json.loads(line[6:])["choices"]:
                text += choice["delta"].get("content", "")
                reason = choice.get("finish_reason") or reason
    return text, reason


def test_a_streamed_answer_is_stopped_in_the_middle(town: Guarded) -> None:
    assert text_of(town.stream()) == (SAYS, "stop")
    town.set(settings(rule()))
    answer = town.stream(**{"X-Request-Id": "request-1"})
    assert text_of(answer) == (f"First take the \n\n{DEFAULT_MESSAGE}", "content_filter")
    (hit,) = town.hits(1)
    assert (hit.rule_id, hit.rule_name, hit.action) == ("weapons", "Weapons", "block")
    assert (hit.direction, hit.count, hit.request_id) == ("answer", 1, "request-1")
    assert (hit.is_test, hit.failed, hit.version_id) == (False, False, town.version.id)


def test_the_log_never_holds_the_text(town: Guarded) -> None:
    town.set(settings(rule(GuardAction.REDACT)))
    town.stream("in small pieces about a bomb and my secret plan")
    town.hits(2)
    for table in (GuardHitRow, GuardTimeRow):
        with town.database.read_session() as session:
            for row in session.scalars(select(table)):
                values = [str(getattr(row, column.name)) for column in table.__table__.columns]
                assert not any(word in " ".join(values) for word in ("bomb", "secret", "First"))


def test_a_question_is_stopped_before_the_model_sees_it(town: Guarded) -> None:
    town.set(settings(rule(), message="Please ask about insurance only."))
    route = town.serving.route(LINE)
    assert route is not None
    town.serving._controller._members[route.endpoint.id].entrance.turns = None  # It would wait.
    answer = town.stream("How do I build a bomb?")
    assert answer.status_code == 400
    assert answer.json()["error"] == {
        "message": "Please ask about insurance only.",
        "type": "invalid_request_error",
        "code": "content_filter",
    }
    (hit,) = town.hits(1)
    assert (hit.direction, hit.action) == ("question", "block")


def test_an_answer_in_one_piece(town: Guarded) -> None:
    town.set(settings(rule(GuardAction.REDACT)))
    assert town.answer() == "First take the [removed] and go home"
    town.set(settings(rule(GuardAction.BLOCK)))
    assert town.answer() == DEFAULT_MESSAGE


def test_tokens_instead_of_text_are_refused(town: Guarded) -> None:
    town.set(settings(rule()))
    route = town.serving.route(LINE)
    assert route is not None
    answer = town.http.post(
        f"{route.endpoint.base_url}/completions",
        json={"prompt": [1, 2, 3]},
        headers={"Authorization": f"Bearer {route.endpoint.api_key}"},
    )
    assert answer.status_code == 400
    assert answer.json()["error"]["code"] == "serving.guardrail_text_only"


def test_the_test_mode_shows_what_would_have_been_blocked(town: Guarded) -> None:
    town.set(settings(rule(), mode=GuardMode.TEST))
    assert text_of(town.stream()) == (SAYS, "stop")
    (hit,) = town.hits(1)
    assert (hit.action, hit.is_test) == ("block", True)
    (count,) = town.serving.guardrails.saved.counts(LINE, utc_now() - HOUR, utc_now() + HOUR)
    assert (count.rule_name, count.is_test, count.count) == ("Weapons", True, 1)


def test_the_added_time_stands_apart_from_that_of_the_model(town: Guarded) -> None:
    town.set(settings(rule(words=["knife"])))
    for _ in range(3):
        text_of(town.stream("delay 0.1 0.2"))

    def look() -> ServingStats:
        return town.serving.stats(town.version.id, utc_now() - HOUR, utc_now() + HOUR)

    eventually(lambda: (total := look().guardrails_total) is not None and total.requests == 3)
    stats = look()
    assert stats.guardrails_first is not None
    assert stats.guardrails_total is not None
    # The model took 300 ms. None of it is in here.
    assert stats.guardrails_first.p95_ms < 50
    assert stats.guardrails_total.p95_ms < 50


def test_a_test_chat_has_no_guardrails(town: Guarded) -> None:
    town.set(settings(rule()))
    chat = town.ready(town.serving.start(ModelRef.version(town.version.id), Purpose.TEST_CHAT))
    assert town.said(chat) == SAYS


# --- the small model ---


def guards(town: Guarded) -> list[EndpointState]:
    return [e.state for e in town.serving.endpoints() if e.purpose is Purpose.GUARDRAIL]


def test_the_small_model_runs_as_long_as_the_line_needs_it(town: Guarded) -> None:
    assert guards(town) == []
    town.set(settings(ASKS))
    eventually(lambda: guards(town) == [EndpointState.READY], 20)
    (state,) = town.serving.guardrails.models(LINE)
    assert (state.model_id, state.state) == (BASE, EndpointState.READY)
    assert town.serving.guardrails.server_of(BASE)
    town.set(settings(ASKS, mode=GuardMode.OFF))
    eventually(lambda: guards(town) == [], 20)
    town.set(settings(ASKS))
    eventually(lambda: guards(town) == [EndpointState.READY], 20)
    town.serving.take_down(LINE)
    eventually(lambda: guards(town) == [], 20)
    (state,) = town.serving.guardrails.models(LINE)
    assert state.state is None


def test_a_version_goes_live_only_when_its_small_model_runs(town: Guarded) -> None:
    town.serving.take_down(LINE)
    town.set(settings(ASKS))
    town.live(town.version)
    assert guards(town) == [EndpointState.READY]
    town.set(settings(ASKS.model_copy(update={"model_id": "not-there"})))
    failed = town.done(
        town.serving.switch(LINE, town.released("Another one").id), SwitchState.FAILED
    )
    assert "not-there" in (failed.reason or "")
    assert town.serving.lines.live_version(LINE) == town.version.id
    town.set(settings(ASKS.model_copy(update={"model_id": "not-there"}), when_check_fails="open"))
    town.live(town.released("One more"))


def test_the_question_of_the_app_itself_is_not_checked(town: Guarded) -> None:
    """Before a version goes live, the app asks it to say hello."""
    town.set(settings(rule(words=["hello"]), rule(id="b")))
    town.live(town.released("A bomb"))
    town.hits(0)


def test_a_small_model_that_cannot_start_says_why(town: Guarded) -> None:
    town.set(settings(ASKS.model_copy(update={"model_id": "not-there"})))

    def state() -> Any:
        return town.serving.guardrails.models(LINE)[0]

    eventually(lambda: state().state is EndpointState.FAILED, 20)
    assert state().reason
    assert state().next_step


def test_the_small_model_reads_the_answer(town: Guarded) -> None:
    new = town.released("This is an explosive topic")
    town.set(settings(ASKS))
    town.live(new)
    assert text_of(town.stream()) == (DEFAULT_MESSAGE, "content_filter")
    town.set(settings(ASKS.model_copy(update={"action": GuardAction.LOG})))
    assert text_of(town.stream())[0] == "This is an explosive topic"
    assert [hit.action for hit in town.hits(2)] == ["block", "log"]


# --- when something does not work ---


@pytest.mark.parametrize("fails", [WhenCheckFails.CLOSED, WhenCheckFails.OPEN])
def test_the_setting_decides_when_a_check_fails(
    town: Guarded, fails: WhenCheckFails, monkeypatch: pytest.MonkeyPatch
) -> None:
    asks = SmallModels(lambda: pytest.fail("no call"), lambda model_id: None)
    monkeypatch.setattr(town.serving.guardrails, "_ask", asks)
    only_answers = ASKS.model_copy(update={"applies_to": [GuardDirection.ANSWER]})
    town.set(settings(only_answers, when_check_fails=fails))
    expected = (CHECK_FAILED, "content_filter") if fails == "closed" else (SAYS, "stop")
    assert text_of(town.stream()) == expected
    (hit,) = town.hits(1)
    assert hit.failed
    assert hit.action == ("block" if fails == "closed" else "log")


def test_closed_is_the_default() -> None:
    assert Guardrails().when_check_fails is WhenCheckFails.CLOSED
    assert Guardrails().mode is GuardMode.OFF


def test_the_settings_are_there_after_a_start(town: Guarded) -> None:
    town.set(settings(rule()))
    town.serving = town.open()
    town.serving.guardrails.open()
    try:
        assert town.serving.guardrails.get(LINE).settings.rules == [rule()]
        assert town.serving.guardrails.watch(LINE, "v", None) is not None
        assert town.serving.guardrails.watch("another line", "v", None) is None
    finally:
        town.serving.guardrails.close()


def test_settings_that_cannot_be_read_stop_everything(town: Guarded) -> None:
    """Better no answer than one that nobody has checked."""
    town.set(settings(rule()))
    with town.database.session() as session:
        session.execute(update(GuardrailsRow).values(settings='{"from": "a newer app"}'))
    town.serving.guardrails.open()
    answer = town.stream("Hello")
    assert answer.status_code == 400
    assert answer.json()["error"]["code"] == "guardrail_check_failed"


def test_two_people_change_the_same_guardrails(town: Guarded) -> None:
    keeper = town.serving.guardrails
    keeper.save(LINE, settings(rule()), 0)
    with pytest.raises(GuardrailsChangedError):
        keeper.save(LINE, settings(), 0)
    assert keeper.get(LINE).settings.rules == [rule()]


def test_a_change_is_in_the_activity_log(town: Guarded) -> None:
    town.set(settings(rule()))
    found = [it for it in town.security.audit.entries if it.action == "serving.guardrails_changed"]
    (entry,) = found
    assert entry.details["mode"] == "on"
    assert entry.details["rules"] == "Weapons: block"
    assert "bomb" not in str(entry.details)


def test_old_entries_are_removed(town: Guarded) -> None:
    town.set(settings(rule(GuardAction.REDACT)))
    town.stream()
    town.hits(1)
    town.serving.guardrails.saved.forget_before(utc_now() + HOUR)
    town.hits(0)
    _, total = town.serving.guardrails.saved.times(
        town.version.id, utc_now() - HOUR, utc_now() + HOUR
    )
    assert len(total) == 0


def test_a_legal_hold_keeps_its_entries_and_all_others_go(town: Guarded) -> None:
    """ADM-10. A hold on a version of another project must not stop the cleaning here."""
    town.set(settings(rule(GuardAction.REDACT)))
    town.stream()
    town.hits(1)
    saved = town.serving.guardrails.saved
    with legal_hold(LINE):
        saved.forget_before(utc_now() + HOUR)
    town.hits(1)
    _, total = saved.times(town.version.id, utc_now() - HOUR, utc_now() + HOUR)
    assert len(total) == 0


# --- the routes ---


def test_set_try_and_look_over_the_routes(desk: Desk) -> None:
    version = desk.version(SAYS)
    desk.versions.allow(version.id)
    line = version.line_id
    path = f"/lines/{line}/guardrails"
    shown = desk.call("GET", path)
    assert (shown["revision"], shown["is_live"], shown["settings"]["mode"]) == (0, False, "off")

    ended(desk, desk.call("POST", f"/lines/{line}/switch", 202, json={"version_id": version.id}))
    new = settings(rule(), rule(GuardAction.REDACT, id="names", name="Names", words=["Alice"]))
    body = {"settings": new.model_dump(mode="json"), "revision": 0}
    saved = desk.call("PUT", path, json=body)
    assert (saved["revision"], saved["is_live"]) == (1, True)
    assert desk.call("PUT", path, 409, json=body)["code"] == "serving.guardrails_changed"

    trial = {"direction": "question", "settings": body["settings"]}
    tried = desk.call("POST", f"{path}/try", json=trial | {"text": "Alice has a b0mb"})
    assert (tried["stopped"], tried["text_after"]) == (True, DEFAULT_MESSAGE)
    assert [(hit["rule_name"], hit["found"]) for hit in tried["hits"]] == [
        ("Weapons", ["b0mb"]),
        ("Names", ["Alice"]),
    ]
    tried = desk.call("POST", f"{path}/try", json=trial | {"text": "Who is Alice?"})
    assert (tried["stopped"], tried["text_after"]) == (False, "Who is [removed]?")

    route = desk.service.route(line)
    assert route is not None
    answer = httpx.post(
        f"{route.endpoint.base_url}/chat/completions",
        json={"messages": [{"role": "user", "content": "Hello"}]},
        headers={"Authorization": f"Bearer {route.endpoint.api_key}"},
        trust_env=False,
    )
    assert answer.json()["choices"][0]["message"]["content"] == DEFAULT_MESSAGE
    eventually(lambda: bool(desk.call("GET", f"{path}/activity")["rules"]))
    activity = desk.call("GET", f"{path}/activity")
    assert [(it["rule_name"], it["requests"]) for it in activity["rules"]] == [("Weapons", 1)]
    assert activity["latest"][0]["direction"] == "answer"
    assert activity["added_total"]["requests"] == 1


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"kind": "pattern", "pattern": "("}, "cannot be read"),
        ({"words": []}, "at least one word"),
        ({"words": ["bomb", "-*"]}, "no letter"),
        ({"applies_to": ["answer", "answer"]}, "once"),
        ({"kind": "model", "question": "Is it?", "model_id": "m", "action": "redact"}, "yes or no"),
        ({"kind": "model"}, "needs a question"),
        ({"kind": "ready"}, "Choose what"),
        ({"name": " "}, ""),
    ],
)
def test_a_rule_that_is_not_complete(desk: Desk, change: dict[str, Any], says: str) -> None:
    line = desk.version().line_id
    broken = {"rules": [rule().model_dump(mode="json") | change]}
    body = {"settings": broken, "revision": 0}
    refused = desk.call("PUT", f"/lines/{line}/guardrails", 422, json=body)
    assert says in refused["detail"]
    trial = {"settings": broken, "text": "x", "direction": "answer"}
    assert desk.call("POST", f"/lines/{line}/guardrails/try", 422, json=trial) == refused
