"""Copies and answers that contradict each other (DAT-6), with a real database."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.datasets import (
    DatasetRow,
    NewRow,
    ReviewState,
    RowOrigin,
    VersionFrozenError,
    VersionNotReadyError,
)
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.contracts.sources import Document, DocumentState
from nx_engine.fakes.catalogue import LOCKED_TEACHER_ID, OPEN_STUDENT_ID
from nx_engine.fakes.sources import Line
from nx_engine.modules.datasets import alike
from nx_engine.modules.datasets.alike import Relation, by_rules
from nx_engine.modules.datasets.comparing import CompareSettings, NothingToCompareError
from nx_engine.modules.datasets.copies import (
    AnswerChoice,
    Choice,
    DecisionNotPossibleError,
    GroupGoneError,
    GroupKind,
    MergeOne,
    RowGroup,
    Ruling,
    RulingState,
    answer_of,
    question_of,
)
from nx_engine.modules.datasets.review import NewDecision, ReviewDecision
from nx_engine.modules.datasets.runs import Run, RunState
from nx_engine.modules.datasets.service import LeftOutReason, ModelNotAllowedError, RowFilter
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import LINE, PROJECT, chat, passage
from sqlalchemy import event, text

SAMPLE = json.loads(
    (Path(__file__).parents[5] / "fixtures/datasets/copies.json").read_text(encoding="utf-8")
)
ROWS = {row["id"]: row for row in SAMPLE["rows"]}
JUDGE = CompareSettings(model_id=OPEN_STUDENT_ID)


class Sample:
    """A draft with rows of the fixture, and the names of its rows."""

    def __init__(self, world: World, ids: Sequence[str] = tuple(ROWS)) -> None:
        self.world, self.service, self.copies = world, world.service, world.service.copies
        self.documents: dict[str, Document] = {
            key: world.sources.add(d["name"], [Line(d["text"])], project_id=PROJECT)
            for key, d in SAMPLE["documents"].items()
        }
        world.service.runs.waits = (0.0,)
        self.names: dict[str, str] = {}
        self.version = self.new_draft()
        self.add(*ids)

    def new_draft(self, name: str = "SAMPLE") -> str:
        return self.service.create_draft(project_id=PROJECT, line_id=LINE, name=name).id

    def change(self, document: str) -> None:
        """The document gets a new version."""
        old = self.documents[document]
        self.documents[document] = self.world.sources.add(
            old.name, [Line("It says something new.")], project_id=PROJECT, document_id=old.id
        )

    def row(self, question: str, answer: str, *documents: str, **changes: Any) -> NewRow:
        citations = []
        for key in documents:
            document = self.documents[key]
            citations.append(
                passage(key, "text").__class__(
                    chunk_id=f"chunk-{key}",
                    chunk_digest=passage(key, str(document.version)).chunk_digest,
                    document_id=document.id,
                    document_name=document.name,
                    document_version=str(document.version),
                    document_digest=document.digest or "",
                    folder="Rules",
                    page=1,
                    heading="Travel",
                )
            )
        return chat(question, answer, citations=tuple(citations), **changes)

    def add(self, *ids: str, version: str | None = None) -> None:
        for key in ids:
            it = ROWS[key]
            self.put(key, self.row(it["question"], it["answer"], it["document"]), version=version)

    def put(self, name: str, row: NewRow, *, version: str | None = None) -> None:
        """Add one row, and remember which one it is."""
        version = version or self.version
        before = {e.row.row_id for e in self.service.list_rows(version, limit=500)}
        self.service.add_rows(version, [row])
        for entry in self.service.list_rows(version, limit=500):
            if entry.row.row_id not in before:
                self.names[entry.row.row_id] = name

    def id_of(self, name: str) -> str:
        return next(row_id for row_id, it in self.names.items() if it == name)

    def groups(self, *kinds: GroupKind, version: str | None = None) -> list[RowGroup]:
        version = version or self.version
        self.copies.check(version)
        return self.copies.groups(version, kinds or tuple(GroupKind), limit=500)

    def shown(self, *kinds: GroupKind) -> list[list[list[str]]]:
        return [self.answers(g) for g in self.groups(*kinds)]

    def answers(self, group: RowGroup) -> list[list[str]]:
        return [[self.names[r.row.row_id] for r in a.rows] for a in group.answers]

    def about(self, name: str, version: str | None = None) -> RowGroup:
        """The contradiction that this row is part of."""
        kinds = (GroupKind.CONTRADICTION, GroupKind.UNCLEAR)
        found = [
            g
            for g in self.groups(*kinds, version=version)
            if any(r.row.row_id == self.id_of(name) for a in g.answers for r in a.rows)
        ]
        assert len(found) == 1, name
        return found[0]

    def decide(
        self, group: RowGroup, *keep: str, version: str | None = None, **more: Any
    ) -> Ruling:
        """Keep the answers with these rows. A dict says the condition of each one."""
        conditions: dict[str, str] = more.pop("conditions", {})
        answers = []
        for answer in group.answers:
            here = [self.names[r.row.row_id] for r in answer.rows]
            answers.append(
                AnswerChoice(
                    answer=answer.number,
                    keep=any(k in here for k in (*keep, *conditions)),
                    condition=next((c for k, c in conditions.items() if k in here), None),
                )
            )
        return self.copies.decide(
            version or self.version, group.name, Choice(answers=tuple(answers), **more)
        )

    def out(self, version: str | None = None) -> dict[str, LeftOutReason]:
        found = self.service.list_rows(version or self.version, RowFilter(left_out=True), limit=500)
        return {self.names[e.row.row_id]: e.left_out for e in found if e.left_out is not None}

    def texts(self, version: str | None = None) -> dict[str, str]:
        rows = self.service.iter_rows(version or self.version)
        return {self.names[row.row_id]: question_of(row) for row in rows}

    def codes(self) -> set[str]:
        return {b.code for b in self.service.blockers_of(self.version)}


def judge(sample: Sample) -> Callable[[GenerateRequest], str]:
    """A judge that says what the fixture says."""
    said = {frozenset(it["rows"]): it["relation"] for it in SAMPLE["judge"]}

    def answer(request: GenerateRequest) -> str:
        shown = request.messages[-1].content or ""
        ids = [key for key, row in ROWS.items() if f"\n{row['answer']}\n" in shown]
        relation = said.get(frozenset(ids), "other_question")
        return json.dumps({"reason": f"Said about {' and '.join(ids)}.", "relation": relation})

    return answer


def compare(sample: Sample, settings: CompareSettings = JUDGE) -> Run:
    run = sample.service.comparing.start(sample.version, settings)
    done = sample.service.runs.wait(run.id)
    assert done.state is RunState.SUCCEEDED, done.reason
    return done


# Which rows belong together


def test_the_planted_copies_and_contradictions_are_found(world: World) -> None:
    sample = Sample(world)
    assert sample.shown(GroupKind.COPIES) == SAMPLE_COPIES
    assert sample.shown(GroupKind.CONTRADICTION) == SAMPLE["contradictions"]
    assert sample.shown(GroupKind.UNCLEAR) == SAMPLE["to_compare"]
    status = sample.copies.status(sample.version)
    assert (status.copies, status.spare_rows, status.merged) == (1, 2, 0)
    assert (status.contradictions, status.unclear, status.decisions) == (3, 2, 0)
    assert (status.rows_checked, status.complete, status.out_of_date) == (len(ROWS), True, False)


SAMPLE_COPIES = [[ids] for ids in SAMPLE["copies"]]


@pytest.mark.parametrize(
    ("first", "second", "relation"),
    [
        ("Up to 5,000 euros.", "up to 5,000 euros", Relation.SAME),
        ("Up to 5,000 euros.", "Up to 3,000 euros.", Relation.CONTRADICTION),
        # One number more can also be a detail.
        ("Up to 5,000 euros.", "Up to 5,000 euros, within 7 days.", Relation.UNCLEAR),
        ("On 1 March 2025.", "On 1 April 2025.", Relation.CONTRADICTION),
        ("On 1 March 2025.", "On 2025-03-01.", Relation.UNCLEAR),
        ("Yes, it is.", "No.", Relation.CONTRADICTION),
        ("Ja, das geht.", "Nein, nie.", Relation.CONTRADICTION),
        ("Yes.", "Yes, always.", Relation.UNCLEAR),
        ("The branch.", "The regional office.", Relation.UNCLEAR),
    ],
)
def test_what_the_rules_can_say(first: str, second: str, relation: Relation) -> None:
    assert by_rules(first, second)[0] is relation
    assert by_rules(second, first)[0] is relation


def test_questions_in_other_words_are_only_offered_to_a_judge() -> None:
    questions = [
        "How much may a hotel cost per night?",
        "Per night, how much may one hotel cost at most?",
        "Who approves a business trip?",
        "What was the hotel limit in 2024?",
        "What was the hotel limit in 2025?",
    ]
    assert [(a, b) for a, b, _ in alike.close_questions(questions)] == [(0, 1)]


def test_rows_that_take_no_part(world: World) -> None:
    sample = Sample(world, ["hotel-1"])
    it = ROWS["hotel-4"]
    messages = chat(it["question"], it["answer"]).messages
    earlier = chat("Hello?", "Good morning.").messages
    sample.put("long", chat(messages=(*earlier, *messages)))
    # Another instruction before the question makes it another question.
    system = messages[0].__class__(role="system", content="Answer for the company in Austria.")
    sample.put("instructed", chat(messages=(system, *messages)))
    assert not sample.groups()
    # The text of a blind test case is shown nowhere.
    sample.put("blind", chat(it["question"], it["answer"]))
    assert sample.shown() == [[["hotel-1"], ["blind"]]]
    world.evaluation.hidden_rows = {sample.id_of("blind")}
    sample.service.edit_row(sample.version, sample.id_of("hotel-1"), category="Travel")
    assert not sample.groups()


def test_the_marks_are_made_in_one_walk_through_the_rows(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A version can have millions of rows (NFR-8), so a batch does not look at those before it."""
    monkeypatch.setattr("nx_engine.modules.datasets.store.BATCH", 2)
    walk: list[int] = []

    def note(_c: Any, _u: Any, statement: str, given: Any, *_: Any) -> None:
        if "LEFT OUTER JOIN datasets_answer_mark" in statement:
            assert "ORDER BY datasets_member.position" in statement
            walk.append(list(given.values() if isinstance(given, dict) else given)[1])

    event.listen(world.engine, "before_cursor_execute", note)
    draft = world.service.create_draft(project_id=PROJECT, name="SAMPLE")
    names = ("water-1", "hotel-1", "hotel-2", "hotel-4", "hotel-3")
    rows = [chat(ROWS[name]["question"], ROWS[name]["answer"]) for name in names]
    world.service.add_rows(draft.id, rows)
    world.service.copies.check(draft.id)
    assert walk == [-1, 1, 3, 4]
    with world.session() as session:
        assert session.scalar(text("SELECT count(*) FROM datasets_answer_mark")) == 5


