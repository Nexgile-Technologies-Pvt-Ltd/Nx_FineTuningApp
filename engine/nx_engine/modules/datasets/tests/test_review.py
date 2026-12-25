"""A person reviews rows: rubric, samples, decisions, and what they say (DAT-7)."""

from __future__ import annotations

from collections import Counter
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.datasets import (
    CheckResult,
    DatasetRow,
    Message,
    ReviewState,
    Split,
    VersionFrozenError,
)
from nx_engine.modules.datasets.review import (
    PROPOSED,
    NewDecision,
    NothingToReviewError,
    ReasonMissingError,
    ReviewDecision,
    ReviewItemState,
    ReviewMethod,
    RubricNotValidError,
    Sample,
    SampleSettings,
)
from nx_engine.modules.datasets.runs import RunNotPossibleError
from nx_engine.modules.datasets.service import LeftOutReason
from nx_engine.modules.datasets.support import SupportSettings
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import LINE, PROJECT, chat, cite, fill
from nx_engine.modules.datasets.tests.test_support import JUDGE, verdict

LIMIT = "A branch may approve a claim of up to 5,000 euros."


def draft(world: World, count: int = 6, categories: tuple[str | None, ...] = (None,)) -> str:
    version = world.service.create_draft(project_id=PROJECT, line_id=LINE, name="Sample").id
    world.service.add_rows(
        version,
        [
            chat(f"Question {i}?", f"Answer {i}.", category=categories[i % len(categories)])
            for i in range(count)
        ],
    )
    return version


def start(
    world: World, version: str, method: ReviewMethod = ReviewMethod.RANDOM, size: int = 100
) -> Sample:
    return world.service.reviews.start(version, SampleSettings(method=method, size=size))


def said(
    decision: ReviewDecision, *points: int, comment: str = "", seconds: float = 20
) -> NewDecision:
    return NewDecision(decision=decision, points=list(points), comment=comment, seconds=seconds)


ACCEPT = said(ReviewDecision.ACCEPT)
REJECT = said(ReviewDecision.REJECT, 1)


def accept(world: World, version: str, row_id: str, seconds: float = 20) -> None:
    world.service.reviews.decide(version, row_id, said(ReviewDecision.ACCEPT, seconds=seconds))


def edit(world: World, version: str, row: DatasetRow, answer: str) -> None:
    world.service.reviews.decide(
        version,
        row.row_id,
        said(ReviewDecision.EDIT, 2, comment="The amount was missing."),
        messages=(*row.messages[:-1], Message(role="assistant", content=answer)),
    )


def states(world: World, version: str) -> list[ReviewItemState]:
    sample = world.service.reviews.status(version).sample
    assert sample is not None
    return [item.state for item in sample.items]


def test_each_decision_keeps_rubric_reason_name_and_time(world: World) -> None:
    version = draft(world)
    sample = start(world, version)
    first, second, third = (item.row_id for item in sample.items[:3])
    reviews, trails = world.service.reviews, world.service.trails
    accept(world, version, first)
    reviews.decide(
        version, second, said(ReviewDecision.REJECT, 4, 1, comment=" Rude. ", seconds=31.24)
    )
    edit(world, version, trails.details(version, third).row, "A better answer.")

    found = trails.details(version, second)
    assert found.review is not None
    assert (found.review.decision, found.review.points, found.review.comment) == (
        ReviewDecision.REJECT,
        (PROPOSED[0], PROPOSED[3]),
        "Rude.",
    )
    assert (found.review.decided_by, found.review.seconds) == (world.service.user(), 31.2)
    assert world.service.now() - found.review.decided_at < timedelta(minutes=1)
    assert (found.review.rubric_version, found.review.old_rubric) == (1, False)
    assert (found.left_out, found.row.review) == (LeftOutReason.REJECTED, ReviewState.REJECTED)
    assert world.service.get_version(version).row_count == 5

    # An edit keeps the original beside it, also when the category changes afterwards.
    world.service.edit_row(version, third, category="Claims")
    changed = trails.details(version, third)
    assert changed.original is not None
    assert changed.original.messages[-1].content != "A better answer."
    assert changed.row.messages[-1].content == "A better answer."
    assert (changed.row.review, changed.row.category) == (ReviewState.EDITED, "Claims")
    assert changed.review is not None
    assert changed.review.decision is ReviewDecision.EDIT

    assert states(world, version)[:3] == [
        ReviewItemState.ACCEPTED,
        ReviewItemState.REJECTED,
        ReviewItemState.EDITED,
    ]
    actions = Counter(entry.action for entry in world.audit.entries)
    assert (actions["datasets.review_started"], actions["datasets.row_reviewed"]) == (1, 3)


