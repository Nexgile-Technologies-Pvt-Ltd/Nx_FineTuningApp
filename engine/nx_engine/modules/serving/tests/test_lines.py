"""Switching the live version of a model line, and going back. The model servers are
stand-ins, the processes, the connections and the entrance are real."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from nx_engine.contracts.projects import LineAction, Outcome, Stage, StageState
from nx_engine.contracts.registry import Version, VersionStatus
from nx_engine.contracts.security import THE_APP
from nx_engine.contracts.serving import (
    EndpointState,
    Engine,
    ModelRef,
    NoRollbackError,
    NotReleasedError,
    Purpose,
    ServingError,
    Switch,
    SwitchRunningError,
    SwitchState,
)
from nx_engine.core.db import Database
from nx_engine.core.types import utc_now
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.cost import FakeCost
from nx_engine.fakes.evaluation import FakeEvaluation
from nx_engine.fakes.pricing import FakePricing
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.registry import SAMPLE_LINE_ID as LINE
from nx_engine.fakes.registry import FakeRegistry
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.serving import health
from nx_engine.modules.serving.builds import Builds
from nx_engine.modules.serving.conversion import TRAINED
from nx_engine.modules.serving.figures import Figures
from nx_engine.modules.serving.forms import Form
from nx_engine.modules.serving.gpu_time import Meter
from nx_engine.modules.serving.guard.keeper import Keeper, Watch
from nx_engine.modules.serving.guard.rules import GuardRule
from nx_engine.modules.serving.guard.saved import SavedGuardrails
from nx_engine.modules.serving.lines import Lines
from nx_engine.modules.serving.models import LineRow, OutsideRow, SwitchRow
from nx_engine.modules.serving.outside.base import Target
from nx_engine.modules.serving.outside.places import Place, Places
from nx_engine.modules.serving.outside.service import OutsideCopies, What
from nx_engine.modules.serving.scale_rules import ScaleRules
from nx_engine.modules.serving.service import ServingService
from sqlalchemy import select

from .support import SmallComputer, World, eventually

LIVE, BACK = VersionStatus.LIVE, VersionStatus.ROLLBACK_TARGET


class _ReadsTheWorkspace:
    """The registry as it is in the app: it reads the workspace each time it is asked, inside
    a transaction that is open already."""

    def __init__(self, registry: FakeRegistry, database: Database) -> None:
        self._registry = registry
        self._database = database

    def __getattr__(self, name: str) -> Any:
        with self._database.session() as session:
            session.scalars(select(LineRow)).all()
        return getattr(self._registry, name)


class Town(World):
    """A world whose model line has users."""

    def __init__(
        self, database: Database, folder: Path, compute: FakeCompute | None = None, **more: Any
    ) -> None:
        self.projects = FakeProjects()
        self.security = FakeSecurity()
        self.told: list[str] = []
        self.later = timedelta(0)
        self.prices = FakePricing()
        self.cost = FakeCost(self.prices, now=self.now)
        self.scale_rules = ScaleRules(
            database.session,
            database.read_session,
            projects=lambda: self.projects,
            security=lambda: self.security,
            cost=lambda: self.cost,
            pricing=lambda: self.prices,
            publish=self.publish,
            clock=self.now,
        )
        self.meter = Meter(self.cost.record_gpu_time, self.scale_rules.gpu_name, self.now)
        super().__init__(
            database,
            folder,
            compute=compute or SmallComputer(),
            rules=self.scale_rules,
            meter=self.meter,
            lines_of=lambda endpoint: self.serving.lines_of(endpoint),
            note=lambda action, endpoint: self.serving.note(action, endpoint, THE_APP),
            **more,
        )
        self.check: Callable[..., None] = health.check
        self.registry = _ReadsTheWorkspace(self.registry, database)  # type: ignore[assignment]
        self.evaluation = FakeEvaluation()
        self.asked: list[tuple[Version, Form, bool]] = []
        self.used_copies: set[str] = set()
        """The router sends them questions."""
        self.speed: Callable[..., float | None] = health.measure
        self.builds = Builds(
            self.controller,
            self.forms,
            self.sources,
            versions=lambda: self.registry,
            evaluation=lambda: self.evaluation,
            projects=lambda: self.projects,
            security=lambda: self.security,
            compute=lambda: self.compute,
            submit=self.submit,
            engine_for=lambda plan, gpu: Engine.LLAMA_CPP,
            check=lambda e: self.check(lambda: httpx.Client(trust_env=False), e),
            measure=lambda e: self.speed(lambda: httpx.Client(trust_env=False), e),
            clock=self.now,
        )
        self.serving: ServingService = self.open()

    def submit(self, original: Version, form: Form, with_tests: bool) -> str:
        """Instead of a job."""
        self.asked.append((original, form, with_tests))
        return f"job {len(self.asked)}"

    def open(self) -> ServingService:
        """The app starts. The table rows stay from one start to the next."""
        self.outside = outside = self.copies_elsewhere()

        def lines(servers: ServingService) -> Lines:
            return Lines(
                servers,
                session=self.database.session,
                read_session=self.database.read_session,
                versions=lambda: self.registry,
                projects=lambda: self.projects,
                security=lambda: self.security,
                publish=self.publish,
                check=lambda e: self.check(
                    lambda: httpx.Client(trust_env=False), self.controller.for_own_question(e)
                ),
                clock=self.now,
                builds=self.forms.builds,
                outside=outside.count,
                look_every=0.02,
            )

        figures = Figures(
            self.database.session,
            self.database.read_session,
            busy=self.controller.gpus_at_work,
            gpu_use=self.compute.gpu_use,
            clock=self.now,
            elsewhere=lambda: outside.live().keys(),
        )
        self.served = figures.served

        def guardrails(servers: ServingService) -> Keeper:
            saved = SavedGuardrails(
                self.database.session,
                self.database.read_session,
                projects=lambda: self.projects,
                security=lambda: self.security,
                clock=self.now,
            )
            tenth = timedelta(seconds=0.1)
            return Keeper(
                saved,
                self.small_model,
                servers,
                self.now,
                write_every=0.05,
                look_every=tenth,
                linger=tenth,
                elsewhere=lambda: outside.live().values(),
            )

        return ServingService(
            self.controller,
            lambda: None,
            self.forget,
            self.processes,
            lambda: self.security,
            lines,
            figures,
            guardrails,
            scale_rules=self.scale_rules,
            meter=self.meter,
            forms=self.forms,
            builds=self.builds,
            outside=outside,
            lock_unused=self.converter.lock_unused,
        )

    def copies_elsewhere(self) -> OutsideCopies:
        return OutsideCopies(
            self.door,
            self.sources,
            self.forms,
            Places(
                self.database.session,
                self.database.read_session,
                lambda: self.security,
                self.now,
            ),
            self.open_target,
            self.folder / "outside",
            session=self.database.session,
            read_session=self.database.read_session,
            versions=lambda: self.registry,
            catalogue=lambda: self.catalogue,
            projects=lambda: self.projects,
            security=lambda: self.security,
            pricing=lambda: self.prices,
            cost=lambda: self.cost,
            guardrails=lambda: self.serving.guardrails,
            gets_questions=lambda copy_id: copy_id in self.used_copies,
            served=lambda endpoint: self.served(endpoint),
            submit=self.submit_outside,
            publish=self.publish,
            clock=self.now,
            pause=lambda _: time.sleep(0.001),
        )

    def open_target(self, place: Place) -> Target:
        """`test_outside.py` has some."""
        raise AssertionError("There is no place in this test.")

    def submit_outside(self, row: OutsideRow, project_id: str, what: What, title: str) -> str:
        """Instead of a job."""
        raise AssertionError("There is no place in this test.")

    def forget(self, digests: Collection[str] | None) -> None:
        if digests is None:
            self.converter.forget_trained()
        else:
            self.converter.forget(digests)

    def trained(self) -> list[Path]:
        """The converted files that hold weights of the user."""
        return list((self.converter.folder / TRAINED).glob("*/*"))

    def publish(self, topic: str, data: dict[str, object]) -> None:
        self.told.append(f"{topic} {data['line_id']}")

    def watch(self, line_id: str, version_id: str, request_id: str | None) -> Watch | None:
        return self.serving.guardrails.watch(line_id, version_id, request_id)

    async def small_model(self, rule: GuardRule, line_id: str, text: str) -> bool:
        """Instead of a real one: it says yes to a text about explosives."""
        return "explosive" in text

    def now(self) -> datetime:
        return utc_now() + self.later

    def released(self, says: str, *, merged: bool = False) -> Version:
        version = self.merged(says) if merged else self.adapter(says)
        self.registry.allow(version.id)
        return version

    def done(self, asked: Switch, state: SwitchState = SwitchState.DONE) -> Switch:
        assert self.serving.lines.wait(LINE, 30)
        found = self.serving.get_switch(asked.id)
        assert found.state is state, found
        return found

    def live(self, version: Version, **more: Any) -> Switch:
        return self.done(self.serving.switch(LINE, version.id, **more))

    def answer(self, text: str = "Hello") -> str:
        """As the gateway asks: at the address of the route."""
        route = self.serving.route(LINE)
        assert route is not None
        return self.said(route.endpoint, text)

    def status(self, version: Version) -> VersionStatus:
        return self.registry.get(version.id).status


@pytest.fixture
def town(workspace: Database, tmp_path: Path) -> Iterator[Town]:
    made = Town(workspace, tmp_path)
    yield made
    made.serving.lines.close()
    made.close()


@contextmanager
def users(town: Town, count: int = 4, **body: Any) -> Iterator[list[str]]:
    """A steady stream of requests, like that of a gateway that asks for the route from time
    to time. Whatever goes wrong is in the list, and what was answered too."""
    seen: list[str] = []
    over = threading.Event()

    def ask() -> None:
        endpoint, asked_at = None, 0.0
        with httpx.Client(trust_env=False, timeout=20) as http:
            while not over.is_set():
                if endpoint is None or time.monotonic() - asked_at > 0.2:
                    route = town.serving.route(LINE)
                    endpoint, asked_at = route.endpoint if route else None, time.monotonic()
                if endpoint is None:
                    seen.append("error: no route")
                    continue
                try:
                    answer = http.post(
                        f"{endpoint.base_url}/chat/completions",
                        json={"messages": [{"role": "user", "content": "think 0.01"}], **body},
                        headers={"Authorization": f"Bearer {endpoint.api_key}"},
                    )
                    said = answer.json()
                    seen.append(
                        said["choices"][0]["message"]["content"]
                        if answer.status_code == 200
                        else f"error: {said}"
                    )
                except (httpx.HTTPError, ValueError) as error:
                    seen.append(f"error: {error!r}")

    threads = [threading.Thread(target=ask, daemon=True) for _ in range(count)]
    for thread in threads:
        thread.start()
    try:
        yield seen
    finally:
        over.set()
        for thread in threads:
            thread.join(20)


# --- the acceptance criteria ---


@pytest.mark.parametrize("merged", [False, True], ids=["adapters", "merged"])
def test_a_steady_stream_of_requests_sees_no_error(town: Town, merged: bool) -> None:
    first, second = (town.released(f"I am v{n}", merged=merged) for n in (1, 2))
    town.live(first)
    with users(town) as seen:
        eventually(lambda: len(seen) > 20)
        town.live(second)
        eventually(lambda: seen[-1] == "I am v2")
        started = time.monotonic()
        town.done(town.serving.rollback(LINE))
        took = time.monotonic() - started
        eventually(lambda: seen[-1] == "I am v1")
        count = len(seen)
        eventually(lambda: len(seen) > count + 20)
    assert set(seen) == {"I am v1", "I am v2"}
    assert took < 10  # The limit of the issue, while the old version is still loaded.
    print(f"{len(seen)} requests without an error. The rollback took {took:.2f} s")


def test_only_released_versions_can_be_switched_on(town: Town) -> None:
    version = town.adapter("I am not released")
    with pytest.raises(NotReleasedError):
        town.serving.switch(LINE, version.id)
    assert town.serving.route(LINE) is None
    assert town.controller.endpoints() == []
    assert town.serving.lines.switches(LINE) == []


def test_a_release_that_ends_while_the_model_loads_counts(town: Town) -> None:
    first, second = town.released("I am v1"), town.released("I am v2")
    town.live(first)
    check = town.check

    def slowly(*given: Any) -> None:
        town.registry.disallow(second.id, "The test set changed.")
        check(*given)

    town.check = slowly
    asked = town.done(town.serving.switch(LINE, second.id), SwitchState.FAILED)
    assert asked.reason == "The test set changed."
    assert town.answer() == "I am v1"
    assert [e.model.version_id for e in town.controller.endpoints()] == [first.id]


# --- the corner cases ---


def test_without_room_for_both_it_asks_before_a_break(town: Town) -> None:
    first, second = (town.released(f"I am v{n}", merged=True) for n in (1, 2))
    town.live(first)
    assert isinstance(town.compute, SmallComputer)
    town.compute.room = 1
    asked = town.done(town.serving.switch(LINE, second.id), SwitchState.NEEDS_CONSENT)
    assert asked.reason and "nobody gets an answer until v2 has loaded" in asked.reason
    assert asked.next_step == "Allow a short break, or stop another model first."
    assert town.answer() == "I am v1"  # Nothing has changed.
    assert town.status(first) is LIVE

    switched = town.live(second, allow_break=True)
    assert switched.had_break
    assert town.answer() == "I am v2"
    assert len(town.servers()) == 1
    # A rollback asks nothing. One call is enough.
    assert town.done(town.serving.rollback(LINE)).had_break
    assert town.answer() == "I am v1"


def test_after_a_break_the_old_version_comes_back_when_the_new_one_fails(town: Town) -> None:
    first = town.released("I am v1", merged=True)
    second = town.released("this breaks the server", merged=True)
    town.live(first)
    assert isinstance(town.compute, SmallComputer)
    town.compute.room = 1
    asked = town.serving.switch(LINE, second.id, allow_break=True)
    assert town.done(asked, SwitchState.FAILED).had_break
    route = town.serving.route(LINE)
    assert route is not None
    town.ready(route.endpoint)
    assert town.answer() == "I am v1"


def test_no_room_even_after_a_break_changes_nothing(
    town: Town, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = town.released("I am v1", merged=True)
    town.live(first)
    assert isinstance(town.compute, SmallComputer)
    town.compute.room = -5  # Something else uses the memory.
    second = town.released("I am v2", merged=True)
    monkeypatch.setattr(town.serving, "memory_of", lambda _: 1)
    asked = town.serving.switch(LINE, second.id, allow_break=True)
    assert "of memory" in str(town.done(asked, SwitchState.FAILED).reason)
    assert town.answer() == "I am v1"


@pytest.mark.parametrize("trouble", ["breaks the server", "has broken numbers"])
def test_a_version_that_fails_its_check_gets_no_traffic(town: Town, trouble: str) -> None:
    first, second = town.released("I am v1"), town.released(f"it {trouble}")
    town.live(first)
    with users(town) as seen:
        failed = town.done(town.serving.switch(LINE, second.id), SwitchState.FAILED)
        count = len(seen)
        eventually(lambda: len(seen) > count + 10)
    assert set(seen) == {"I am v1"}
    assert failed.reason and failed.next_step
    assert (town.status(first), town.status(second)) == (LIVE, VersionStatus.CANDIDATE)
    assert [e.model.version_id for e in town.controller.endpoints()] == [first.id]
    assert town.projects.entries[-1].event.outcome is Outcome.FAILED


@pytest.mark.parametrize("merged", [False, True], ids=["adapters", "merged"])
def test_a_streamed_answer_ends_on_the_old_version(town: Town, merged: bool) -> None:
    first, second = (town.released(f"I am v{n}", merged=merged) for n in (1, 2))
    town.live(first)
    route = town.serving.route(LINE)
    assert route is not None
    old, words = route.endpoint, []
    body = {
        "messages": [{"role": "user", "content": "on and on"}],
        "stream": True,
        "max_tokens": 150,
    }
    with town.http.stream(
        "POST",
        f"{old.base_url}/chat/completions",
        json=body,
        headers={"Authorization": f"Bearer {old.api_key}"},
    ) as answer:
        lines = (line[6:] for line in answer.iter_lines() if line.startswith("data: "))
        words.append(next(lines))
        town.live(second)
        town.later = timedelta(hours=1)  # Even when the time of the old version is over.
        words += lines
    said = [json.loads(w)["choices"][0]["delta"].get("content") for w in words[:-1]]
    assert words[-1] == "[DONE]"
    assert set(said[:-1]) == {"I ", "am ", "v1 "}
    assert len(said) == 151
    assert town.answer() == "I am v2"
    eventually(lambda: town.controller.get(old.id).state is EndpointState.STOPPED)


def test_a_second_switch_waits_for_the_first(town: Town) -> None:
    first, second, third = (town.released(f"I am v{n}") for n in (1, 2, 3))
    town.live(first)
    go_on = threading.Event()
    check = town.check

    def later(*given: Any) -> None:
        go_on.wait(20)
        check(*given)

    town.check = later
    asked = town.serving.switch(LINE, second.id)
    assert town.serving.switch(LINE, second.id).id == asked.id  # A double click.
    waiting = town.serving.switch(LINE, third.id)
    assert waiting.state is SwitchState.WAITING
    for call in (town.serving.rollback, town.serving.take_down):
        with pytest.raises(SwitchRunningError):
            call(LINE)
    status = town.serving.lines.stage_status(LINE, Stage.SERVE)
    assert (status.state, len(status.active_runs)) == (StageState.RUNNING, 1)
    go_on.set()
    town.done(waiting)
    assert town.serving.get_switch(asked.id).state is SwitchState.DONE
    assert town.answer() == "I am v3"
    assert [town.status(v) for v in (first, second, third)] == [BACK, BACK, LIVE]


def test_a_rollback_names_the_next_possible_version(town: Town) -> None:
    with pytest.raises(NoRollbackError, match="no earlier version"):
        town.serving.rollback(LINE)
    first, second, third = (town.released(f"I am v{n}") for n in (1, 2, 3))
    for version in (first, second, third):
        town.live(version)
    town.registry.set_status(second.id, VersionStatus.RETIRED, reason="A test")
    with pytest.raises(NoRollbackError, match=r"v2 cannot .* next possible version is v1") as no:
        town.serving.rollback(LINE)
    assert no.value.version_id == first.id
    assert town.answer() == "I am v3"
    assert town.live(first).is_rollback
    assert town.answer() == "I am v1"
    # v3 was taken back, so nobody returns to it by accident.
    assert town.status(third) is VersionStatus.CANDIDATE
    with pytest.raises(NoRollbackError, match="no earlier version"):
        town.serving.rollback(LINE)


# --- what is written down, and what happens around it ---


def test_each_switch_is_in_the_activity_log_and_the_run_log(town: Town) -> None:
    first, second = town.released("I am v1"), town.released("I am v2")
    town.live(first)
    town.live(second, reason="Better with refunds")
    town.done(town.serving.rollback(LINE, reason="Worse with refunds"))
    noted = [e for e in town.security.audit.entries if e.object_type == "model_line"]
    assert [e.action for e in noted] == [
        "serving.switched",
        "serving.switched",
        "serving.rolled_back",
    ]
    assert dict(noted[-1].details) == {
        "from_version_id": second.id,
        "to_version_id": first.id,
        "had_break": False,
        "reason": "Worse with refunds",
    }
    events = [entry.event for entry in town.projects.entries]
    assert [e.outcome for e in events] == [Outcome.STARTED, Outcome.SUCCEEDED] * 3
    assert events[-1].summary == "Rollback to v1 is done: it answers real users now."
    assert events[-1].run_id == events[-2].run_id
    assert f"serving.route_changed {LINE}" in town.told
    route = town.serving.route(LINE)
    assert route is not None
    assert (route.version_id, route.revision) == (first.id, 3)


def test_the_old_version_is_kept_for_a_while(town: Town) -> None:
    first, second, third = (town.released(f"I am v{n}", merged=True) for n in (1, 2, 3))
    town.live(first)
    town.live(second)
    route = town.serving.route(LINE)
    assert route is not None
    assert route.previous_version_id == first.id
    assert route.previous_ready_until is not None
    town.live(third)
    # Only one old version stays loaded.
    eventually(lambda: len(town.servers()) == 2)
    town.later = timedelta(minutes=31)
    eventually(lambda: len(town.servers()) == 1)
    route = town.serving.route(LINE)
    assert route is not None
    assert (route.previous_version_id, route.previous_ready_until) == (second.id, None)
    town.done(town.serving.rollback(LINE))  # It takes longer now, and still works.
    assert town.answer() == "I am v2"


def test_the_live_version_comes_back_with_the_app(town: Town) -> None:
    first, second = town.released("I am v1"), town.released("I am v2")
    town.live(first)
    town.live(second)
    for endpoint in town.controller.endpoints():
        town.controller.stop(endpoint.id)
    town.serving = town.open()
    assert town.serving.route(LINE) is None
    town.serving.lines.bring_back()
    route = town.serving.route(LINE)
    assert route is not None
    town.ready(route.endpoint)
    assert town.answer() == "I am v2"


def test_a_live_version_that_does_not_start_again_says_why(town: Town) -> None:
    first = town.released("I am v1")
    town.live(first)
    for endpoint in town.controller.endpoints():
        town.controller.stop(endpoint.id)
    town.registry.disallow(first.id, "The release has ended.")
    town.serving = town.open()
    town.serving.lines.bring_back()
    assert town.serving.route(LINE) is None
    problem = town.serving.lines.problem(LINE)
    assert problem is not None
    assert "The release has ended." in problem.detail
    status = town.serving.lines.stage_status(LINE, Stage.SERVE)
    assert status.state is StageState.FAILED
    town.registry.allow(first.id)
    town.live(first)  # The same version once more starts it again.
    assert town.answer() == "I am v1"


def test_a_switch_that_the_end_of_the_app_cut_off_has_failed(town: Town) -> None:
    first = town.released("I am v1")
    asked = town.live(first)
    with town.database.session() as session:
        row = session.get(SwitchRow, asked.id)
        assert row is not None
        row.state = SwitchState.CHECKING
    town.serving.lines.forget_unfinished()
    after = town.serving.get_switch(asked.id)
    assert (after.state, after.next_step) == (SwitchState.FAILED, "Start the switch again.")


def test_a_live_version_cannot_be_stopped_only_taken_down(town: Town) -> None:
    first = town.released("I am v1")
    town.live(first)
    route = town.serving.route(LINE)
    assert route is not None
    with pytest.raises(ServingError, match="answers real users"):
        town.serving.stop(route.endpoint.id)
    assert "answers real users" in town.serving.lines.blockers(LINE, LineAction.ARCHIVE)[0].reason
    town.serving.take_down(LINE, reason="The pilot is over")
    town.serving.take_down(LINE)  # Twice does nothing.
    assert town.serving.route(LINE) is None
    assert town.serving.routes() == []
    assert town.status(first) is BACK
    eventually(lambda: not town.servers())
    assert town.serving.lines.blockers(LINE, LineAction.ARCHIVE) == []
    town.done(town.serving.rollback(LINE))
    assert town.answer() == "I am v1"


def test_a_line_that_is_deleted_leaves_nothing_behind(town: Town) -> None:
    town.live(town.released("I am v1"))
    town.serving.take_down(LINE)
    assert [h.count for h in town.serving.lines.holdings(LINE)] == [1]
    town.serving.lines.delete_line(LINE)
    town.serving.lines.delete_line(LINE)
    assert town.serving.lines.holdings(LINE) == []
    assert town.serving.lines.switches(LINE) == []


def test_a_version_that_a_rollout_runs_already_stays_when_the_switch_fails(town: Town) -> None:
    first, second = town.released("I am v1"), town.released("I am v2")
    town.live(first)
    canary = town.ready(town.serving.start(ModelRef.version(second.id), Purpose.PRODUCTION))

    def refuse(*_: Any) -> None:
        raise ServingError("It did not pass.")

    town.check = refuse
    town.done(town.serving.switch(LINE, second.id), SwitchState.FAILED)
    assert town.said(canary) == "I am v2"


def test_a_version_of_another_line_is_refused(town: Town) -> None:
    version = town.released("I am v1")
    with pytest.raises(ServingError, match="another model line"):
        town.serving.switch("01900000-0000-7000-8000-000000000012", version.id)


def test_an_unexpected_error_leaves_no_server_behind(town: Town) -> None:
    old, new = town.released("Old."), town.released("New.")
    town.live(old)

    def broken(*_: object) -> None:
        raise RuntimeError("Nobody thought of this")

    town.check = broken
    failed = town.done(town.serving.switch(LINE, new.id), SwitchState.FAILED)
    assert failed.reason == "Something went wrong."
    assert "Old." in town.answer()
    running = [e for e in town.serving.endpoints() if e.state is EndpointState.READY]
    assert len(running) == 1
    town.check = health.check
    town.live(new)
    assert "New." in town.answer()


def test_the_files_of_the_live_version_are_deleted(town: Town) -> None:
    """A person did that although it was in use (#170). No copy of its weights stays."""
    old, live = town.released("I am v1"), town.released("I am v2")
    town.live(old)
    town.live(live)
    chat = town.ready(town.serving.start(ModelRef.version(live.id), Purpose.TEST_CHAT))
    assert len(town.trained()) == 2
    town.serving.files_deleted(live.id, [file.digest for file in live.files])
    assert town.serving.route(LINE) is None and town.serving.lines.live_version(LINE) is None
    # The live one ends in the background, so that answers which are written now can end.
    eventually(lambda: live.id not in {e.model.version_id for e in town.serving.endpoints()})
    assert town.serving.get(chat.id).reason == "The files of this version were deleted."
    assert len(town.trained()) == 1


def test_the_files_of_a_model_are_locked_when_its_server_has_ended(town: Town) -> None:
    """DSK-12: otherwise anybody with the disk could read the weights."""

    def readable() -> list[Path]:
        return [file for file in town.trained() if file.read_bytes().startswith(b"GGUF")]

    town.live(town.released("I am v1"))
    assert len(readable()) == 1 and "I am v1" in town.answer()
    town.serving.take_down(LINE)
    eventually(lambda: not readable() and len(town.trained()) == 1)
    town.live(town.released("I am v2"))
    assert "I am v2" in town.answer()
    town.controller.close()
    assert not readable() and len(town.trained()) == 2


def test_the_key_of_the_server_is_locked(town: Town) -> None:
    """`security` takes the models out of use, and then no readable copy stays (NFR-11)."""
    town.live(town.released("I am v1"))
    locked = threading.Thread(target=town.serving.key_is_locked)
    town.serving._is_locked = True
    locked.start()
    time.sleep(0.3)
    assert town.trained() and town.serving.routes()  # `security` first notes what was live.
    town.serving.take_down(LINE)
    locked.join(20)
    assert not town.trained() and not town.serving.endpoints()


def test_the_key_comes_back_at_once(town: Town) -> None:
    town.live(town.released("I am v1"))
    town.serving._is_locked = False
    town.serving.key_is_locked()
    assert town.trained() and "I am v1" in town.answer()


def test_a_model_that_nobody_ended_does_not_outlive_the_key(town: Town) -> None:
    town.ready(town.serving.start(ModelRef.version(town.released("I am v1").id), Purpose.TEST_CHAT))
    town.serving._is_locked = True
    town.serving.key_is_locked(patience=0.1)
    assert not town.trained() and not town.serving.endpoints()