# Copies


def test_merge_keeps_the_best_row(world: World) -> None:
    sample = Sample(world, ["hotel-1", "hotel-2", "hotel-3", "water-1"])
    (group,) = sample.groups(GroupKind.COPIES)
    # Nothing speaks for one of them, so the first one stays.
    assert group.suggested == sample.id_of("hotel-1")
    sample.service.reviews.decide(
        sample.version,
        sample.id_of("hotel-3"),
        NewDecision(decision=ReviewDecision.ACCEPT, seconds=1),
    )
    (group,) = sample.groups(GroupKind.COPIES)
    assert group.suggested == sample.id_of("hotel-3")
    assert sample.copies.merge(sample.version) == 2
    assert sample.out() == {"hotel-1": LeftOutReason.COPY, "hotel-2": LeftOutReason.COPY}
    (group,) = sample.groups(GroupKind.COPIES)
    assert group.merged
    assert sample.service.get_version(sample.version).row_count == 2
    assert sample.copies.merge(sample.version) == 0
    # A person can choose another one, and take it all back.
    name = group.name
    sample.copies.merge(sample.version, [MergeOne(name=name, keep=sample.id_of("hotel-2"))])
    assert set(sample.out()) == {"hotel-1", "hotel-3"}
    assert sample.copies.unmerge(sample.version, [name]) == 2
    assert not sample.out()
    with pytest.raises(DecisionNotPossibleError):
        sample.copies.merge(sample.version, [MergeOne(name=name, keep=sample.id_of("water-1"))])


