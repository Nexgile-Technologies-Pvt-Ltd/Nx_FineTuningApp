"""Several experts judge the same rows (DAT-14, DAT-16). All people and texts are made up."""

from __future__ import annotations

import random
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa
from nx_engine.contracts.datasets import (
    Message,
    NewRow,
    ReviewState,
    RowKind,
    RowOrigin,
    RowPurpose,
    VersionNotReadyError,
)
from nx_engine.contracts.security import (
    LOCAL_USER,
    Actor,
    ActorKind,
    Identity,
    OwnWorkError,
    Person,
    Right,
)
from nx_engine.core import registry
from nx_engine.core.types import utc_now
from nx_engine.fakes.curation import make_chunk
from nx_engine.fakes.security import FakeIdentity
from nx_engine.fakes.sources import Line
from nx_engine.modules.datasets.experts import names_in
from nx_engine.modules.datasets.models import (
    SharedCategoryRecord,
    SharedItemRecord,
    SharedPlanRecord,
    SharedRoundRecord,
    SharedTaskRecord,
)
from nx_engine.modules.datasets.review import (
    NewDecision,
    ReasonMissingError,
    ReviewDecision,
    RowIsSharedError,
    SampleSettings,
)
from nx_engine.modules.datasets.shared_plan import (
    AgreementState,
    CategoryView,
    NewSharedAnswer,
    NoSharedTaskError,
    SharedPlan,
    SharedPlanCategory,
    SharedReviewNotPossibleError,
)
from nx_engine.modules.datasets.store import LeftOutReason
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import LINE, PROJECT, chat, cite

GOOD = NewSharedAnswer(decision=ReviewDecision.ACCEPT, seconds=12)
BAD = NewSharedAnswer(
    decision=ReviewDecision.REJECT, points=[2], comment="Half is missing.", seconds=20
)


class Office:
    """A team server with experts, and a draft with rows."""

    def __init__(self, world: World, identity: FakeIdentity) -> None:
        self.world = world
        self.identity = identity
        self.shared = world.service.shared
        self.results = world.service.shared_results
        self.people: dict[str, Person] = {}
        self.at = utc_now()
        world.service.now = lambda: self.at
        for name in ("Ada", "Ben", "Cem", "Dea"):
            self.join(name)

    def join(self, name: str, *rights: Right) -> str:
        person = self.identity.add(name, *(rights or (Right.REVIEW,)), email=f"{name}@example.com")
        self.people[name] = person
        return person.id

    def leave(self, name: str) -> None:
        del self.identity.known[self.people[name].id]

    def named(self, name: str) -> AbstractContextManager[None]:
        person = self.people[name]
        return self.identity.acting_as(Actor(kind=ActorKind.USER, name=person.name, id=person.id))

    def plan(
        self, experts: str = "Ada Ben Cem", decider: str = "Dea", **said: object
    ) -> SharedPlan:
        ids = tuple(self.people[name].id for name in experts.split())
        values: dict[str, object] = {
            "categories": (SharedPlanCategory(category="Visa", experts=ids),),
            "deciders": tuple(self.people[name].id for name in decider.split()),
            "rows": 20,
        }
        plan = SharedPlan(**(values | said))  # type: ignore[arg-type]
        self.shared.set_plan(PROJECT, None, plan)
        return plan

    def draft(self, count: int = 20, category: str | None = "Visa", **changes: object) -> str:
        version = self.world.service.create_draft(name="Sample", project_id=PROJECT).id
        self.fill(version, count, category, **changes)
        return version

    def fill(
        self, version: str, count: int, category: str | None = "Visa", **changes: object
    ) -> None:
        start = self.world.service.get_version(version).row_count
        rows = [
            chat(f"Question {i} about {category}?", f"Answer {i}.", category=category, **changes)
            for i in range(start, start + count)
        ]
        self.world.service.add_rows(version, rows)

    def tasks(self, version: str, name: str) -> list[str]:
        with self.named(name):
            return [it.row_id for it in self.shared.mine(version).tasks if not it.decides]

    def to_decide(self, version: str, name: str) -> list[str]:
        with self.named(name):
            return [it.row_id for it in self.shared.mine(version).tasks if it.decides]

    def judges(self, version: str) -> dict[str, list[str]]:
        """Who has to judge each row."""
        out: dict[str, list[str]] = {}
        for name in self.people:
            for row_id in self.tasks(version, name):
                out.setdefault(row_id, []).append(name)
        return out

    def answer(self, version: str, name: str, row_id: str, said: NewSharedAnswer = GOOD) -> None:
        with self.named(name):
            self.shared.answer(version, row_id, said)

    def all_answer(self, version: str, say: Callable[[str, str], NewSharedAnswer]) -> None:
        for name in self.people:
            for row_id in self.tasks(version, name):
                self.answer(version, name, row_id, say(name, row_id))

    def category(self, version: str, name: str | None = "Visa") -> CategoryView:
        return next(it for it in self.results.status(version).categories if it.category == name)

    def review_of(self, version: str, row_id: str) -> ReviewState:
        entries = self.world.service.list_rows(version, limit=1000)
        return next(it.row.review for it in entries if it.row.row_id == row_id)


