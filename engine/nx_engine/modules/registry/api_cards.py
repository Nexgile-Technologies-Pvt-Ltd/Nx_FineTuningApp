"""Routes for model cards, dataset cards, the list of all models and the customer's own
templates (REG-10)."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Response
from pydantic import ConfigDict, Field

from nx_engine.core.types import ContractModel, Id, UtcDatetime, utc_now
from nx_engine.modules.registry.api_exports import disposition
from nx_engine.modules.registry.api_gates import real_registry
from nx_engine.modules.registry.card_pages import (
    CardPage,
    dataset_page,
    day,
    fields_for,
    html,
    inventory_csv,
    markdown,
    model_page,
)
from nx_engine.modules.registry.card_templates import (
    MAX_TEMPLATE,
    MEDIA_TYPES,
    CardTemplate,
    TemplateFormat,
    TemplateNotUsableError,
    fill,
    fill_list,
)
from nx_engine.modules.registry.cards import (
    CardKind,
    CardTexts,
    DatasetCard,
    InventoryRow,
    ModelCard,
)
from nx_engine.modules.registry.export_texts import folder_name

router = APIRouter()

CardFormat = Literal["html", "md", "json"]
_TYPES = {
    "html": "text/html; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "json": "application/json",
    "csv": "text/csv; charset=utf-8",
}
LongText = Annotated[str, Field(max_length=10_000)] | None
ShortText = Annotated[str, Field(max_length=200)] | None


class CardTextsRequest(ContractModel):
    """All four texts. An empty one is shown as “Not filled in”. Nothing else on a card can be
    changed, because it comes from the registry."""

    model_config = ConfigDict(extra="forbid")

    purpose: LongText = None
    limits: LongText = None
    owner: ShortText = None
    risk_class: ShortText = None


class ReleasedCardView(ContractModel):
    decision_id: str
    made_at: UtcDatetime
    page: CardPage


class CardDatasetLink(ContractModel):
    version_id: str
    name: str | None


class ModelCardView(ContractModel):
    version_id: str
    texts: CardTexts
    texts_from: str | None
    """The older version that the texts come from, when nobody wrote some for this one."""
    now: CardPage
    released: list[ReleasedCardView]
    """The copy of each release, the newest first. They never change."""
    datasets: list[CardDatasetLink]


class DatasetCardView(ContractModel):
    version_id: str
    texts: CardTexts
    now: CardPage


@router.get("/versions/{version_id}/card")
def get_model_card(version_id: Id) -> ModelCardView:
    """Return the model card of a version as it is now, and as it was at each release."""
    cards = real_registry().cards
    card = cards.model_card(version_id)
    return ModelCardView(
        version_id=version_id,
        texts=card.texts,
        texts_from=card.texts_from,
        now=model_page(card),
        released=[
            ReleasedCardView(
                decision_id=it.decision_id, made_at=it.made_at, page=model_page(it.model)
            )
            for it in cards.released(version_id)
        ],
        datasets=[CardDatasetLink(version_id=it.version_id, name=it.name) for it in card.datasets],
    )


@router.put("/versions/{version_id}/card", openapi_extra={"x-audit": ["registry.card_changed"]})
def change_model_card(version_id: Id, body: CardTextsRequest) -> ModelCardView:
    """Write the four texts of a model card. The copies of earlier releases stay as they were."""
    real_registry().cards.change_texts(CardKind.MODEL, version_id, CardTexts(**body.model_dump()))
    return get_model_card(version_id)


@router.get("/versions/{version_id}/card/file", response_class=Response)
def get_model_card_file(
    version_id: Id,
    format: CardFormat = "html",
    decision_id: Id | None = None,
    template_id: Id | None = None,
) -> Response:
    """Return the model card as a file, or in a template of your own. With a decision it is
    the copy of that release."""
    cards = real_registry().cards
    if decision_id is None:
        card = cards.model_card(version_id)
    else:
        card = cards.released_with(version_id, decision_id).model
    stem = f"model-card-{_stem(card.line_name, card.version_name)}-{day(card.made_at)}"
    return _card_file(CardKind.MODEL, card, model_page(card), stem, format, template_id)


@router.get("/datasets/{dataset_version_id}/card")
def get_dataset_card(dataset_version_id: Id) -> DatasetCardView:
    """Return the card of a dataset version. It names no document and no person, only counts."""
    card = real_registry().cards.dataset_card(dataset_version_id)
    return DatasetCardView(version_id=dataset_version_id, texts=card.texts, now=dataset_page(card))


@router.put(
    "/datasets/{dataset_version_id}/card", openapi_extra={"x-audit": ["registry.card_changed"]}
)
def change_dataset_card(dataset_version_id: Id, body: CardTextsRequest) -> DatasetCardView:
    """Write the purpose, the limits and the owner of a dataset version."""
    real_registry().cards.change_texts(
        CardKind.DATASET, dataset_version_id, CardTexts(**body.model_dump())
    )
    return get_dataset_card(dataset_version_id)


@router.get("/datasets/{dataset_version_id}/card/file", response_class=Response)
def get_dataset_card_file(
    dataset_version_id: Id, format: CardFormat = "html", template_id: Id | None = None
) -> Response:
    """Return the dataset card as a file, or in a template of your own."""
    card = real_registry().cards.dataset_card(dataset_version_id)
    stem = f"dataset-card-{folder_name(card.name, card.number)}-{day(card.made_at)}"
    return _card_file(CardKind.DATASET, card, dataset_page(card), stem, format, template_id)


# The list of all models


class ModelInventory(ContractModel):
    rows: list[InventoryRow]
    not_filled_in: int
    """How many versions have no purpose or no risk class. The owner is always known."""


@router.get("/inventory")
def get_inventory(also_never_live: bool = False) -> ModelInventory:
    """List every version that answers real users now or did so before."""
    rows = real_registry().cards.inventory(also_never_live=also_never_live)
    empty = [it for it in rows if not (it.risk_class and it.purpose)]
    return ModelInventory(rows=rows, not_filled_in=len(empty))


@router.get("/inventory/file", response_class=Response)
def get_inventory_file(
    format: Literal["csv", "json"] = "csv",
    also_never_live: bool = False,
    template_id: Id | None = None,
) -> Response:
    """Return the list of all models as CSV or JSON, or with the columns of your own file."""
    now = utc_now()
    rows = real_registry().cards.inventory(also_never_live=also_never_live)
    stem = f"model-inventory-{day(now)}"
    if template_id is not None:
        template, data = _read_template(template_id, CardKind.INVENTORY)
        return _file(fill_list(data, template.matches, rows), "csv", stem)
    if format == "csv":
        return _file(inventory_csv(rows).encode(), "csv", stem)
    content = {
        "format": "nx.model-inventory/v1",
        "made_at": now.isoformat(),
        "also_never_live": also_never_live,
        "models": [it.model_dump(mode="json") for it in rows],
    }
    return _file(_json(content), "json", stem)


# Templates


class CardPlace(ContractModel):
    place: str
    """The words between the brackets, or the name of the column."""
    field: str | None
    """The key of the field that goes there. None when nobody matched it."""


class CardTemplateView(ContractModel):
    id: str
    kind: CardKind
    name: str
    file_name: str
    format: TemplateFormat
    places: list[CardPlace]
    changed_by: str
    changed_at: UtcDatetime


class CardFieldName(ContractModel):
    key: str
    label: str


class CardTemplates(ContractModel):
    fields: list[CardFieldName]
    """Everything that can go into a place."""
    templates: list[CardTemplateView]


class NewTemplateRequest(ContractModel):
    kind: CardKind
    name: Annotated[str, Field(max_length=200)] = ""
    file_name: Annotated[str, Field(min_length=1, max_length=255)]
    content_base64: Annotated[str, Field(max_length=MAX_TEMPLATE * 4 // 3 + 4)]


class MatchRequest(ContractModel):
    places: Annotated[list[CardPlace], Field(max_length=500)]


@router.get("/card-templates")
def list_card_templates(kind: CardKind) -> CardTemplates:
    """List your own templates of one kind, and the fields that they can hold."""
    return CardTemplates(
        fields=[CardFieldName(key=key, label=label) for key, label in fields_for(kind).items()],
        templates=[_template(it) for it in real_registry().card_templates.list(kind)],
    )


@router.post(
    "/card-templates",
    status_code=201,
    openapi_extra={"x-audit": ["registry.card_template_added"]},
)
def add_card_template(body: NewTemplateRequest) -> CardTemplateView:
    """Add a document of your own. The app looks for places such as {{ Purpose }}, and matches
    those whose name it knows."""
    try:
        data = base64.b64decode(body.content_base64, validate=True)
    except binascii.Error as error:
        raise TemplateNotUsableError("The file arrived incomplete.") from error
    return _template(
        real_registry().card_templates.add(
            body.kind, body.name, body.file_name, data, fields_for(body.kind)
        )
    )


@router.put(
    "/card-templates/{template_id}",
    openapi_extra={"x-audit": ["registry.card_template_changed"]},
)
def match_card_template(template_id: Id, body: MatchRequest) -> CardTemplateView:
    """Say which field goes into which place."""
    templates = real_registry().card_templates
    kind = templates.get(template_id).kind
    matches = {it.place: it.field for it in body.places}
    return _template(templates.match(template_id, matches, fields_for(kind)))


@router.delete(
    "/card-templates/{template_id}",
    status_code=204,
    openapi_extra={"x-audit": ["registry.card_template_removed"]},
)
def remove_card_template(template_id: Id) -> None:
    """Remove a template. Files that were made with it stay where you saved them."""
    real_registry().card_templates.remove(template_id)


# Small helpers


def _card_file(
    kind: CardKind,
    card: ModelCard | DatasetCard,
    found: CardPage,
    stem: str,
    format: CardFormat,
    template_id: str | None,
) -> Response:
    if template_id is not None:
        template, data = _read_template(template_id, kind)
        filled = fill(template.format, data, template.matches, found.values())
        return _file(filled, template.format.value, stem, MEDIA_TYPES[template.format])
    write: dict[str, Callable[[], bytes]] = {
        "html": lambda: html(found).encode(),
        "md": lambda: markdown(found).encode(),
        "json": lambda: _json(card.model_dump(mode="json")),
    }
    return _file(write[format](), format, stem)


def _read_template(template_id: str, kind: CardKind) -> tuple[CardTemplate, bytes]:
    template, data = real_registry().card_templates.read(template_id)
    if template.kind is not kind:
        raise TemplateNotUsableError(
            f"“{template.name}” is a template of another kind.",
            next_step="Choose a template that was made for this page.",
        )
    return template, data


def _stem(line_name: str, version_name: str) -> str:
    return folder_name(line_name, int(version_name.removeprefix("v")))


def _json(content: object) -> bytes:
    return (json.dumps(content, ensure_ascii=False, indent=2) + "\n").encode()


def _file(data: bytes, ending: str, stem: str, media_type: str | None = None) -> Response:
    headers = {"Content-Disposition": disposition(f"{stem}.{ending}")}
    return Response(data, media_type=media_type or _TYPES[ending], headers=headers)


def _template(template: CardTemplate) -> CardTemplateView:
    return CardTemplateView(
        id=template.id,
        kind=template.kind,
        name=template.name,
        file_name=template.file_name,
        format=template.format,
        places=[CardPlace(place=it, field=key) for it, key in template.matches.items()],
        changed_by=template.changed_by,
        changed_at=template.changed_at,
    )