def test_copies_do_not_stop_a_freeze(world: World) -> None:
    sample = Sample(world, ["hotel-1", "hotel-2"])
    assert sample.groups(GroupKind.COPIES)
    assert world.freeze(sample.version).row_count == 2


# Contradictions


def test_one_decision_holds_for_every_row_with_these_answers(world: World) -> None:
    sample = Sample(world)
    group = sample.about("hotel-1")
    ruling = sample.decide(group, "hotel-1", comment="The travel policy is the later one.")
    assert ruling.state is RulingState.ACTIVE
    assert ruling.comment == "The travel policy is the later one."
    assert [a.keep for a in ruling.answers] == [True, False, False]
    wrong = LeftOutReason.CONTRADICTS
    assert sample.out() == {"hotel-4": wrong, "hotel-5": wrong}
    # Later rows: one with the same wrong answer from nowhere, one in other words from the same
    # version of the wrong document, one more of the right answer.
    question = ROWS["hotel-1"]["question"]
    sample.put("same words", sample.row(question, ROWS["hotel-5"]["answer"]))
    sample.put("same source", sample.row(question, "Not more than 120 euros.", "assistants"))
    sample.put("right", sample.row(question, ROWS["hotel-1"]["answer"], "travel"))
    assert set(sample.out()) == {"hotel-4", "hotel-5", "same words", "same source"}
    names = [name for some in sample.shown(GroupKind.CONTRADICTION) for a in some for name in a]
    assert not any(name.startswith("hotel") for name in names)
    # A new document that says something else is a new contradiction.
    sample.put("new", sample.row(question, "Up to 200 euros a night.", "handbook"))
    assert sample.answers(sample.about("new")) == [
        ["hotel-1", "hotel-2", "hotel-3", "right"],
        ["new"],
    ]
    (action,) = [e for e in world.audit.entries if e.action == "datasets.contradiction_decided"]
    assert "120" not in json.dumps(dict(action.details))