@pytest.fixture
def office(world: World) -> Iterator[Office]:
    identity = FakeIdentity()
    registry.current().provide(Identity, identity)
    world.audit._identity = identity
    yield Office(world, identity)


def split_by_two(version: str, office: Office) -> tuple[str, str, str]:
    """A row with its two judges."""
    row_id, judges = next(iter(office.judges(version).items()))
    first, second = judges
    return row_id, first, second


# The plan


def test_the_desktop_app_has_nobody_to_share_with(world: World) -> None:
    view = world.service.shared.plan(PROJECT, None)
    assert view.plan is None and view.people == ()
    plan = SharedPlan(
        categories=(SharedPlanCategory(category=None, experts=("a", "b")),), deciders=("c",)
    )
    with pytest.raises(SharedReviewNotPossibleError, match="knows nobody else") as refused:
        world.service.shared.set_plan(PROJECT, None, plan)
    assert "team server" in (refused.value.next_step or "")


def test_a_plan_needs_people_who_may_review_and_somebody_who_can_decide(office: Office) -> None:
    office.join("Viv", Right.LOOK)
    shared_login = office.identity.add("Desk", Right.REVIEW, shared=True)
    assert [p.name for p in office.shared.plan(PROJECT, None).people] == [
        "Ada",
        "Ben",
        "Cem",
        "Dea",
    ]
    with pytest.raises(SharedReviewNotPossibleError, match="may not review"):
        office.plan("Ada Viv")
    with pytest.raises(SharedReviewNotPossibleError, match="may not review"):
        office.plan(deciders=(shared_login.id,))
    # Ada judges and decides, so Ben is alone when Ada decides.
    with pytest.raises(SharedReviewNotPossibleError, match="another person who decides"):
        office.plan("Ada Ben", "Ada")
    with pytest.raises(ValueError, match="twice"):
        office.plan("Ada Ada")
    assert office.shared.plan(PROJECT, None).version == 0


def test_each_change_of_the_plan_is_kept_and_it_can_be_switched_off(office: Office) -> None:
    office.plan()
    office.plan()
    assert office.shared.plan(PROJECT, None).version == 1
    office.plan(minimum=0.8)
    version = office.draft()
    assert office.world.service.blockers_of(version)[0].code == "datasets.shared_review_not_started"
    view = office.shared.set_plan(PROJECT, None, None)
    assert (view.plan, view.version) == (None, 3)
    assert not office.world.service.blockers_of(version)
    with office.world.session() as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(SharedPlanRecord)) == 3
    assert office.world.audit.actions().count("datasets.shared_plan_changed") == 3


# Giving out the rows


def test_each_row_gets_so_many_experts_and_the_work_is_even(office: Office) -> None:
    office.plan(rows=30)
    version = office.draft(60)
    started = office.shared.start(version)
    assert (started.rows, started.passed_over) == (30, 0)
    judges = office.judges(version)
    assert len(judges) == 30
    assert all(len(set(names)) == 2 for names in judges.values())
    counts = {name: len(office.tasks(version, name)) for name in office.people}
    assert counts == {"Ada": 20, "Ben": 20, "Cem": 20, "Dea": 0}
    # Not always the same two people.
    assert len({tuple(names) for names in judges.values()}) == 3


def test_nobody_judges_a_row_or_a_document_of_their_own(office: Office) -> None:
    document = office.world.sources.add("SAMPLE visa.pdf", [Line("Ten days.")], project_id=PROJECT)
    entry = office.world.sources._versions[document.id][-1]
    office.world.sources._versions[document.id][-1] = (
        replace(entry[0], author="Cem; Somebody Else"),
        *entry[1:],
    )
    chunk = make_chunk("Ten days.", project_id=PROJECT, document_id=document.id)
    office.plan("Ada Ben Cem", rows=100)
    version = office.draft(10, citations=(cite(chunk),))
    office.fill(version, 10, written_by="ada")
    office.fill(version, 10)
    rows = [r.row_id for r in office.world.service.iter_rows(version)]
    with office.named("Ben"):
        # Whoever changed a row wrote it, too.
        office.world.service.edit_row(version, rows[25], category="Visa ")
        office.world.service.edit_row(version, rows[25], category="Visa")
    office.shared.start(version)
    judges = office.judges(version)
    assert len(judges) == 30
    assert all("Cem" not in judges[row] for row in rows[:10])
    assert all("Ada" not in judges[row] for row in rows[10:20])
    assert "Ben" not in judges[rows[25]]