def test_a_reason_is_needed_and_has_to_fit(world: World) -> None:
    version = draft(world)
    row = world.service.list_rows(version)[0].row
    decide = world.service.reviews.decide
    for wrong in (
        said(ReviewDecision.REJECT),
        said(ReviewDecision.REJECT, comment="  "),
        said(ReviewDecision.REJECT, 5),
        said(ReviewDecision.ACCEPT, 1),
        # An edit needs the new text.
        said(ReviewDecision.EDIT, 1),
    ):
        with pytest.raises(ReasonMissingError):
            decide(version, row.row_id, wrong)
    with pytest.raises(ReasonMissingError, match="same as before"):
        decide(version, row.row_id, said(ReviewDecision.EDIT, 1), messages=row.messages)
    with pytest.raises(ReasonMissingError):
        decide(version, row.row_id, ACCEPT, messages=row.messages)
    assert world.service.list_rows(version)[0].row.review is ReviewState.UNREVIEWED


def test_a_stopped_review_goes_on_at_the_same_place(world: World) -> None:
    version = draft(world, 5)
    sample = start(world, version)
    ids = [item.row_id for item in sample.items]
    accept(world, version, ids[0])
    world.service.reviews.skip(version, sample.id, ids[1])
    # The app was closed, and opens again.
    again = world.service.reviews.status(version).sample
    assert again is not None
    assert (again.id, [item.row_id for item in again.items]) == (sample.id, ids)
    assert [item.state for item in again.items] == [
        ReviewItemState.ACCEPTED,
        ReviewItemState.SKIPPED,
        *[ReviewItemState.OPEN] * 3,
    ]
    # A person can change their mind, and a row that is left out in the table is not asked again.
    world.service.reviews.decide(version, ids[0], REJECT)
    accept(world, version, ids[1])
    world.service.leave_out(version, [ids[2]], LeftOutReason.BY_USER)
    # Another text by hand needs another look.
    accept(world, version, ids[3])
    row = world.service.trails.details(version, ids[3]).row
    world.service.edit_row(
        version, ids[3], messages=(*row.messages[:-1], Message(role="assistant", content="New."))
    )
    assert states(world, version) == [
        ReviewItemState.REJECTED,
        ReviewItemState.ACCEPTED,
        ReviewItemState.GONE,
        ReviewItemState.OPEN,
        ReviewItemState.OPEN,
    ]
    world.service.put_back(version, [ids[0]])
    assert states(world, version)[0] is ReviewItemState.OPEN


def test_a_changed_rubric_marks_earlier_decisions(world: World) -> None:
    version = draft(world)
    reviews = world.service.reviews
    ids = [item.row_id for item in start(world, version).items]
    assert (reviews.rubric(PROJECT, LINE).version, reviews.rubric(PROJECT, LINE).points) == (
        1,
        PROPOSED,
    )
    reviews.decide(version, ids[0], REJECT)
    new = reviews.set_rubric(PROJECT, LINE, ["The answer names the amount.", "It is polite."])
    assert (new.version, new.created_by) == (2, world.service.user())
    # The same points again are no new version.
    assert reviews.set_rubric(PROJECT, LINE, list(new.points)).version == 2
    reviews.decide(version, ids[1], REJECT)

    status = reviews.status(version)
    assert status.sample is not None
    assert (status.old_rubric, status.rubric.version) == (1, 2)
    assert [item.old_rubric for item in status.sample.items[:3]] == [True, False, False]
    old = world.service.trails.details(version, ids[0]).review
    late = world.service.trails.details(version, ids[1]).review
    assert old is not None and late is not None
    assert (old.points, old.rubric_version, old.old_rubric) == ((PROPOSED[0],), 1, True)
    assert (late.points, late.rubric_version) == (("The answer names the amount.",), 2)
    # A dataset without a line has the rubric of its project.
    assert reviews.rubric(PROJECT, None).version == 1

    for wrong in ([], ["a", "a "], ["  "], [str(i) for i in range(10)]):
        with pytest.raises(RubricNotValidError):
            reviews.set_rubric(PROJECT, LINE, wrong)