def test_a_decision_also_holds_in_the_next_draft_of_the_line(world: World) -> None:
    sample = Sample(world, ["hotel-1", "hotel-4"])
    sample.decide(sample.about("hotel-1"), "hotel-1")
    other = sample.new_draft("Another one")
    sample.add("hotel-1", "hotel-4", version=other)
    assert set(sample.out(other).values()) == {LeftOutReason.CONTRADICTS}
    assert len(sample.out(other)) == 1
    assert not sample.groups(GroupKind.CONTRADICTION, version=other)


def test_no_open_contradiction_enters_a_frozen_version(world: World) -> None:
    sample = Sample(world, ["hotel-1", "hotel-4", "approve-1", "approve-2"])
    sample.groups()
    assert {"datasets.open_contradictions", "datasets.answers_differ"} <= sample.codes()
    with pytest.raises(VersionNotReadyError) as error:
        world.freeze(sample.version)
    assert "1 question has answers that contradict each other." in error.value.detail
    sample.decide(sample.about("hotel-1"), "hotel-1")
    with pytest.raises(VersionNotReadyError, match="nobody has compared them"):
        world.freeze(sample.version)
    sample.decide(sample.about("approve-1"), "approve-2")
    frozen = world.freeze(sample.version)
    assert frozen.row_count == 2
    kept = {answer_of(row) for row in sample.service.iter_rows(frozen.id)}
    assert kept == {ROWS["hotel-1"]["answer"], ROWS["approve-2"]["answer"]}


def test_a_freeze_looks_again_by_itself(world: World) -> None:
    """Also when nobody opened the list, and when rows came after the last look."""
    sample = Sample(world, ["hotel-1"])
    sample.groups()
    it = ROWS["hotel-4"]
    with sample.service.session() as session:
        version, _ = sample.service.find_draft(session, sample.version)
        sample.service.append(session, version.key, [chat(it["question"], it["answer"])])
    with pytest.raises(VersionNotReadyError, match="contradict each other"):
        world.freeze(sample.version)


def test_undo_until_the_version_is_frozen(world: World) -> None:
    sample = Sample(world, ["hotel-1", "hotel-4"])
    ruling = sample.decide(sample.about("hotel-1"), "hotel-1")
    sample.copies.undo(sample.version, ruling.id)
    assert not sample.out()
    assert sample.answers(sample.about("hotel-1")) == [["hotel-1"], ["hotel-4"]]
    with pytest.raises(DecisionNotPossibleError, match="A person took it back"):
        sample.copies.undo(sample.version, ruling.id)
    again = sample.decide(sample.about("hotel-1"), "hotel-4")
    assert set(sample.out()) == {"hotel-1"}
    frozen = world.freeze(sample.version)
    with pytest.raises(VersionFrozenError):
        sample.copies.undo(frozen.id, again.id)
    # The frozen version shows what was decided, and the next draft can take it back.
    assert [it.id for it in sample.copies.rulings(frozen.id)] == [again.id]
    draft = sample.service.create_draft(
        project_id=PROJECT, line_id=LINE, name="SAMPLE", parent_version_id=frozen.id
    ).id
    sample.copies.undo(draft, again.id)
    assert not sample.out(draft)
    assert sample.out(frozen.id)
    assert [it.state for it in sample.copies.rulings(frozen.id)] == [RulingState.UNDONE]