def test_rows_that_too_few_experts_may_judge_are_passed_over_and_counted(office: Office) -> None:
    office.plan("Ada Ben")
    version = office.draft(5, written_by="Ada")
    with pytest.raises(SharedReviewNotPossibleError, match="5 rows are left, and too few") as error:
        office.shared.start(version)
    assert error.value.next_step == "Add experts to the plan."
    office.fill(version, 3)
    started = office.shared.start(version)
    assert (started.rows, started.passed_over) == (3, 5)


def test_a_person_who_can_decide_is_left_over_for_each_row(office: Office) -> None:
    office.plan("Ada Ben Cem", "Ada Ben Cem", rows=30)
    version = office.draft(30)
    office.shared.start(version)
    office.all_answer(version, lambda name, row: GOOD if name < "Ben" else BAD)
    disputed = office.category(version).disputed
    assert disputed
    found = [row for name in office.people for row in office.to_decide(version, name)]
    assert len(found) == len(set(found)) == disputed


@pytest.mark.parametrize(
    ("written", "person"),
    [
        ("Kim Sample", "kim sample"),
        ("Sample, Kim", "kim sample"),
        ("Ada Example; Kim Sample", "kim sample"),
        ("Ada Example and Kim Sample", "kim sample"),
        ("kim@example.com", "kim@example.com"),
    ],
)
def test_a_name_is_found_however_the_file_writes_it(written: str, person: str) -> None:
    assert person in names_in(written)


# Blind answers


def test_nobody_sees_an_answer_before_all_are_there(office: Office) -> None:
    office.plan()
    version = office.draft()
    office.shared.start(version)
    row_id, first, second = split_by_two(version, office)
    before = office.results.status(version)
    office.answer(version, first, row_id, BAD)

    with office.named(second):
        shown = office.shared.row(version, row_id)
        assert shown.answers == ()
        assert shown.details.review is None
        assert shown.details.row.review is ReviewState.UNREVIEWED
        assert BAD.comment not in str(shown)
    # The numbers for everybody say only that one more answer is there.
    after = office.results.status(version)
    assert after.categories == (
        replace(before.categories[0], waiting=before.categories[0].waiting - 1),
    )
    assert not after.unclear
    entry = office.world.audit.entries[-1]
    assert entry.action == "datasets.shared_answer_sent"
    assert set(entry.details) == {"version_id", "round"}
    # Those who are not asked see nothing at all, and neither does somebody who may decide.
    for name in ("Dea", first):
        with office.named(name), pytest.raises(NoSharedTaskError):
            office.shared.row(version, row_id)
    # An answer stands. Nobody changes it after hearing what others think.
    with office.named(first), pytest.raises(NoSharedTaskError):
        office.shared.answer(version, row_id, GOOD)


def test_nobody_decides_alone_about_a_row_that_experts_judge(office: Office) -> None:
    office.plan()
    version = office.draft()
    office.shared.start(version)
    row_id, first, second = split_by_two(version, office)
    said = NewDecision(decision=ReviewDecision.ACCEPT, seconds=4)
    with pytest.raises(RowIsSharedError):
        office.world.service.reviews.decide(version, row_id, said)
    office.fill(version, 5)
    sample = office.world.service.reviews.start(version, SampleSettings(size=100))
    assert len(sample.items) == 5
    office.answer(version, first, row_id)
    office.answer(version, second, row_id)
    office.world.service.reviews.decide(version, row_id, said)


def test_equal_answers_are_the_decision(office: Office) -> None:
    office.plan()
    version = office.draft()
    office.shared.start(version)
    judges = iter(office.judges(version).items())
    good, two = next(judges)
    for name in two:
        office.answer(version, name, good)
    assert office.review_of(version, good) is ReviewState.ACCEPTED
    bad, two = next(judges)
    office.answer(version, two[0], bad, BAD)
    office.answer(
        version,
        two[1],
        bad,
        NewSharedAnswer(
            decision=ReviewDecision.REJECT, points=[1], comment="Wrong day.", seconds=3
        ),
    )
    details = office.world.service.trails.details(version, bad)
    assert details.left_out == "rejected"
    review = details.review
    assert review is not None
    assert review.decided_by == ", ".join(sorted(two))
    assert set(review.comment.split("\n\n")) == {"Half is missing.", "Wrong day."}
    assert len(review.points) == 2
    office.world.service.wait_for_checks(version)


def test_an_answer_needs_a_reason_when_the_row_is_not_good(office: Office) -> None:
    office.plan()
    version = office.draft()
    office.shared.start(version)
    row_id, first, _ = split_by_two(version, office)
    with office.named(first):
        with pytest.raises(ReasonMissingError):
            office.shared.answer(
                version, row_id, NewSharedAnswer(decision=ReviewDecision.REJECT, seconds=1)
            )
        with pytest.raises(ReasonMissingError, match="4 points"):
            office.shared.answer(
                version,
                row_id,
                NewSharedAnswer(decision=ReviewDecision.REJECT, points=[9], seconds=1),
            )
    with pytest.raises(ValueError, match="accepts or rejects"):
        NewSharedAnswer(decision=ReviewDecision.EDIT, seconds=1)