def test_a_rubric_that_is_written_before_the_first_review(world: World) -> None:
    reviews = world.service.reviews
    assert reviews.set_rubric(PROJECT, LINE, ["It is right."]).version == 2
    version = draft(world)
    reviews.decide(version, world.service.list_rows(version)[0].row.row_id, REJECT)
    assert reviews.status(version).old_rubric == 0


def cited(world: World, *answers: str) -> str:
    (chunk,) = fill(world, [LIMIT], each=1)
    version = world.service.create_draft(project_id=PROJECT, line_id=LINE, name="Cited").id
    world.service.add_rows(
        version,
        [chat(f"Which limit {i}?", a, citations=(cite(chunk),)) for i, a in enumerate(answers)],
    )
    return version


def wait(world: World, version: str) -> None:
    for run in world.service.runs.of_version(version):
        world.service.runs.wait(run.id)


def test_an_edit_is_checked_again_with_the_same_judge(world: World) -> None:
    version = cited(world, "Up to 5,000 euros.", "At most 5,000 euros.")
    world.llm.answer = lambda _: verdict("supported", LIMIT)
    world.service.runs.wait(world.service.support.start(version, JUDGE).id)
    first, second = (e.row for e in world.service.list_rows(version))
    assert first.check is CheckResult.PASSED

    # Kim adds something that the passage does not say. The check rejects the row.
    world.llm.answer = lambda _: verdict("not_supported", reason="Nobody says that.")
    edit(world, version, first, "Up to 5,000 euros, and more on Sundays.")
    wait(world, version)
    details = world.service.trails.details(version, first.row_id)
    assert (details.row.check, details.left_out) == (
        CheckResult.FAILED,
        LeftOutReason.NOT_SUPPORTED,
    )
    assert details.support is not None and details.support.judge is not None
    assert details.support.judge.model_id == JUDGE.model_id
    status = world.service.reviews.status(version)
    assert (status.edited_rejected, status.edited_waiting) == (1, 0)
    # Only the edited row was asked about.
    assert [run.total for run in world.service.runs.of_version(version)] == [1, 2]
    assert world.service.list_rows(version)[1].row.check is CheckResult.PASSED

    # Kim keeps it, and the next check leaves it in.
    world.service.put_back(version, [first.row_id])
    wait(world, version)
    world.service.runs.wait(
        world.service.support.start(version, JUDGE.model_copy(update={"again": True})).id
    )
    kept = world.service.trails.details(version, first.row_id)
    assert (kept.left_out, kept.row.review) == (None, ReviewState.EDITED)
    assert second.row_id == world.service.list_rows(version)[1].row.row_id


def test_edits_during_a_run_are_checked_when_it_ends(world: World) -> None:
    version = cited(world, *(f"Up to 5,000 euros, {i}." for i in range(4)))
    world.service.runs.wait(world.service.support.start(version, SupportSettings()).id)
    rows = [e.row for e in world.service.list_rows(version)]
    checks = world.service.support
    start_run = world.service.runs.start

    # As if another run worked on the version.
    def busy(*_: object) -> None:
        raise RunNotPossibleError("Another run works.", next_step="Wait.")

    world.service.runs.start = busy  # type: ignore[assignment, method-assign]
    edit(world, version, rows[0], "Up to 6,000 euros.")
    edit(world, version, rows[1], "Up to 7,000 euros.")
    # Edited twice, before the first text was checked.
    row = world.service.trails.details(version, rows[1].row_id).row
    edit(world, version, row, "Up to 8,000 euros.")
    assert world.service.reviews.status(version).edited_waiting == 2
    world.service.runs.start = start_run  # type: ignore[method-assign]
    checks.check_waiting(version)
    wait(world, version)
    found = [e.row.check for e in world.service.list_rows(version)[:2]]
    assert found == [CheckResult.FAILED, CheckResult.FAILED]
    assert world.service.reviews.status(version).edited_rejected == 2