def test_two_answers_are_right_under_different_conditions(world: World) -> None:
    sample = Sample(world, ["holiday-1", "holiday-2", "holiday-3"])
    group = sample.about("holiday-1")
    with pytest.raises(DecisionNotPossibleError) as error:
        sample.decide(group, "holiday-1", "holiday-2")
    assert "in Bavaria" in error.value.next_step
    sample.decide(group, conditions={"holiday-1": "in Bavaria", "holiday-2": " (in  Hamburg) "})
    question = ROWS["holiday-1"]["question"]
    assert sample.texts() == {
        "holiday-1": f"{question} (in Bavaria)",
        "holiday-2": f"{question} (in Hamburg)",
    }
    assert set(sample.out()) == {"holiday-3"}
    assert not sample.groups(GroupKind.CONTRADICTION, GroupKind.UNCLEAR)
    # A later row from the same source version gets the condition too, and only once.
    sample.put("later", sample.row(question, "It is 30 days.", "holiday"))
    sample.service.after_change(sample.version)
    assert sample.texts()["later"] == f"{question} (in Bavaria)"
    # Undo takes the conditions away again.
    ruling = sample.copies.rulings(sample.version)[0]
    sample.copies.undo(sample.version, ruling.id)
    assert set(sample.texts().values()) == {question}
    assert not sample.out()


def test_three_answers_are_shown_together(world: World) -> None:
    sample = Sample(world, ["holiday-1", "holiday-2", "holiday-3"])
    group = sample.about("holiday-1")
    assert [answer_of(a.rows[0].row) for a in group.answers] == [
        "30 days a year.",
        "28 days a year.",
        "26 days a year.",
    ]
    names = [a.rows[0].row.citations[0].document_name for a in group.answers]
    assert names == [
        SAMPLE["documents"][d]["name"] for d in ("holiday", "holiday-north", "handbook")
    ]
    with pytest.raises(DecisionNotPossibleError, match="each answer once"):
        sample.copies.decide(
            sample.version,
            group.name,
            Choice(answers=(AnswerChoice(answer=1, keep=True), AnswerChoice(answer=2, keep=False))),
        )
    sample.decide(group, "holiday-3")
    assert set(sample.out()) == {"holiday-1", "holiday-2"}


@pytest.mark.parametrize("conditions", [False, True])
def test_a_changed_source_opens_the_group_again(world: World, conditions: bool) -> None:
    sample = Sample(world, ["hotel-1", "hotel-4"])
    group = sample.about("hotel-1")
    if conditions:
        ruling = sample.decide(group, conditions={"hotel-1": "managers", "hotel-4": "assistants"})
    else:
        ruling = sample.decide(group, "hotel-1")
    assert not sample.groups(GroupKind.CONTRADICTION)
    sample.change("assistants")
    assert sample.copies.status(sample.version).out_of_date
    with pytest.raises(VersionNotReadyError, match="contradict each other"):
        world.freeze(sample.version)
    assert sample.answers(sample.about("hotel-1")) == [["hotel-1"], ["hotel-4"]]
    assert not sample.out()
    assert set(sample.texts().values()) == {ROWS["hotel-1"]["question"]}
    with world.service.reading() as session:
        state, ended = session.execute(
            text("SELECT state, ended FROM datasets_ruling WHERE id = :id"), {"id": ruling.id}
        ).one()
    assert state == "outdated"
    assert ended == "“SAMPLE guide for assistants.pdf” has a new version since this decision."


def test_a_badly_read_document_goes_back(world: World) -> None:
    sample = Sample(world, ["hotel-1", "hotel-4"])
    group = sample.about("hotel-1")
    with pytest.raises(DecisionNotPossibleError, match="No answer is left out"):
        sample.decide(group, conditions={"hotel-1": "a", "hotel-4": "b"}, send_back=True)
    comment = "The 4 was read as a 2. " * 20
    ruling = sample.decide(group, "hotel-1", send_back=True, comment=comment)
    assert ruling.sent_back
    document = world.sources.get_document(sample.documents["assistants"].id)
    assert document.state is DocumentState.NEEDS_REVIEW
    assert "The 4 was read as a 2." in str(document.state_reason)
    # After the text was corrected the document has a new version, and the group opens again.
    sample.change("assistants")
    assert sample.about("hotel-1")


