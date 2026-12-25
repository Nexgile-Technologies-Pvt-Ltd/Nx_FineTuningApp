"""The audience of a version, who can call the models, and what a person allows (E11.10). Everything is made up."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.datasets import (
    AudienceCheck,
    Citation,
    NewRow,
    Party,
    PartyKind,
    RowOrigin,
    RowPurpose,
    TeacherRecord,
)
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import DatasetRef, Registry, TeacherRef, VersionStatus
from nx_engine.contracts.sources import (
    TOPIC_DOCUMENT_CHANGED,
    Grant,
    Grantee,
    GranteeKind,
    GrantOrigin,
)
from nx_engine.core import events, registry
from nx_engine.core.ids import new_id
from nx_engine.fakes.datasets import SAMPLE_LINE_ID, SAMPLE_PROJECT_ID
from nx_engine.fakes.registry import FakeRegistry
from nx_engine.fakes.sources import Line
from nx_engine.modules.datasets.audience import COMPANY
from nx_engine.modules.datasets.audience_service import (
    NO_DOCUMENT,
    AudienceTooWideError,
    CallersNotValidError,
)
from nx_engine.modules.datasets.lines import DatasetsOfALine
from nx_engine.modules.datasets.service import LeftOutReason
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.test_versions import chat

LINE = SAMPLE_LINE_ID
BOARD = Party(kind=PartyKind.GROUP, name="SAMPLE Board", login="board")
SALES = Party(kind=PartyKind.GROUP, name="SAMPLE Sales", login="sales")
API = "/api/v1/datasets"


def grant(party: Party, *members: str) -> Grant:
    kind = GranteeKind(party.kind.value)
    who = Grantee(party.name, kind, party.name, login=party.login, members=members or None)
    return Grant(who, GrantOrigin.PLACE)


def about(world: World, name: str, *gates: Sequence[Grant]) -> Citation:
    """A document, who may see it, and a row that was made from it. Without a gate, nobody knows it."""
    document_id = world.sources.add(
        name, [Line("A made-up rule.")], project_id=SAMPLE_PROJECT_ID
    ).id
    if gates:
        world.sources.set_access(document_id, *gates)
    return Citation(
        chunk_id=new_id(), chunk_digest="c" * 64, document_id=document_id, document_name=name,
        document_version="1", document_digest="d" * 64, folder="SAMPLE", page=1, heading=None,
    )  # fmt: skip


def made_from(*citations: Citation) -> list[NewRow]:
    return [
        chat(f"What says {c.document_name}?", f"It says {i}.", citations=(c,))
        for i, c in enumerate(citations)
    ]


def drafted(world: World, *rows: NewRow) -> str:
    version = world.service.create_draft(
        name="Sample", project_id=SAMPLE_PROJECT_ID, line_id=LINE
    ).id
    world.service.add_rows(version, rows)
    return version


def frozen(world: World, *rows: NewRow) -> str:
    version = drafted(world, *rows)
    world.freeze(version)
    return version


@pytest.fixture(autouse=True)
def models(world: World) -> FakeRegistry:
    """No model yet, see `make_live`."""
    models = FakeRegistry(samples=False)
    registry.current().provide(Registry, models)
    return models


def make_live(models: FakeRegistry, version_id: str) -> None:
    """A model that learned from this version answers real users."""
    live = next(v for v in FakeRegistry().versions.values() if v.status is VersionStatus.LIVE)
    ref = DatasetRef(dataset_version_id=version_id, digest="e" * 64)
    models.versions[live.id] = replace(live, line_id=LINE, datasets=(ref,))


def say(world: World, *parties: Party, reason: str | None = None) -> None:
    world.service.audiences.say_who_calls(LINE, parties, reason=reason)


def check(world: World, version: str) -> AudienceCheck:
    return world.service.check_audience(version, LINE)


def test_one_restricted_document_limits_the_audience_and_is_named(world: World) -> None:
    version = frozen(
        world,
        *made_from(
            about(world, "handbook.pdf", [grant(COMPANY)]),
            about(world, "salaries.pdf", [grant(BOARD)]),
        ),
    )
    audience = world.service.audience(version)
    assert (audience.known, audience.everyone, audience.is_empty) == (True, False, False)
    assert (audience.groups, audience.people) == (("SAMPLE Board",), ())
    assert audience.rules == ((BOARD,),)
    assert audience.limited_by == ("salaries.pdf",)


def test_a_row_that_is_left_out_does_not_limit_it(world: World) -> None:
    draft = drafted(world, *made_from(about(world, "salaries.pdf", [grant(BOARD)])))
    assert not world.service.audience(draft).everyone
    (entry,) = world.service.list_rows(draft)
    world.service.leave_out(draft, [entry.row.row_id], LeftOutReason.BY_USER)
    assert world.service.audience(draft).everyone


def test_the_app_names_the_documents_when_nobody_may_see_all_of_them(world: World) -> None:
    version = frozen(
        world,
        *made_from(
            about(world, "handbook.pdf", [grant(COMPANY)]),
            about(world, "offers.pdf", [grant(SALES, "ana@example.com")]),
            about(world, "salaries.pdf", [grant(BOARD, "ben@example.com")]),
        ),
    )
    audience = world.service.audience(version)
    assert audience.is_empty and not audience.groups and not audience.people
    assert set(audience.limited_by) == {"offers.pdf", "salaries.pdf"}


def test_a_document_that_nobody_knows_about_counts_as_restricted(world: World) -> None:
    version = frozen(world, *made_from(about(world, "scan.pdf")))
    audience = world.service.audience(version)
    assert (audience.known, audience.is_empty) == (False, True)
    assert audience.limited_by == ("scan.pdf",)
    say(world, COMPANY)
    assert not check(world, version).allowed


def test_a_document_of_another_workspace_counts_as_unknown(world: World) -> None:
    here = about(world, "handbook.pdf", [grant(COMPANY)])
    gone = replace(here, document_id=new_id(), document_name="elsewhere.pdf")
    version = frozen(world, *made_from(here, gone))
    assert world.service.audience(version).limited_by == ("elsewhere.pdf",)


def test_an_answer_that_names_no_document_counts_as_restricted(world: World) -> None:
    refusal = chat("Who won the cup?", "I cannot say.", purpose=RowPurpose.REFUSAL)
    known = made_from(about(world, "handbook.pdf", [grant(COMPANY)]))
    assert world.service.audience(drafted(world, *known, refusal)).everyone
    version = drafted(world, *known, chat("From a file?", "Yes."))
    audience = world.service.audience(version)
    assert not audience.known and audience.limited_by == (NO_DOCUMENT,)
    say(world, COMPANY)
    assert "rows that name no document" in check(world, version).reasons[0]


def taught(models: FakeRegistry, *learned_from: str, **changes: Any) -> str:
    """A model of our own that learned from these versions. Gives its ID."""
    some = next(iter(FakeRegistry().versions.values()))
    refs = tuple(DatasetRef(dataset_version_id=it, digest="e" * 64) for it in learned_from)
    values: dict[str, Any] = {
        "id": new_id(),
        "project_id": SAMPLE_PROJECT_ID,
        "datasets": refs,
        "teachers": (),
        "parent_version_id": None,
    }
    model = replace(some, **(values | changes))
    models.versions[model.id] = model
    return model.id


def written_by(model_id: str, *citations: Citation, **changes: Any) -> list[NewRow]:
    teacher = TeacherRecord(
        model_id="sample-base", provider="local", terms_version="1", prompt_version="1",
        model_version=model_id,
    )  # fmt: skip
    rows = made_from(*citations)
    return [replace(row, origin=RowOrigin.TEACHER, teacher=teacher, **changes) for row in rows]


def test_what_the_teacher_learned_from_limits_the_audience_too(
    world: World, models: FakeRegistry
) -> None:
    """The rows cite only the handbook, and their answers can repeat what stands in the salaries."""
    handbook = about(world, "handbook.pdf", [grant(COMPANY)])
    secret = frozen(world, *made_from(handbook, about(world, "salaries.pdf", [grant(BOARD)])))
    teacher = taught(models, secret)
    version = drafted(world, *written_by(teacher, handbook))
    audience = world.service.audience(version)
    assert (audience.known, audience.groups) == (True, ("SAMPLE Board",))
    (limit,) = audience.limited_by
    assert limit.startswith("salaries.pdf (known to the teacher ")
    say(world, COMPANY)
    assert limit in check(world, version).reasons[0]
    # A row that only says "I do not know" repeats nothing.
    unanswered = drafted(world, *written_by(teacher, handbook, purpose=RowPurpose.NOT_IN_DOCUMENTS))
    assert world.service.audience(unanswered).everyone


def test_the_teacher_of_the_teacher_and_the_model_before_it_count_too(
    world: World, models: FakeRegistry
) -> None:
    handbook = about(world, "handbook.pdf", [grant(COMPANY)])
    first = taught(models, frozen(world, *made_from(about(world, "salaries.pdf", [grant(BOARD)]))))
    second = taught(models, frozen(world, *written_by(first, handbook)))
    scored = taught(
        models,
        frozen(world, *made_from(handbook)),
        teachers=(TeacherRef(model_id=second, name="SAMPLE second"),),
    )
    third = taught(models, frozen(world, *made_from(handbook)), parent_version_id=scored)
    # A model can be its own ancestor only by a mistake, and the app does not hang then.
    models.versions[first] = replace(models.versions[first], parent_version_id=third)
    version = drafted(world, *written_by(third, handbook))
    assert world.service.audience(version).groups == ("SAMPLE Board",)


@pytest.mark.parametrize("why", ["says nothing", "other project", "dataset gone", "parent gone"])
def test_a_teacher_whose_data_nobody_can_name_counts_as_restricted(
    world: World, models: FakeRegistry, why: str
) -> None:
    handbook = about(world, "handbook.pdf", [grant(COMPANY)])
    open_data = frozen(world, *made_from(handbook))
    teacher = {
        "says nothing": lambda: taught(models),
        "other project": lambda: taught(models, open_data, project_id=new_id()),
        "dataset gone": lambda: taught(models, new_id()),
        "parent gone": lambda: taught(models, open_data, parent_version_id=new_id()),
    }[why]()
    audience = world.service.audience(drafted(world, *written_by(teacher, handbook)))
    assert not audience.known and not audience.everyone
    (limit,) = audience.limited_by
    assert "that this project cannot name" in limit


def test_without_a_word_only_the_project_counts(world: World) -> None:
    version = frozen(world, *made_from(about(world, "salaries.pdf", [grant(BOARD)])))
    found = check(world, version)
    assert found.allowed and not found.is_stated
    assert [party.kind for party in found.callers] == [PartyKind.PROJECT]


def test_a_wider_group_is_refused_until_a_person_allows_it_with_a_reason(world: World) -> None:
    version = frozen(world, *made_from(about(world, "salaries.pdf", [grant(BOARD)])))
    say(world, BOARD)
    assert check(world, version).allowed
    say(world, BOARD, SALES)
    refused = check(world, version)
    assert not refused.allowed and refused.is_stated
    assert [gap.party for gap in refused.gaps] == [SALES]
    assert refused.reasons == (
        "The app does not see that all people in “SAMPLE Sales” may see “salaries.pdf”. The model learned "
        "from it.",
    )
    with pytest.raises(CallersNotValidError):
        world.service.audiences.override(version, LINE, "  ")
    allowed = world.service.audiences.override(version, LINE, "The board agreed on Monday.")
    assert allowed.allowed and allowed.gaps[0].override_id
    entry = world.audit.entries[-1]
    assert entry.action == "datasets.audience_overridden"
    assert entry.details["override_id"] == allowed.gaps[0].override_id
    # The names of people, groups and documents, and the reason, are not in the activity log.
    assert "Monday" not in str(entry.details) and "salaries" not in str(entry.details)


def test_an_override_ends_with_a_wider_group_or_a_narrower_document(world: World) -> None:
    salaries = about(world, "salaries.pdf", [grant(BOARD)])
    version = frozen(world, *made_from(salaries))
    say(world, SALES)
    override = world.service.audiences.override(version, LINE, "Agreed.").gaps[0].override_id
    assert override is not None
    say(world, SALES, COMPANY)
    assert [gap.party for gap in check(world, version).gaps if not gap.override_id] == [COMPANY]
    say(world, SALES)
    assert check(world, version).allowed
    world.sources.set_access(salaries.document_id, [grant(BOARD)], [])
    assert not check(world, version).allowed
    world.sources.set_access(salaries.document_id, [grant(BOARD)])
    assert check(world, version).allowed
    ended = world.service.audiences.end_override(override)
    assert ended.ended_at is not None and not check(world, version).allowed
    assert world.audit.actions()[-1] == "datasets.audience_override_ended"


def test_the_audience_is_worked_out_again_when_the_permissions_change(world: World) -> None:
    plan = about(world, "plan.pdf", [grant(COMPANY)])
    version = frozen(world, *made_from(plan))
    say(world, COMPANY)
    assert world.service.audience(version).everyone and check(world, version).allowed
    world.sources.set_access(plan.document_id, [grant(SALES)])
    assert world.service.audience(version).groups == ("SAMPLE Sales",)
    assert not check(world, version).allowed


def test_a_live_model_cannot_be_opened_wider_without_a_reason(
    world: World, models: FakeRegistry
) -> None:
    version = frozen(world, *made_from(about(world, "salaries.pdf", [grant(BOARD)])))
    say(world, BOARD)
    make_live(models, version)
    with pytest.raises(AudienceTooWideError, match="answers real users now"):
        say(world, COMPANY)
    assert world.service.audiences.callers(LINE).parties == (BOARD,)
    say(world, COMPANY, reason="The board agreed on Monday.")
    assert check(world, version).allowed
    assert world.audit.actions()[-2:] == ["datasets.callers_said", "datasets.audience_overridden"]
    (kept,) = world.service.audiences.overrides(LINE)
    assert (kept.reason, kept.allowed[0].documents) == (
        "The board agreed on Monday.",
        ("salaries.pdf",),
    )


def test_a_live_model_whose_dataset_is_gone_counts_as_unknown(
    world: World, models: FakeRegistry
) -> None:
    make_live(models, new_id())
    with pytest.raises(AudienceTooWideError, match="rows that name no document"):
        say(world, BOARD)
    say(world, BOARD, reason="Its documents were for the board.")


def test_a_narrower_access_after_the_release_is_an_alert_and_nothing_stops(
    world: World, models: FakeRegistry
) -> None:
    plan = about(world, "plan.pdf", [grant(COMPANY)])
    version = frozen(world, *made_from(plan))
    say(world, COMPANY)
    make_live(models, version)
    line = DatasetsOfALine(world.service, training=lambda: None, models=lambda: models)  # type: ignore[arg-type, return-value]
    before = line.stage_status(LINE, line.stages[0])
    assert before.state.value == "done"

    changed: list[events.Event] = []
    stop = events.subscribe("datasets.version.changed", lambda some: changed.extend(some))
    at = world.service.get_version(version).frozen_at
    assert at is not None
    world.sources.set_access(
        plan.document_id, [grant(BOARD)], narrowed_at=at + timedelta(minutes=1)
    )
    data = {"kind": "audience_changed", "document_id": plan.document_id, "narrowed": True}
    world.service.audiences.on_documents(
        [events.Event(id=1, topic=TOPIC_DOCUMENT_CHANGED, data=data, at=at)]
    )
    found = check(world, version)
    assert (found.allowed, found.narrowed) == (False, ("plan.pdf",))
    status = line.stage_status(LINE, line.stages[0])
    assert status.state.value == "needs_attention"
    assert "“plan.pdf”" in status.reason and status.next_step
    live = next(v for v in models.versions.values() if v.status is VersionStatus.LIVE)
    assert live.line_id == LINE
    stop()


def test_nothing_is_told_when_somebody_got_more_access(world: World) -> None:
    plan = about(world, "plan.pdf", [grant(BOARD)])
    version = frozen(world, *made_from(plan))
    told: list[str] = []
    world.service.tell = lambda version, dataset, action: told.append(action)  # type: ignore[method-assign]
    at = world.service.get_version(version).created_at

    def tell(**data: Any) -> None:
        world.service.audiences.on_documents(
            [events.Event(id=1, topic=TOPIC_DOCUMENT_CHANGED, data=data, at=at)]
        )

    tell(kind="audience_changed", document_id=plan.document_id, narrowed=False)
    tell(kind="changed", document_id=plan.document_id)
    assert not told
    tell(kind="audience_changed", document_id=plan.document_id, narrowed=True)
    assert told == ["audience_narrowed"]


@pytest.mark.parametrize(
    "party",
    [
        Party(kind=PartyKind.PERSON, name="Ana"),
        Party(kind=PartyKind.GROUP, name="Sales", login=" "),
        Party(kind=PartyKind.COMPANY, name="All", login="all"),
    ],
)
def test_callers_need_a_login_that_the_app_can_compare(world: World, party: Party) -> None:
    with pytest.raises(CallersNotValidError):
        say(world, party)


def test_the_routes(world: World, client: TestClient, models: FakeRegistry) -> None:
    version = frozen(
        world, *made_from(about(world, "salaries.pdf", [grant(BOARD, "ben@example.com")]))
    )
    seen = client.get(f"{API}/versions/{version}/audience").json()
    assert (seen["groups"], seen["people_count"], seen["document_count"]) == (
        ["SAMPLE Board"],
        1,
        1,
    )
    assert seen["limits"][0]["documents"] == ["salaries.pdf"]
    parties = client.get(f"{API}/versions/{version}/audience/parties").json()
    assert {"kind": "group", "name": "SAMPLE Board", "login": "board"} in parties
    callers = f"{API}/lines/{LINE}/callers"
    assert client.get(callers).json()["said_at"] is None
    registry.current().provide(Projects, world.projects)
    body: dict[str, Any] = {"parties": [{"kind": "company", "name": "Everybody at the company"}]}
    said = client.put(callers, json=body)
    assert said.status_code == 200, said.json()
    question = {"line_id": LINE}
    found = client.get(f"{API}/versions/{version}/audience/check", params=question).json()
    assert not found["allowed"] and found["is_stated"]
    allow = f"{API}/versions/{version}/audience/overrides"
    assert client.post(allow, json=question | {"reason": " "}).status_code == 422
    assert client.post(allow, json=question | {"reason": "Agreed."}).json()["allowed"]
    (override,) = client.get(callers).json()["overrides"]
    end = f"{API}/audience/overrides/{override['id']}/end"
    assert client.post(end).json()["ended_at"]
    assert not client.get(f"{API}/versions/{version}/audience/check", params=question).json()[
        "allowed"
    ]
    assert client.post(f"{API}/audience/overrides/{new_id()}/end").status_code == 404
    make_live(models, version)
    body["parties"].append({"kind": "person", "name": "Ana", "login": "ana@example.com"})
    refused = client.put(callers, json=body)
    assert (refused.status_code, refused.json()["code"]) == (409, "datasets.audience_too_wide")