# A third person


def test_a_third_person_decides_when_two_disagree(office: Office) -> None:
    office.plan("Ada Ben Cem", "Cem Dea")
    version = office.draft()
    office.shared.start(version)
    row_id, judges = next(it for it in office.judges(version).items() if "Cem" in it[1])
    other = next(name for name in judges if name != "Cem")
    office.answer(version, "Cem", row_id)
    office.answer(version, other, row_id, BAD)
    assert office.review_of(version, row_id) is ReviewState.UNREVIEWED
    assert office.category(version).disputed == 1
    # Cem may decide about others, but has judged this one.
    assert row_id in office.to_decide(version, "Dea")
    assert not office.to_decide(version, "Cem") and not office.to_decide(version, other)
    with office.named("Cem"), pytest.raises(NoSharedTaskError):
        office.shared.decide(
            version, row_id, NewDecision(decision=ReviewDecision.ACCEPT, seconds=1)
        )
    with office.named("Dea"):
        shown = office.shared.row(version, row_id)
        assert sorted(it.decision for it in shown.answers) == ["accept", "reject"]
        assert "Half is missing." in {it.comment for it in shown.answers}
        assert not any(name in str(shown.answers) for name in office.people)
        office.shared.decide(
            version,
            row_id,
            NewDecision(decision=ReviewDecision.EDIT, comment="Complete now.", seconds=30),
            messages=chat("Question?", "The whole answer.").messages,
        )
    assert office.review_of(version, row_id) is ReviewState.EDITED
    details = office.world.service.trails.details(version, row_id)
    assert details.review is not None and details.review.decided_by == "Dea"
    assert not office.to_decide(version, "Dea")
    view = office.category(version)
    assert (view.disputed, view.agreement.rows, view.agreement.same) == (0, 1, 0)


def test_the_author_of_a_row_does_not_decide_about_it(office: Office) -> None:
    office.plan("Ada Ben", "Cem Dea")
    version = office.draft(5, written_by="Dea")
    office.shared.start(version)
    office.all_answer(version, lambda name, row: GOOD if name == "Ada" else BAD)
    assert len(office.to_decide(version, "Cem")) == 5
    assert not office.to_decide(version, "Dea")


# The measure and the release


def simulate(office: Office, version: str, rate: float, good: float = 0.6) -> None:
    """Experts who say with this rate what is true of a row, and guess otherwise."""
    # What is said follows from the place of the row alone. The ids are new in each run, and they decide who
    # judges which row and in which order.
    chance = {
        row.row_id: random.Random(f"row {place}")
        for place, row in enumerate(office.world.service.iter_rows(version))
    }
    truth = {row_id: rng.random() < good for row_id, rng in chance.items()}

    def say(name: str, row_id: str) -> NewSharedAnswer:
        rng = chance[row_id]
        said = truth[row_id] if rng.random() < rate else rng.random() < good
        return GOOD if said else BAD

    office.all_answer(version, say)


@pytest.mark.parametrize(
    ("rate", "state"), [(0.98, AgreementState.MET), (0.5, AgreementState.BELOW)]
)
def test_experts_with_a_known_rate_of_agreement(
    office: Office, rate: float, state: AgreementState
) -> None:
    office.plan(rows=120)
    version = office.draft(120)
    office.shared.start(version)
    simulate(office, version, rate)
    for row_id in office.to_decide(version, "Dea"):
        with office.named("Dea"):
            office.shared.decide(
                version, row_id, NewDecision(decision=ReviewDecision.ACCEPT, seconds=1)
            )
    view = office.category(version)
    # Two of them agree with the rate squared, beyond chance.
    assert view.agreement.alpha == pytest.approx(rate**2, abs=0.15)
    assert (view.agreement.rows, view.agreement.answers) == (120, 240)
    assert view.state is state
    codes = [it.code for it in office.world.service.blockers_of(version)]
    assert codes == ([] if state is AgreementState.MET else ["datasets.agreement_too_low"])
    if state is AgreementState.BELOW:
        with pytest.raises(
            VersionNotReadyError, match=r"agree too little about “Visa” \(0\.\d\d\)"
        ):
            office.world.freeze(version)
    else:
        office.world.freeze(version)