def test_a_document_that_is_not_in_use_cannot_be_sent_back(world: World) -> None:
    sample = Sample(world, ["hotel-1", "hotel-4"])
    group = sample.about("hotel-1")
    world.sources.set_state(sample.documents["assistants"].id, DocumentState.EXCLUDED, "Sample")
    with pytest.raises(DecisionNotPossibleError, match="no text that is in use") as refused:
        sample.decide(group, "hotel-1", send_back=True)
    assert refused.value.next_step
    assert not sample.out()


def test_a_dismissed_contradiction_does_not_come_back(world: World) -> None:
    sample = Sample(world, ["hotel-1", "hotel-4", "approve-1", "approve-2"])
    names = [g.name for g in sample.groups(GroupKind.CONTRADICTION, GroupKind.UNCLEAR)]
    assert sample.copies.dismiss(sample.version, names, "Both are right.") == 2
    assert not sample.groups()
    assert not sample.out()
    rulings = sample.copies.rulings(sample.version)
    assert [(r.dismissed, r.comment) for r in rulings] == [(True, "Both are right.")] * 2
    # Not with later rows from the same sources, not after an edit, and not in the next draft.
    question = ROWS["hotel-1"]["question"]
    sample.put("again", sample.row(question, ROWS["hotel-4"]["answer"], "assistants"))
    sample.service.edit_row(sample.version, sample.id_of("hotel-1"), category="Travel")
    assert not sample.groups(GroupKind.CONTRADICTION, GroupKind.UNCLEAR)
    frozen = world.freeze(sample.version)
    draft = sample.service.create_draft(
        project_id=PROJECT, line_id=LINE, name="SAMPLE", parent_version_id=frozen.id
    ).id
    assert not sample.groups(GroupKind.CONTRADICTION, GroupKind.UNCLEAR, version=draft)
    # A dismissal can be taken back like every decision.
    sample.copies.undo(draft, next(r.id for r in rulings if len(r.answers[0].rows)))
    assert sample.groups(GroupKind.CONTRADICTION, GroupKind.UNCLEAR, version=draft)


def test_all_that_nobody_compared_can_be_dismissed_at_once(world: World) -> None:
    sample = Sample(world)
    sample.groups()
    assert sample.copies.dismiss(sample.version, comment="I read them all.") == 2
    assert not sample.groups(GroupKind.UNCLEAR)
    # What a rule found is still open.
    assert len(sample.groups(GroupKind.CONTRADICTION)) == 3


def test_a_row_that_a_person_puts_back(world: World) -> None:
    sample = Sample(world, ["hotel-1", "hotel-4"])
    first = sample.decide(sample.about("hotel-1"), "hotel-1")
    sample.service.put_back(sample.version, [sample.id_of("hotel-4")])
    assert not sample.out()
    # So the question is open again, and a later decision counts more than putting it back.
    group = sample.about("hotel-1")
    sample.decide(group, "hotel-1")
    assert set(sample.out()) == {"hotel-4"}
    with world.service.reading() as session:
        found = session.execute(text("SELECT id, state FROM datasets_ruling"))
        states: dict[str, str] = {row.id: row.state for row in found}
    assert states[first.id] == "replaced"
    assert sorted(states.values()) == ["active", "replaced"]


def test_a_group_that_changed_in_the_meantime(world: World) -> None:
    sample = Sample(world, ["hotel-1", "hotel-4"])
    group = sample.about("hotel-1")
    sample.service.leave_out(sample.version, [sample.id_of("hotel-4")], LeftOutReason.BY_USER)
    with pytest.raises(GroupGoneError):
        sample.decide(group, "hotel-1")


# The note for the owner of the documents


def test_the_note_names_both_answers_and_both_sources(world: World) -> None:
    sample = Sample(world, ["hotel-1", "hotel-4", "holiday-1", "holiday-2"])
    ruling = sample.decide(sample.about("holiday-1"), "holiday-2", comment="Hamburg counts.")
    note = sample.copies.note(sample.version, [sample.about("hotel-1").name], [ruling.id])
    for part in (
        "## How much may a hotel cost per night?",
        "One answer says 140, the other one says 120.",
        "> A hotel may cost up to 140 euros a night.",
        "> Up to 120 euros a night.",
        "- Rules/SAMPLE travel policy.pdf, version 1, page 1, Travel",
        "- Rules/SAMPLE guide for assistants.pdf, version 1, page 1, Travel",
        "Hamburg counts.",
        "This answer was left out.",
        "This answer stays.",
        "Decided by",
    ):
        assert part in note
    assert sample.copies.note(sample.version) == note
    with pytest.raises(GroupGoneError):
        sample.copies.note(sample.version, [])


