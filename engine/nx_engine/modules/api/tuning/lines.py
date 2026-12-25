"""What a person decides once for a model line, so that a script need not say it.

A script for OpenAI names a model that does not exist here, and says neither who wrote the answers nor what allows
their use. The licence gate needs all three.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Final, Literal

import sqlalchemy as sa
from pydantic import Field, StringConstraints

from nx_engine.contracts.catalogue import Catalogue, CatalogueError
from nx_engine.contracts.projects import ModelLine, Projects
from nx_engine.contracts.security import Security
from nx_engine.core import db, registry
from nx_engine.core.types import ContractModel, UtcDatetime, utc_now

from ..models import TuningLineRow
from .wire import RefusedOrderError

THIS_COMPUTER: Final = "local"
MOST_NAMES: Final = 100

type ModelName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
]


class TuningChoices(ContractModel):
    names: dict[ModelName, ModelName] = Field(
        default_factory=dict,
        max_length=MOST_NAMES,
        description="A name of a model in a script, and the ID of the model here that is trained for it",
    )
    written_by: Literal["people", "model"] | None = Field(
        default=None, description="Who wrote the answers in the files"
    )
    writer_model_id: str | None = Field(
        default=None, max_length=300, description="The model that wrote them"
    )
    licence: str = Field(
        default="", max_length=500, description="What allows the use of the data for training"
    )
    target_id: str = Field(
        default=THIS_COMPUTER, max_length=100, description="The computer that trains"
    )


class TuningSettings(TuningChoices):
    line_id: str
    project_id: str
    path: str = Field(description="Of the address for scripts, after the address of the API")
    missing: Sequence[str] = Field(description="What a person still has to say before a job starts")
    changed_at: UtcDatetime | None


def line_of(line_id: str) -> ModelLine:
    return registry.get(Projects).get_line(line_id)


def settings_of(line_id: str) -> TuningSettings:
    line = line_of(line_id)
    with db.read_session() as session:
        row = session.get(TuningLineRow, line_id)
    choices = (
        TuningChoices()
        if row is None
        else TuningChoices(
            names=row.names,
            written_by="model"
            if row.written_by == "model"
            else "people"
            if row.written_by
            else None,
            writer_model_id=row.writer_model_id,
            licence=row.licence,
            target_id=row.target_id,
        )
    )
    return TuningSettings(
        **choices.model_dump(),
        line_id=line_id,
        project_id=line.project_id,
        path=f"/api/openai/{line_id}",
        missing=_missing(choices),
        changed_at=row.changed_at if row else None,
    )


def _missing(choices: TuningChoices) -> Sequence[str]:
    missing = []
    if choices.written_by is None:
        missing.append("who wrote the answers in the files")
    if choices.written_by == "model" and not choices.writer_model_id:
        missing.append("which model wrote the answers")
    if not choices.licence.strip():
        missing.append("what allows the use of the data")
    return missing


def change(line_id: str, choices: TuningChoices) -> TuningSettings:
    line = line_of(line_id)
    for model_id in {*choices.names.values(), choices.writer_model_id}:
        if model_id:
            registry.get(Catalogue).get_model(model_id)  # raises when there is none
    by_model = choices.written_by == "model"
    values: dict[str, Any] = {
        "project_id": line.project_id,
        "names": dict(choices.names),
        "written_by": choices.written_by,
        "writer_model_id": choices.writer_model_id if by_model else None,
        "licence": " ".join(choices.licence.split()),
        "target_id": choices.target_id,
        "changed_at": utc_now(),
    }
    added = db.insert(TuningLineRow).values(line_id=line_id, **values)
    with db.session() as session:
        session.execute(added.on_conflict_do_update(index_elements=["line_id"], set_=values))
        registry.get(Security).audit.record(
            "api.tuning_settings_changed",
            "model_line",
            line_id,
            {
                "names": len(choices.names),
                "written_by": choices.written_by,
                "writer_model_id": values["writer_model_id"],
                "licence": str(values["licence"])[:300],
                "target_id": choices.target_id,
            },
            project_id=line.project_id,
            session=session,
        )
    return settings_of(line_id)


def forget(session: sa.orm.Session, project_id: str) -> None:
    session.execute(sa.delete(TuningLineRow).where(TuningLineRow.project_id == project_id))


def model_for(name: str, names: Mapping[str, str]) -> str:
    """The model here that a script means. Raises `RefusedOrderError` when nobody has said it."""
    if found := names.get(name):
        return found
    if name.startswith("ft:"):
        raise RefusedOrderError(
            "model",
            "A tuning job here begins with a base model, and not with a model that was tuned before.",
            "Name a base model. To go on from an earlier training, start it in the app.",
            "model_not_supported",
        )
    try:
        return registry.get(Catalogue).get_model(name).id
    except CatalogueError:
        raise RefusedOrderError(
            "model",
            f"Nobody has said yet which model here stands for “{name}”.",
            "Choose one in the app, under “API”, on the page “Tuning jobs”. Or write the ID of a model of the app.",
            "model_not_found",
        ) from None