def test_only_the_category_below_the_minimum_blocks_and_a_clearer_rubric_helps(
    office: Office,
) -> None:
    ids = tuple(office.people[name].id for name in ("Ada", "Ben"))
    office.plan(
        categories=(
            SharedPlanCategory(category="Visa", experts=ids),
            SharedPlanCategory(category="Travel", experts=ids),
            SharedPlanCategory(category="Nobody has a row in it", experts=ids),
        )
    )
    version = office.draft(20)
    office.fill(version, 20, "Travel")
    office.fill(version, 2, "Meals")
    office.shared.start(version)
    rows = {r.row_id: r.category for r in office.world.service.iter_rows(version)}
    places = {row_id: n for n, row_id in enumerate(rows)}

    def say(name: str, row_id: str) -> NewSharedAnswer:
        if rows[row_id] == "Visa" and name == "Ben":
            return GOOD if places[row_id] % 3 else BAD
        return GOOD if places[row_id] % 2 else BAD

    office.all_answer(version, say)
    [waiting] = office.world.service.blockers_of(version)
    assert waiting.code == "datasets.shared_review_waiting"
    decide_all(office, version)
    status = office.results.status(version)
    assert [(it.category, it.state) for it in status.categories] == [
        ("Visa", AgreementState.BELOW),
        ("Travel", AgreementState.MET),
    ]
    assert status.without_plan == ("Meals",)
    [point] = status.unclear
    assert point.text == "The answer is complete, and has nothing that was not asked."
    assert (point.found.point, point.found.named) == (2, 23)
    assert (
        point.found.split
        == status.categories[0].agreement.rows - status.categories[0].agreement.same
    )
    [blocker] = office.world.service.blockers_of(version)
    assert "“Visa”" in blocker.detail and "Travel" not in blocker.detail
    assert "0.67" in blocker.detail

    office.world.service.reviews.set_rubric(
        PROJECT, None, ["Complete: every question has a reply."]
    )
    assert office.results.status(version).old_rubric
    office.fill(version, 1, "Visa")
    office.shared.start(version, ["Visa"])
    row_id = office.tasks(version, "Ada")[0]
    with office.named("Ada"):
        assert office.shared.row(version, row_id).rubric.version == 2
    office.all_answer(version, lambda name, row: GOOD.model_copy(update={"points": []}))
    view = office.category(version)
    assert view.state is AgreementState.MET
    # The earlier round stays to be seen.
    [earlier] = view.earlier
    assert earlier.rows == 20 and earlier.alpha is not None and earlier.alpha < 0.667
    assert not office.world.service.blockers_of(version)


def decide_all(office: Office, version: str) -> None:
    for name in office.people:
        for row_id in office.to_decide(version, name):
            with office.named(name):
                office.shared.decide(
                    version, row_id, NewDecision(decision=ReviewDecision.ACCEPT, seconds=1)
                )


def test_a_category_with_nearly_always_the_same_answer_says_so_and_can_be_allowed(
    office: Office,
) -> None:
    office.plan("Ada Ben", rows=40)
    version = office.draft(40)
    office.shared.start(version)
    odd = office.tasks(version, "Ada")[0]
    office.all_answer(version, lambda name, row: BAD if (name, row) == ("Ada", odd) else GOOD)
    decide_all(office, version)
    view = office.category(version)
    assert view.agreement.same == 39 and view.agreement.lopsided
    assert view.state is AgreementState.BELOW
    with office.named("Ben"), pytest.raises(OwnWorkError):
        office.results.allow(version, "Visa", "I agree with myself")
    with office.named("Dea"):
        with pytest.raises(SharedReviewNotPossibleError, match="reason is missing"):
            office.results.allow(version, "Visa", " ")
        office.results.allow(version, "Visa", "39 of 40 rows have equal answers.")
    view = office.category(version)
    assert (view.state, view.allowed_by) == (AgreementState.ALLOWED, "Dea")
    assert office.world.audit.actions()[-1] == "datasets.shared_category_allowed"
    office.world.freeze(version)


def test_real_disagreement_cannot_be_allowed(office: Office) -> None:
    office.plan("Ada Ben")
    version = office.draft()
    office.shared.start(version)
    office.all_answer(version, lambda name, row: BAD if (name == "Ada") == (row < "z") else GOOD)
    decide_all(office, version)
    assert office.category(version).state is AgreementState.BELOW
    with office.named("Dea"), pytest.raises(SharedReviewNotPossibleError, match="disagree"):
        office.results.allow(version, "Visa", "Good enough")


def test_when_nobody_ever_disagrees_the_category_passes(office: Office) -> None:
    office.plan("Ada Ben")
    version = office.draft()
    office.shared.start(version)
    office.all_answer(version, lambda name, row: GOOD)
    view = office.category(version)
    assert (view.agreement.alpha, view.agreement.lopsided) == (None, True)
    assert view.state is AgreementState.MET


# Late, gone and left


def test_a_late_task_goes_to_another_person(office: Office) -> None:
    office.plan(days=7)
    version = office.draft(12)
    office.shared.start(version)
    late = office.tasks(version, "Ada")
    for name in ("Ben", "Cem"):
        for row_id in office.tasks(version, name):
            office.answer(version, name, row_id)
    office.at += timedelta(days=6)
    assert office.shared.look_after_all() == 0
    office.at += timedelta(days=2)
    assert office.category(version).late == len(late)
    assert office.shared.look_after_all() == len(late)
    assert not office.tasks(version, "Ada")
    with office.named("Ada"), pytest.raises(NoSharedTaskError) as error:
        office.shared.answer(version, late[0], GOOD)
    assert "due date" in error.value.next_step
    judges = office.judges(version)
    assert set(judges) == set(late)
    assert all(names in (["Ben"], ["Cem"]) for names in judges.values())
    view = office.category(version)
    assert (view.waiting, view.late) == (len(late), 0)
    entry = office.world.audit.entries[-1]
    assert (entry.action, entry.details["late"]) == ("datasets.shared_tasks_moved", len(late))
    # A few minutes later there is nothing to do.
    assert office.shared.look_after_all() == 0