def test_the_share_counts_rows_that_were_good_as_written(world: World) -> None:
    version = draft(world, 12, ("Hail", "Storm", None))
    ids = [item.row_id for item in start(world, version, size=9).items]
    reviews = world.service.reviews
    for row_id in ids[:6]:
        accept(world, version, row_id)
    reviews.decide(version, ids[6], REJECT)
    edit(world, version, world.service.trails.details(version, ids[7]).row, "Better.")
    # Accepting the better text does not make the first one good.
    accept(world, version, ids[7])

    whole = reviews.status(version).whole
    assert whole is not None
    assert (whole.accepted, whole.reviewed, whole.rows, whole.needed) == (6, 8, 12, 4)
    assert whole.share == 0.75
    status = reviews.status(version)
    assert sum(share.reviewed for share in status.categories.values()) == 8
    assert {k: s.rows for k, s in status.categories.items()} == {"Hail": 4, "Storm": 4, None: 4}
    assert status.decisions == {ReviewDecision.ACCEPT: 7, ReviewDecision.REJECT: 1}
    assert status.seconds == 20

    # The next random sample takes other rows, and both count together.
    more = start(world, version)
    assert len(more.items) == 3
    assert not {item.row_id for item in more.items} & set(ids)
    accept(world, version, more.items[0].row_id)
    whole = reviews.status(version).whole
    assert whole is not None
    assert (whole.accepted, whole.reviewed) == (7, 9)
    with pytest.raises(NothingToReviewError):
        start(world, version)


def test_a_balanced_sample_has_every_category(world: World) -> None:
    version = draft(world, 30, ("Hail",) * 9 + ("Storm",))
    sample = start(world, version, ReviewMethod.BALANCED, 6)
    categories = [
        world.service.trails.details(version, item.row_id).row.category for item in sample.items
    ]
    assert Counter(categories) == {"Hail": 3, "Storm": 3}
    # A person who stops after two rows has seen both.
    assert set(categories[:2]) == {"Hail", "Storm"}
    for item, category in zip(sample.items, categories, strict=True):
        if category == "Hail":
            accept(world, version, item.row_id)
        else:
            world.service.reviews.decide(version, item.row_id, REJECT)
    status = world.service.reviews.status(version)
    assert status.whole is not None
    # 27 of the 30 rows are about hail.
    assert status.whole.share == pytest.approx(0.9)
    assert status.categories["Storm"].share == 0
    assert status.categories["Storm"].needed == 0


def test_doubtful_rows_come_first_and_say_nothing_about_the_whole(world: World) -> None:
    version = cited(world, "Up to 5,000 euros.", "Up to 9,000 euros.", "At most 5,000 euros.")
    world.llm.answer = lambda r: verdict(
        "unclear" if "At most" in r.messages[-1].content else "supported", LIMIT
    )
    world.service.runs.wait(world.service.support.start(version, JUDGE).id)
    sample = start(world, version, ReviewMethod.DOUBTFUL)
    found = [world.service.trails.details(version, i.row_id).row.check for i in sample.items]
    assert found == [CheckResult.REVIEW, CheckResult.UNSURE, CheckResult.PASSED]
    for item in sample.items:
        accept(world, version, item.row_id)
    status = world.service.reviews.status(version)
    assert (status.whole, status.decisions) == (None, {ReviewDecision.ACCEPT: 3})
    # A random sample knows these decisions already.
    assert {i.state for i in start(world, version).items} == {ReviewItemState.ACCEPTED}
    whole = world.service.reviews.status(version).whole
    assert whole is not None
    assert (whole.share, whole.needed) == (1.0, 0)


def test_quick_acceptance_of_everything_gives_a_quiet_hint(world: World) -> None:
    version = draft(world, 25)
    ids = [item.row_id for item in start(world, version).items]
    for row_id in ids[:9]:
        assert (
            world.service.reviews.decide(version, row_id, said(ReviewDecision.ACCEPT, seconds=1.2))
            is None
        )
    hint = world.service.reviews.decide(version, ids[9], said(ReviewDecision.ACCEPT, seconds=9))
    assert hint is not None
    assert (hint.rows, hint.seconds) == (10, 1.2)
    # It is only a hint: the decisions count, and the time is stored.
    details = world.service.trails.details(version, ids[0]).review
    assert details is not None and details.seconds == 1.2
    assert world.service.reviews.status(version).hint == hint
    assert world.service.reviews.decide(version, ids[10], REJECT) is None
    assert world.service.reviews.status(version).hint is None