def test_the_note_never_shows_a_blind_test_case(world: World) -> None:
    sample = Sample(world, ["hotel-1", "hotel-4"])
    name = sample.about("hotel-1").name
    world.evaluation.hidden_rows = {sample.id_of("hotel-4")}
    note = sample.copies.note(sample.version, [name])
    assert "140" in note
    assert "120" not in note


# The judge


def test_a_judge_compares_what_the_rules_cannot(world: World) -> None:
    sample = Sample(world)
    waiting = sample.service.comparing.to_compare(sample.version)
    # hotel: 3, class: 1, holiday: 3, approve: 1, claim: 3
    assert waiting.in_groups == 11
    assert waiting.alike >= 1
    assert waiting.complete
    world.llm.answer = judge(sample)
    done = compare(sample)
    assert done.failed == 0
    assert len(world.llm.calls) == waiting.in_groups + waiting.alike
    assert not sample.groups(GroupKind.UNCLEAR)
    found = [
        sorted(name for a in some for name in a) for some in sample.shown(GroupKind.CONTRADICTION)
    ]
    # The judge found the question in other words, and the two offices.
    assert ["approve-1", "approve-2"] in found
    assert ["hotel-1", "hotel-2", "hotel-3", "hotel-4", "hotel-5", "other-words-1"] in found
    copies = sorted(sorted(a[0]) for a in sample.shown(GroupKind.COPIES))
    assert copies == [
        ["claim-2", "claim-3"],
        ["hotel-1", "hotel-2", "hotel-3"],
        ["hotel-4", "hotel-5", "other-words-1"],
    ]
    # Nothing is asked twice.
    with pytest.raises(NothingToCompareError):
        sample.service.comparing.start(sample.version, JUDGE)
    # Another version of the line knows it already.
    other = sample.new_draft("Another one")
    sample.add("approve-1", "approve-2", version=other)
    (group,) = sample.groups(GroupKind.CONTRADICTION, version=other)
    assert group.reason == "Said about approve-1 and approve-2."


def test_a_false_alarm_of_the_rules_ends_with_the_judge(world: World) -> None:
    sample = Sample(world, ["class-1", "class-2"])
    assert sample.groups(GroupKind.CONTRADICTION)
    world.llm.answer = lambda _: json.dumps(
        {"reason": "They are about different trains.", "relation": "other_question"}
    )
    compare(sample)
    assert not sample.groups()


def test_a_judge_that_gives_no_answer_changes_nothing(world: World) -> None:
    sample = Sample(world, ["approve-1", "approve-2"])
    world.llm.answer = lambda _: "I am not sure."
    done = compare(sample)
    assert done.failed == 1
    assert sample.groups(GroupKind.UNCLEAR)
    assert sample.service.comparing.to_compare(sample.version).in_groups == 1


def test_a_judge_needs_a_licence(world: World) -> None:
    sample = Sample(world, ["approve-1", "approve-2"])
    with pytest.raises(ModelNotAllowedError):
        sample.service.comparing.start(sample.version, CompareSettings(model_id=LOCKED_TEACHER_ID))
    assert not world.llm.calls


# Large groups, and what is deleted


def test_many_copies_and_many_answers(world: World) -> None:
    sample = Sample(world, [])
    question = ROWS["hotel-1"]["question"]
    rows = [chat(question, "Up to 140 euros.") for _ in range(300)]
    rows += [chat(question, f"Up to {200 + i} euros.") for i in range(alike.MOST_ANSWERS + 5)]
    sample.service.add_rows(sample.version, rows)
    status = sample.copies.check(sample.version)
    assert (status.copies, status.spare_rows, status.contradictions) == (1, 299, 1)
    assert not status.complete
    assert sample.copies.merge(sample.version) == 299
    assert sample.service.get_version(sample.version).row_count == alike.MOST_ANSWERS + 6


