"""REG-10: a model card, a dataset card and a list of all models. Every number comes from the
registry, and each release keeps its own copy."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import replace
from io import StringIO
from typing import Any

import pytest

from nx_engine.contracts.datasets import Citation, DatasetVersion
from nx_engine.contracts.projects import LineNotFoundError
from nx_engine.contracts.registry import (
    DatasetRef,
    Method,
    Score,
    ScoreAgainst,
    Version,
    VersionStatus,
)
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.fakes.datasets import CHAT_VERSION_ID
from nx_engine.fakes.registry import SAMPLE_START, sample_new_version
from nx_engine.modules.registry.card_pages import (
    COLUMNS,
    CardPage,
    dataset_page,
    fields_for,
    html,
    inventory_csv,
    markdown,
    model_page,
    plain_cell,
)
from nx_engine.modules.registry.cards import (
    METHOD_WORDS,
    STATUS_WORDS,
    CardKind,
    CardNotFoundError,
    CardTexts,
    DocumentClass,
    ModelCard,
)

from .support import World
from .test_lineage import dataset, passage

TEXTS = CardTexts(
    purpose="Sample: sorts claims.",
    limits="Sample: only for motor claims.",
    owner="Dana Sample",
    risk_class="High",
)


def field(page: CardPage, key: str) -> str:
    return page.values()[key]


def write(world: World, version: Version, texts: CardTexts = TEXTS) -> None:
    world.service.cards.change_texts(CardKind.MODEL, version.id, texts)


def score(run: str, value: float, day: int, slice_name: str | None = None, **more: Any) -> Score:
    return Score(
        evaluation_id=run,
        test_set_version_id="set-1",
        against=more.get("against", ScoreAgainst.SOURCE_TRUTH),
        value=value,
        low=value - 0.05,
        high=value + 0.05,
        cases=200,
        measured_at=SAMPLE_START.replace(day=day),
        slice_name=slice_name,
    )


def go_live(world: World, version: Version) -> None:
    world.service.set_status(version.id, VersionStatus.LIVE, reason="Sample.")


# The model card


def test_every_number_comes_from_the_registry(world: World) -> None:
    """The card is compared with the version itself, field by field."""
    data = dataset(world, "Claims", [[passage("policy", 1)], [passage("guide", 1)], []])
    new = replace(sample_new_version("run-1"), datasets=(data,))
    version = world.register(new)
    world.service.add_scores(version.id, [score("old", 0.5, 2), score("old", 0.4, 2, "Travel")])
    version = world.service.add_scores(
        version.id, [score("new", 0.75, 3, "Travel"), score("new", 0.875, 3)]
    )

    card = world.service.cards.model_card(version.id)
    assert [(it.name, it.value, it.low, it.high, it.cases) for it in card.scores] == [
        (None, 0.875, 0.875 - 0.05, 0.875 + 0.05, 200),
        ("Travel", 0.75, 0.75 - 0.05, 0.75 + 0.05, 200),
    ], "only the newest test, the whole set first"
    assert card.tested_at == SAMPLE_START.replace(day=3)
    assert [(it.name, it.row_count, it.digest) for it in card.datasets] == [
        ("Claims, version 1", 3, data.digest)
    ]
    assert [(it.name, it.size_bytes, it.sha256) for it in card.files] == [
        (it.name, it.size_bytes, it.digest) for it in version.files
    ]
    assert card.settings == version.settings
    assert (card.base_revision, card.base_digest) == (version.base.revision, version.base.digest)
    assert (card.version_name, card.registered_at) == (version.name, version.registered_at)

    page = model_page(card)
    scores = next(t for s in page.sections for t in s.tables if t.key == "scores")
    assert scores.rows[0] == [
        "All cases, against the source documents",
        "87.5%",
        "82.5% to 92.5%",
        "200",
    ]


def test_a_person_writes_only_four_texts(world: World) -> None:
    version = world.add()
    write(world, version)
    page = model_page(world.service.cards.model_card(version.id))
    by_person = [it.key for section in page.sections for it in section.fields if it.by_person]
    assert by_person == ["purpose", "limits", "owner", "risk_class"]
    assert set(CardTexts.model_fields) == set(by_person)


def test_an_empty_field_says_so_everywhere(world: World) -> None:
    data = dataset(world, "Claims", [[passage("policy", 1)]])
    version = world.register(replace(sample_new_version("run-1"), datasets=(data,)))
    model = model_page(world.service.cards.model_card(version.id))
    assert [field(model, it) for it in ("purpose", "limits", "risk_class")] == ["Not filled in"] * 3
    found = dataset_page(world.service.cards.dataset_card(data.dataset_version_id))
    assert [field(found, it) for it in ("purpose", "limits", "owner")] == ["Not filled in"] * 3
    for page in (model, found):
        assert html(page).count("Not filled in") == 3
        assert markdown(page).count("Not filled in") == 3
    [row] = world.service.cards.inventory(also_never_live=True)
    [line] = csv.DictReader(StringIO(inventory_csv([row]).removeprefix("\ufeff")))
    assert (line["Risk class"], line["Purpose"]) == ("Not filled in", "Not filled in")


def test_an_empty_card_uses_the_owner_of_the_version(world: World) -> None:
    card = world.service.cards.model_card(world.add().id)
    assert card.texts == CardTexts(owner="Sample Owner")


def test_a_new_version_starts_with_the_texts_of_the_one_before(world: World) -> None:
    first, second = world.add("run-1"), world.add("run-2")
    write(world, first)
    card = world.service.cards.model_card(second.id)
    assert (card.texts, card.texts_from) == (TEXTS, "v1")
    write(world, second, CardTexts(purpose="Sample: another task."))
    card = world.service.cards.model_card(second.id)
    assert (card.texts.purpose, card.texts.limits, card.texts_from) == (
        "Sample: another task.",
        None,
        None,
    )
    assert world.service.cards.model_card(first.id).texts == TEXTS


def test_a_change_is_in_the_activity_log(world: World) -> None:
    version = world.add()
    write(world, version)
    write(world, version)
    write(world, version, TEXTS.model_copy(update={"limits": "  "}))
    log = world.security.audit
    changes = [it for it in log.entries if it.action == "registry.card_changed"]
    assert [it.details["fields"] for it in changes] == [
        "purpose, limits, owner, risk_class",
        "limits",
    ]
    assert changes[0].object_id == version.id
    assert "Sample: sorts claims." not in str(changes[0].details), "the log has no long texts"


def test_a_card_says_when_there_was_no_test(world: World) -> None:
    page = model_page(world.service.cards.model_card(world.add().id))
    assert field(page, "tested_at") == "Never tested"
    assert field(page, "scores") == "This version was never tested."


def test_a_dataset_that_is_gone_does_not_stop_the_card(world: World) -> None:
    gone = DatasetRef(dataset_version_id="gone", digest="0" * 64)
    version = world.register(replace(sample_new_version("run-1"), datasets=(gone,)))
    page = model_page(world.service.cards.model_card(version.id))
    assert field(page, "datasets") == "A dataset that cannot be read: training, Not known"


# Corner case: a card changes after the release


def test_a_released_version_keeps_its_own_copy(world: World) -> None:
    version = world.service.register(sample_new_version("run-1"))
    write(world, version)
    world.allow(version.id)
    [released] = world.service.cards.released(version.id)
    assert released.model.texts == TEXTS
    assert released.model.state == "Approved for release"
    assert released.model.release is not None
    assert released.model.release.reason == "Better than the last one."

    write(world, version, CardTexts(purpose="Sample: something else."))
    world.service.add_scores(version.id, [score("later", 0.1, 5)])
    assert world.service.cards.released(version.id) == (released,)
    assert world.service.cards.model_card(version.id).texts.purpose == "Sample: something else."

    world.disallow(version.id)
    ended = world.service.cards.model_card(version.id).release
    assert ended is not None and ended.ended_at is not None
    world.allow(version.id)
    newest, oldest = world.service.cards.released(version.id)
    assert oldest == released
    assert newest.model.texts.purpose == "Sample: something else."
    assert newest.model.scores[0].value == 0.1
    assert world.service.cards.released_with(version.id, released.decision_id) == released
    with pytest.raises(CardNotFoundError):
        world.service.cards.released_with(version.id, "another")


def test_the_copy_and_the_decision_are_stored_together(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    version = world.service.register(sample_new_version("run-1"))

    def broken(*_args: object, **_more: object) -> str:
        raise OSError("The disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(world.files, "put", broken)
        with pytest.raises(OSError, match="disk is full"):
            world.allow(version.id)
    assert world.service.cards.released(version.id) == ()
    world.allow(version.id)
    assert len(world.service.cards.released(version.id)) == 1


def test_the_dataset_cards_are_part_of_the_copy(world: World) -> None:
    data = dataset(world, "Claims", [[passage("policy", 1)]])
    version = world.service.register(replace(sample_new_version("run-1"), datasets=(data,)))
    texts = CardTexts(purpose="Sample: training.")
    world.service.cards.change_texts(CardKind.DATASET, data.dataset_version_id, texts)
    world.allow(version.id)
    world.service.cards.change_texts(CardKind.DATASET, data.dataset_version_id, CardTexts())
    [released] = world.service.cards.released(version.id)
    assert [(it.name, it.texts) for it in released.datasets] == [("Claims", texts)]


# The dataset card


def secret(document: str) -> Citation:
    return replace(passage(document, 1, folder="/Board only"), heading="Secret heading")


def test_restricted_documents_appear_only_as_counts_and_classes(world: World) -> None:
    """Corner case: no name of a document, folder, person or group is on the card."""
    rows = [[secret("merger-plan"), secret("salaries")], [secret("merger-plan")], []]
    data = dataset(world, "Claims", rows, teacher="sample/teacher")
    audience = replace(
        world.datasets.audience(CHAT_VERSION_ID),
        version_id=data.dataset_version_id,
        groups=("Board",),
        people=("dana@example.com", "lee@example.com"),
        limited_by=("merger-plan.pdf",),
    )
    world.datasets.audience = lambda version_id: audience  # type: ignore[method-assign]
    card = world.service.cards.dataset_card(data.dataset_version_id)
    assert (card.folders, card.documents, card.passages, card.rows_without_source) == (1, 2, 2, 1)
    assert (card.documents_class, card.allowed_groups, card.allowed_people) == (
        DocumentClass.RESTRICTED,
        1,
        2,
    )
    page = dataset_page(card)
    assert field(page, "documents_class") == "Restricted to 1 group and 2 people"
    everything = card.model_dump_json() + html(page) + markdown(page)
    for name in (
        *("merger", "salaries", "Board", "example.com", "Secret heading"),
        "question 0",
        "Made-up answer",
    ):
        assert name not in everything


def test_documents_without_known_rights_count_as_restricted(world: World) -> None:
    data = dataset(world, "Claims", [[passage("policy", 1)]])
    card = world.service.cards.dataset_card(data.dataset_version_id)
    assert card.documents_class is DocumentClass.NOT_KNOWN
    assert "counts as restricted" in field(dataset_page(card), "documents_class")


def test_the_dataset_card_shows_what_the_dataset_says(world: World) -> None:
    found: DatasetVersion = world.datasets.get_version(CHAT_VERSION_ID)
    card = world.service.cards.dataset_card(CHAT_VERSION_ID)
    assert (card.name, card.number, card.digest) == (found.dataset_name, found.number, found.digest)
    assert card.row_count == found.row_count == sum(card.rows_by_split.values())
    assert card.rows_by_category == dict(found.rows_by_category)
    assert card.synthetic_count == found.synthetic_count
    assert card.sample_data
    assert "made-up sample data" in html(dataset_page(card))


def test_a_deleted_dataset_still_has_the_card_of_its_links(world: World) -> None:
    data = dataset(world, "Claims", [[passage("policy", 1)], []], teacher="sample/teacher")
    version = world.register(replace(sample_new_version("run-1"), datasets=(data,)))
    before = world.service.cards.dataset_card(data.dataset_version_id)
    del world.datasets.versions[data.dataset_version_id]
    card = world.service.cards.dataset_card(data.dataset_version_id)
    same = ("name", "number", "digest", "row_count", "documents", "rows_without_source", "teachers")
    assert [getattr(card, it) for it in same] == [getattr(before, it) for it in same]
    assert card.used_by == [f"Sample: Claims triage, {version.name}"]
    assert field(dataset_page(card), "synthetic_count") == "Not known"


def test_a_dataset_that_never_was_has_no_card(world: World) -> None:
    with pytest.raises(CardNotFoundError):
        world.service.cards.dataset_card("nowhere")
    with pytest.raises(CardNotFoundError):
        world.service.cards.change_texts(CardKind.DATASET, "nowhere", TEXTS)


# The list of all models


def test_the_list_has_every_version_that_is_or_was_live(world: World) -> None:
    first, second, third = (world.add(f"run-{n}") for n in (1, 2, 3))
    world.add("run-4")
    go_live(world, first)
    world.service.set_status(second.id, VersionStatus.LIVE, reason="Better.", replaces=first.id)
    world.service.set_status(first.id, VersionStatus.RETIRED, reason="Not needed.")
    world.service.set_status(third.id, VersionStatus.CANARY, reason="Try.", traffic_percent=10)
    write(world, first)
    world.service.add_scores(first.id, [score("a", 0.9, 4, against=ScoreAgainst.REFERENCE)])
    world.service.add_scores(first.id, [score("a", 0.8, 4)])

    rows = world.service.cards.inventory()
    assert [(it.version, it.status) for it in rows] == [
        ("v3", "Canary"),
        ("v2", "Live"),
        ("v1", "Retired"),
    ]
    retired = rows[-1]
    assert (retired.owner, retired.risk_class) == ("Dana Sample", "High")
    assert (retired.test_share, retired.test_cases) == (0.8, 200), "the source documents count"
    assert retired.first_live_at is not None
    assert retired.last_live_until is not None and rows[1].last_live_until is None
    assert retired.released_by
    assert rows[1].owner == "Dana Sample", "the texts of the version before count"
    assert len(world.service.cards.inventory(also_never_live=True)) == 4


def test_a_model_line_that_was_deleted_stays_in_the_list(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    version = world.add()
    go_live(world, version)

    def gone(line_id: str) -> None:
        raise LineNotFoundError("This model line does not exist.")

    monkeypatch.setattr(world.projects, "get_line", gone)
    [row] = world.service.cards.inventory()
    assert row.model == "Sample: Claims triage", "the name comes from the copy of the release"
    assert row.project


def test_a_cell_cannot_run_as_a_formula(world: World) -> None:
    version = world.add()
    write(world, version, CardTexts(owner='=HYPERLINK("http://example.com")', purpose="Ünïcode"))
    text = inventory_csv(world.service.cards.inventory(also_never_live=True))
    assert text.startswith("\ufeff")
    [line] = csv.DictReader(StringIO(text.removeprefix("\ufeff")))
    assert line["Owner"].startswith("'=")
    assert line["Purpose"] == "Ünïcode"


@pytest.mark.parametrize("first", ["=", "+", "-", "@", "\t", "\r", "\n", "\uff1d", "\uff20"])
def test_each_start_of_a_formula_gets_a_quote(first: str) -> None:
    assert plain_cell(f"{first}1+2") == f"'{first}1+2"
    assert plain_cell(f"1{first}2") == f"1{first}2"


# Files and words


def test_a_text_of_a_person_cannot_change_the_page(world: World) -> None:
    version = world.add()
    write(world, version, CardTexts(purpose="<script>alert(1)</script> | [a](http://x)\n# Head"))
    page = model_page(world.service.cards.model_card(version.id))
    assert "<script" not in html(page)
    text = markdown(page)
    assert "\n# Head" not in text
    assert r"\<script\>" in text


def test_a_card_is_open_data(world: World) -> None:
    card = world.service.cards.model_card(world.add().id)
    data = json.loads(card.model_dump_json())
    assert data["format"] == "nx.model-card/v1"
    assert ModelCard.model_validate(data) == card


def test_every_field_can_go_into_a_template(world: World) -> None:
    data = dataset(world, "Claims", [[passage("policy", 1)]])
    version = world.register(replace(sample_new_version("run-1"), datasets=(data,)))
    cards = world.service.cards
    model = model_page(cards.model_card(version.id)).values()
    assert set(model) == set(fields_for(CardKind.MODEL))
    found = dataset_page(cards.dataset_card(data.dataset_version_id)).values()
    assert set(found) == set(fields_for(CardKind.DATASET))
    assert len({it.label for it in COLUMNS}) == len(COLUMNS)


def test_every_state_and_method_has_its_words() -> None:
    assert set(METHOD_WORDS) == set(Method)
    assert set(STATUS_WORDS) == set(VersionStatus)


def test_a_card_never_claims_to_meet_a_rule(world: World) -> None:
    page = html(model_page(world.service.cards.model_card(world.add().id)))
    assert not re.search(r"SR 11-7|compliant", page)


def test_a_release_does_not_need_the_module_of_the_datasets(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    version = world.service.register(sample_new_version("run-1"))

    def off(*_args: object) -> None:
        raise ModuleNotAvailableError("Datasets")

    for name in ("get_version", "audience", "list_versions"):
        monkeypatch.setattr(world.datasets, name, off)
    world.allow(version.id)
    [released] = world.service.cards.released(version.id)
    assert released.datasets == []