def test_when_nobody_else_is_there_a_late_task_stays(office: Office) -> None:
    office.plan("Ada Ben")
    version = office.draft(4)
    office.shared.start(version)
    office.at += timedelta(days=30)
    assert office.shared.look_after_all() == 0
    assert office.category(version).late == 8
    for name in ("Ada", "Ben"):
        for row_id in office.tasks(version, name):
            office.answer(version, name, row_id)
    assert office.category(version).state is AgreementState.MET


def test_when_somebody_leaves_others_go_on_and_past_answers_stay(office: Office) -> None:
    office.plan("Ada Ben Cem", "Dea")
    version = office.draft(12)
    office.shared.start(version)
    mine = office.tasks(version, "Ada")
    office.answer(version, "Ada", mine[0], BAD)
    judged = next(name for name in ("Ben", "Cem") if mine[0] in office.tasks(version, name))
    office.leave("Ada")
    assert office.shared.look_after_all() == len(mine) - 1
    judges = office.judges(version)
    assert not any("Ada" in names for names in judges.values())
    assert all(sorted(judges[row]) == ["Ben", "Cem"] for row in mine[1:])
    # The answer of the one who left counts, and the decision still has the name.
    office.answer(version, judged, mine[0], BAD)
    review = office.world.service.trails.details(version, mine[0]).review
    assert review is not None and review.decided_by == f"Ada, {judged}"
    [ada] = [it for it in office.results.status(version).experts if it.name == "Ada"]
    assert (ada.answered, ada.open) == (1, 0)


def test_tasks_without_anybody_wait_for_a_new_expert(office: Office) -> None:
    office.plan("Ada Ben")
    version = office.draft(3)
    office.shared.start(version)
    office.leave("Ada")
    assert office.shared.look_after_all() == 0
    view = office.category(version)
    assert (view.waiting, view.nobody) == (6, 3)
    office.shared.look_after_all()
    assert office.category(version).nobody == 3
    office.join("Eli")
    office.plan("Ben Eli")
    assert office.shared.look_after_all() == 3
    assert len(office.tasks(version, "Eli")) == 3
    assert office.category(version).nobody == 0


def test_a_row_that_changes_or_goes_does_not_wait_any_more(office: Office) -> None:
    office.plan("Ada Ben")
    version = office.draft(4)
    office.shared.start(version)
    rows = office.tasks(version, "Ada")
    office.answer(version, "Ada", rows[0])
    office.world.service.edit_row(
        version, rows[0], messages=chat("Question?", "Another answer.").messages
    )
    office.world.service.leave_out(version, [rows[1]], LeftOutReason.BY_USER)
    # It became a blind test case, so nobody may read it here any more.
    office.world.evaluation.hidden_rows.add(rows[2])
    assert len(office.tasks(version, "Ben")) == 1
    office.shared.look_after_all()
    view = office.category(version)
    assert (view.sample, view.waiting) == (1, 2)
    for name in ("Ada", "Ben"):
        for row_id in office.tasks(version, name):
            office.answer(version, name, row_id)
    assert office.category(version).state is AgreementState.MET


# Versions


def test_the_next_version_keeps_the_result_until_many_rows_come_in(office: Office) -> None:
    office.plan("Ada Ben")
    first = office.draft(20)
    office.shared.start(first)
    office.all_answer(first, lambda name, row: GOOD)
    office.world.freeze(first)
    second = office.world.service.create_draft(project_id=PROJECT, parent_version_id=first).id
    view = office.category(second)
    assert (view.state, view.from_version) == (AgreementState.MET, 1)
    office.fill(second, 2)
    assert office.category(second).state is AgreementState.MET
    office.fill(second, 1)
    assert office.category(second).state is AgreementState.GREW
    [blocker] = office.world.service.blockers_of(second)
    assert blocker.code == "datasets.shared_review_too_old"
    assert office.shared.start(second).rows == 3
    assert office.category(second).from_version is None


def test_a_new_round_ends_what_is_open(office: Office) -> None:
    office.plan("Ada Ben", rows=5)
    version = office.draft(20)
    office.shared.start(version)
    first = set(office.judges(version))
    office.shared.start(version)
    second = set(office.judges(version))
    assert len(second) == 5 and not first & second
    assert office.category(version).waiting == 10


def alone(office: Office, version: str, row_id: str, decision: ReviewDecision) -> None:
    points = [1] if decision is ReviewDecision.REJECT else []
    said = NewDecision(decision=decision, points=points, seconds=3)
    office.world.service.reviews.decide(version, row_id, said)