def test_a_new_draft_keeps_the_decisions(world: World) -> None:
    version = draft(world, 4)
    for item in start(world, version).items[:3]:
        accept(world, version, item.row_id)
    row_id = world.service.list_rows(version)[0].row.row_id
    world.service.freeze(version)
    reviews = world.service.reviews
    for change in (
        lambda: start(world, version),
        lambda: reviews.decide(version, row_id, REJECT),
    ):
        with pytest.raises(VersionFrozenError):
            change()
    frozen = reviews.status(version)
    assert frozen.whole is not None and frozen.whole.accepted == 3

    child = world.service.create_draft(project_id=PROJECT, parent_version_id=version).id
    assert reviews.status(child).sample is None
    states_now = Counter(item.state for item in start(world, child).items)
    assert states_now == {ReviewItemState.ACCEPTED: 3, ReviewItemState.OPEN: 1}
    world.service.delete_version(child)
    assert reviews.status(version).decisions == {ReviewDecision.ACCEPT: 3}


def test_blind_test_cases_are_never_shown(world: World) -> None:
    version = draft(world, 3)
    world.evaluation.hidden_rows = {world.service.list_rows(version)[1].row.row_id}
    sample = start(world, version)
    assert len(sample.items) == 2
    assert not world.evaluation.hidden_rows & {item.row_id for item in sample.items}


def test_the_split_stays_when_rows_are_rejected(world: World) -> None:
    version = draft(world, 10)
    world.service.splits.split(version)
    before = {e.row.row_id: e.row.split for e in world.service.list_rows(version)}
    test_row = next(row for row, side in before.items() if side is Split.TEST)
    world.service.reviews.decide(version, test_row, REJECT)
    world.service.wait_for_checks()
    assert world.service.overlaps.status(version).out_of_date is False


def test_the_routes(client: TestClient) -> None:
    base = "/api/v1/datasets"
    version = client.post(f"{base}/versions", json={"project_id": PROJECT, "name": "S"}).json()
    path = f"{base}/versions/{version['id']}"
    for i in range(3):
        messages = [
            {"role": "user", "content": f"Question {i}?"},
            {"role": "assistant", "content": f"Answer {i}."},
        ]
        assert client.post(f"{path}/rows", json={"messages": messages}).status_code == 201
    rubric = {"project_id": PROJECT, "points": ["It is right.", "It is short."]}
    assert client.put(f"{base}/rubric", json=rubric).json()["version"] == 2
    found = client.get(f"{base}/rubric", params={"project_id": PROJECT}).json()
    assert found["points"] == rubric["points"]
    sample = client.post(f"{path}/review/samples", json={"method": "random", "size": 3})
    assert sample.status_code == 201, sample.text
    rows = [item["row_id"] for item in sample.json()["items"]]
    skipped = client.put(f"{path}/review/samples/{sample.json()['id']}/skipped/{rows[2]}")
    assert skipped.status_code == 204
    body = {"decision": "accept", "seconds": 12.5}
    answer = client.put(f"{path}/review/rows/{rows[0]}", json=body)
    assert (answer.status_code, answer.json()) == (200, {"hint": None})
    body = {
        "decision": "edit",
        "points": [2],
        "seconds": 40,
        "messages": [
            {"role": "user", "content": "Question?"},
            {"role": "assistant", "content": "Shorter."},
        ],
    }
    assert client.put(f"{path}/review/rows/{rows[1]}", json=body).status_code == 200
    details = client.get(f"{path}/rows/{rows[1]}").json()
    assert details["review"]["points"] == ["It is short."]
    assert details["original"]["messages"][1]["content"].startswith("Answer")
    review = client.get(f"{path}/review").json()
    assert [item["state"] for item in review["sample"]["items"]] == [
        "accepted",
        "edited",
        "skipped",
    ]
    assert (review["whole"]["accepted"], review["whole"]["reviewed"]) == (1, 2)
    assert (review["whole"]["needed"], review["categories"][0]["category"]) == (1, None)