def test_nothing_is_left_after_a_deletion(world: World) -> None:
    sample = Sample(world, ["hotel-1", "hotel-2", "hotel-4", "approve-1", "approve-2"])
    world.llm.answer = judge(sample)
    compare(sample)
    sample.decide(sample.about("hotel-1"), "hotel-1")
    sample.service.delete_version(sample.version)
    tables = ("group", "group_row", "group_check", "ruled", "answer_mark")
    with world.service.reading() as session:
        for table in tables:
            assert session.scalar(text(f"SELECT count(*) FROM datasets_{table}")) == 0, table
    # The decision belongs to the line, so it stays until the line goes away.
    with world.service.session() as session:
        assert session.scalar(text("SELECT count(*) FROM datasets_ruling")) == 1
        sample.copies.forget_scope(session, LINE)
        for table in ("ruling", "ruling_answer", "compared"):
            assert session.scalar(text(f"SELECT count(*) FROM datasets_{table}")) == 0, table


def suggested(*rows: DatasetRow) -> int:
    from nx_engine.modules.datasets.copies import suggest

    return suggest(rows).position


def test_what_makes_a_copy_worth_keeping(world: World) -> None:
    sample = Sample(world, [])
    question, answer = "How long?", "Ten days."
    sample.service.add_rows(
        sample.version,
        [
            chat(question, answer, synthetic=True, citations=(passage("A", "1"),)),
            chat(question, answer),
            chat(question, answer, origin=RowOrigin.PERSON),
            chat(question, answer, origin=RowOrigin.PERSON, citations=(passage("A", "1"),)),
        ],
    )
    rows = [e.row for e in sample.service.list_rows(sample.version)]
    made_up, teacher, person, with_source = rows
    assert suggested(made_up, teacher) == teacher.position
    assert suggested(teacher, person, with_source) == with_source.position
    assert all(row.review is ReviewState.UNREVIEWED for row in rows)


# The routes


def test_the_routes(client: TestClient) -> None:
    base = "/api/v1/datasets"
    version = client.post(f"{base}/versions", json={"project_id": PROJECT, "name": "S"}).json()
    path = f"{base}/versions/{version['id']}"
    for name in ("hotel-1", "hotel-2", "hotel-4", "approve-1", "approve-2"):
        messages = [
            {"role": "user", "content": ROWS[name]["question"]},
            {"role": "assistant", "content": ROWS[name]["answer"]},
        ]
        assert client.post(f"{path}/rows", json={"messages": messages}).status_code == 201
    found = client.post(f"{path}/copies/check").json()
    assert (found["copies"], found["contradictions"], found["unclear"]) == (1, 1, 1)
    assert client.get(f"{path}/copies").json() == found
    codes = {b["code"] for b in client.get(path).json()["blockers"]}
    assert {"datasets.open_contradictions", "datasets.answers_differ"} <= codes

    def groups(*kinds: str, **more: bool) -> list[dict[str, Any]]:
        answer = client.get(f"{path}/copies/groups", params={"kind": list(kinds), **more})
        assert answer.status_code == 200, answer.text
        items: list[dict[str, Any]] = answer.json()["items"]
        return items

    assert client.get(f"{path}/copies/groups").status_code == 422
    assert client.post(f"{path}/copies/merge", json={}).json() == {"count": 1}
    (copies,) = groups("copies", merged=True)
    assert client.post(f"{path}/copies/unmerge", json={"names": [copies["name"]]}).json() == {
        "count": 1
    }
    assert client.get(f"{path}/copies/to-compare").json()["in_groups"] == 2
    (contradiction,) = groups("contradiction")
    (unclear,) = groups("unclear")
    assert [a["row_count"] for a in contradiction["answers"]] == [2, 1]
    note = client.post(f"{path}/copies/note", json={"names": [contradiction["name"]]}).json()
    assert "140" in note["text"]
    body = {
        "answers": [{"answer": 1, "keep": True}, {"answer": 2, "keep": False}],
        "comment": "The travel policy counts.",
    }
    url = f"{path}/copies/groups/{contradiction['name']}/decide"
    decided = client.post(url, json=body).json()
    assert [a["keep"] for a in decided["answers"]] == [True, False]
    assert client.post(url, json=body).status_code in (404, 409)
    dismissed = client.post(f"{path}/copies/dismiss", json={"names": [unclear["name"]]})
    assert dismissed.json() == {"count": 1}
    assert len(client.get(f"{path}/copies/decisions").json()) == 2
    undo = client.post(f"{path}/copies/decisions/{decided['id']}/undo")
    assert undo.status_code == 204
    assert len(groups("contradiction", "unclear")) == 1