def test_a_small_category_is_judged_again_after_its_rubric_is_clearer(office: Office) -> None:
    office.plan("Ada Ben")
    version = office.draft(6)
    office.shared.start(version)
    odd = set(sorted(office.judges(version))[:3])
    office.all_answer(version, lambda name, row: BAD if name == "Ada" and row in odd else GOOD)
    decide_all(office, version)
    assert office.category(version).state is AgreementState.BELOW
    with pytest.raises(SharedReviewNotPossibleError, match="with this rubric") as refused:
        office.shared.start(version)
    assert "unclear points" in (refused.value.next_step or "")

    office.at += timedelta(days=1)
    office.world.service.reviews.set_rubric(PROJECT, None, ["It names every step."])
    assert office.shared.start(version).rows == 6
    row_id = office.tasks(version, "Ada")[0]
    with office.named("Ada"):
        details = office.shared.row(version, row_id).details
    assert (details.review, details.row.review) == (None, ReviewState.UNREVIEWED)
    assert office.review_of(version, row_id) is ReviewState.ACCEPTED, "until there is a new one"
    [blocker] = office.world.service.blockers_of(version)
    assert blocker.code == "datasets.shared_review_waiting"

    office.at += timedelta(days=1)
    office.shared.look_after_all()
    assert office.category(version).waiting == 12, "an old decision is no answer"
    worse = NewSharedAnswer(decision=ReviewDecision.REJECT, points=[1], seconds=5)
    office.all_answer(version, lambda name, row: worse if row == row_id else GOOD)
    view = office.category(version)
    assert (view.state, view.sample, view.agreement.same) == (AgreementState.MET, 6, 6)
    assert [it.same for it in view.earlier] == [3]
    assert office.review_of(version, row_id) is ReviewState.REJECTED
    assert not office.world.service.blockers_of(version)


def test_rounds_with_the_same_rubric_count_together(office: Office) -> None:
    office.plan("Ada Ben")
    version = office.draft(12)
    office.shared.start(version)
    odd = set(sorted(office.judges(version))[:4])
    office.all_answer(version, lambda name, row: BAD if name == "Ada" and row in odd else GOOD)
    office.fill(version, 1)
    # A round of one row cannot hide what they said about the twelve before.
    assert office.shared.start(version).rows == 1
    assert len(office.to_decide(version, "Dea")) == 4, "their decisions are still needed"
    office.all_answer(version, lambda name, row: GOOD)
    decide_all(office, version)
    view = office.category(version)
    assert (view.state, view.sample) == (AgreementState.BELOW, 13)
    assert (view.agreement.rows, view.agreement.same, view.earlier) == (13, 9, ())


def test_the_rounds_of_the_version_before_count_on(office: Office) -> None:
    office.plan("Ada Ben")
    first = office.draft(10)
    office.shared.start(first)
    office.all_answer(first, lambda name, row: GOOD)
    office.world.service.freeze(first)
    second = office.world.service.create_draft(project_id=PROJECT, parent_version_id=first).id
    office.fill(second, 2)
    assert office.category(second).state is AgreementState.GREW
    assert office.shared.start(second).rows == 2
    office.all_answer(second, lambda name, row: GOOD)
    view = office.category(second)
    assert (view.state, view.sample, view.agreement.rows) == (AgreementState.MET, 12, 12)
    assert view.from_version is None


def test_rows_of_a_round_that_ended_early_come_back_when_no_others_are_left(
    office: Office,
) -> None:
    office.plan("Ada Ben", rows=5)
    version = office.draft(8)
    office.shared.start(version)
    first = set(office.judges(version))
    assert office.shared.start(version).rows == 5
    second = set(office.judges(version))
    assert len(second - first) == 3 and len(second & first) == 2


def test_experts_can_judge_what_one_person_has_reviewed_before(office: Office) -> None:
    office.plan("Ada Ben", rows=5)
    version = office.draft(6)
    rows = [it.row_id for it in office.world.service.iter_rows(version)]
    for row_id in rows[:4]:
        alone(office, version, row_id, ReviewDecision.ACCEPT)
    office.at += timedelta(hours=1)
    office.shared.start(version)
    chosen = set(office.judges(version))
    assert set(rows[4:]) < chosen, "first the rows that nobody has reviewed"
    office.at += timedelta(hours=1)
    office.all_answer(version, lambda name, row: BAD)
    assert {office.review_of(version, it) for it in chosen} == {ReviewState.REJECTED}


def test_an_old_decision_does_not_hide_that_the_new_one_is_missing(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    office.plan("Ada Ben")
    version = office.draft(1)
    [row] = office.world.service.iter_rows(version)
    alone(office, version, row.row_id, ReviewDecision.ACCEPT)
    office.at += timedelta(hours=1)
    office.shared.start(version)
    with monkeypatch.context() as patch:
        patch.setattr(office.shared, "_apply", lambda *_: None)
        office.all_answer(version, lambda name, row: BAD)
    office.shared.look_after_all()
    assert office.review_of(version, row.row_id) is ReviewState.REJECTED
    # Later, somebody takes the row back alone. That stays, whatever the experts said before.
    office.at += timedelta(hours=1)
    alone(office, version, row.row_id, ReviewDecision.ACCEPT)
    office.shared.look_after_all()
    assert office.review_of(version, row.row_id) is ReviewState.ACCEPTED


def test_nothing_is_left_after_a_version_is_deleted(office: Office) -> None:
    office.plan("Ada Ben")
    version = office.draft(5)
    office.shared.start(version)
    office.all_answer(version, lambda name, row: BAD)
    office.world.service.wait_for_checks(version)
    office.world.service.delete_version(version)
    with office.world.session() as session:
        for table in (SharedTaskRecord, SharedItemRecord, SharedCategoryRecord, SharedRoundRecord):
            assert not session.scalar(sa.select(sa.func.count()).select_from(table))


def test_a_stop_after_the_last_answer_loses_no_decision(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    office.plan("Ada Ben")
    version = office.draft(5)
    office.shared.start(version)
    row_id = office.tasks(version, "Ada")[0]
    office.answer(version, "Ada", row_id)
    with monkeypatch.context() as patch:
        patch.setattr(office.shared, "_apply", lambda *_: None)
        office.answer(version, "Ben", row_id)
    assert office.review_of(version, row_id) is ReviewState.UNREVIEWED
    office.shared.look_after_all()
    assert office.review_of(version, row_id) is ReviewState.ACCEPTED


def test_my_work_lists_the_drafts_that_wait_for_me(office: Office) -> None:
    office.plan("Ada Ben")
    version = office.draft(5)
    office.draft(5)
    office.shared.start(version)
    with office.named("Ada"):
        [work] = office.shared.my_work(PROJECT)
        assert (work.version_id, work.open, work.late, work.to_decide) == (version, 5, 0, 0)
        assert work.due_at == office.at + timedelta(days=7)
    with office.named("Dea"):
        assert office.shared.my_work(PROJECT) == []
    office.all_answer(version, lambda name, row: GOOD if name == "Ada" else BAD)
    with office.named("Dea"):
        [work] = office.shared.my_work(PROJECT)
        assert (work.open, work.to_decide, work.due_at) == (0, 5, None)
    # On the desktop there is nobody to share with.
    assert office.shared.my_work(PROJECT) == []


def test_a_line_has_a_plan_of_its_own(office: Office) -> None:
    plan = office.plan("Ada Ben")
    office.shared.set_plan(PROJECT, LINE, replace_minimum(plan, 0.9))
    of_line = office.shared.plan(PROJECT, LINE).plan
    of_project = office.shared.plan(PROJECT, None).plan
    assert of_line is not None and of_line.minimum == 0.9
    assert of_project is not None and of_project.minimum == 0.667


def replace_minimum(plan: SharedPlan, minimum: float) -> SharedPlan:
    return plan.model_copy(update={"minimum": minimum})


def test_a_row_that_is_only_a_question_has_no_answer_to_judge(office: Office) -> None:
    office.plan("Ada Ben")
    version = office.draft(3)
    asks = [
        NewRow(
            kind=RowKind.CHAT,
            messages=(Message(role="user", content=f"Only question {i}?"),),
            category="Visa",
            origin=RowOrigin.PERSON,
            purpose=RowPurpose.QUESTION,
        )
        for i in range(5)
    ]
    office.world.service.add_rows(version, asks)
    assert office.shared.start(version).rows == 3
    assert office.category(version).rows == 3


class ByThread(FakeIdentity):
    """Each thread acts for another person, as the requests of a team server do."""

    def __init__(self) -> None:
        self.here = threading.local()
        super().__init__()

    @property
    def acting(self) -> Actor:
        return getattr(self.here, "actor", LOCAL_USER)

    @acting.setter
    def acting(self, actor: Actor) -> None:
        self.here.actor = actor


def test_two_last_answers_at_the_same_moment_still_decide_the_row(world: World) -> None:
    identity = ByThread()
    registry.current().provide(Identity, identity)
    office = Office(world, identity)
    office.plan("Ada Ben")
    version = office.draft(12)
    office.shared.start(version)
    start = threading.Barrier(2)

    def work(name: str) -> None:
        for row_id in office.tasks(version, name):
            start.wait(30)
            office.answer(version, name, row_id)

    with ThreadPoolExecutor(2) as pool:
        for done in [pool.submit(work, name) for name in ("Ada", "Ben")]:
            done.result(60)
    view = office.category(version)
    assert (view.waiting, view.agreement.rows, view.state) == (0, 12, AgreementState.MET)
    rows = office.world.service.iter_rows(version)
    assert {row.review for row in rows} == {ReviewState.ACCEPTED}
