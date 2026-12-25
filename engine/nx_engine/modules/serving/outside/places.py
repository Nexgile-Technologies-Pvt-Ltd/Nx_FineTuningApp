"""The places that somebody has added, with their accounts.

A place counts for the whole workspace. Its secret lies in the secret store. Whoever adds a place
allows the connections to it, and sees their addresses before.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from pydantic import TypeAdapter
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.security import AuditCategory, EgressPurpose, Security
from nx_engine.contracts.serving import PlaceKind
from nx_engine.core.ids import new_id
from nx_engine.modules.serving.conversion import Sessions
from nx_engine.modules.serving.models import OutsideRow, PlaceRow
from nx_engine.modules.serving.outside import aws
from nx_engine.modules.serving.outside.base import PlaceError, PlaceNotFoundError
from nx_engine.modules.serving.outside.settings import (
    SETTINGS,
    AwsSettings,
    KubernetesSettings,
    PlaceSettings,
    SageMakerSettings,
)

SCREEN = "/serving/outside"
UNIT = "Bedrock custom model unit"
"""What Amazon Bedrock counts. It has a price for a minute, and in the price book for an hour.
https://docs.aws.amazon.com/bedrock/latest/userguide/import-model-calculate-cost.html"""
_NOTE = "The place"
_PROVIDERS = {
    PlaceKind.BEDROCK: "aws-bedrock",
    PlaceKind.SAGEMAKER: "aws-sagemaker",
    PlaceKind.KUBERNETES: "kubernetes",
}
_adapter: TypeAdapter[PlaceSettings] = SETTINGS


@dataclass(frozen=True, slots=True, kw_only=True)
class Place:
    id: str
    name: str
    settings: PlaceSettings
    created_at: datetime
    changed_at: datetime

    @property
    def kind(self) -> PlaceKind:
        return self.settings.kind

    @property
    def region(self) -> str:
        return self.settings.region

    @property
    def secret_name(self) -> str:
        return f"serving/{self.id}/key"

    @property
    def gpu(self) -> str:
        """What the price book has a price for."""
        if isinstance(self.settings, SageMakerSettings):
            return self.settings.instance
        if isinstance(self.settings, KubernetesSettings):
            return self.settings.gpu_name or "GPU"
        return UNIT

    @property
    def gpus(self) -> int:
        """So many of them for one copy. An instance of Amazon has one price with all its GPUs."""
        return self.settings.gpus if isinstance(self.settings, KubernetesSettings) else 1

    @property
    def price_path(self) -> str:
        return f"own_gpu:{_PROVIDERS[self.kind]}:{self.region}"


@dataclass(frozen=True, slots=True, kw_only=True)
class Address:
    """A computer that the app connects to for a place."""

    host: str
    port: int
    purpose: EgressPurpose
    is_internal: bool = False


def addresses(settings: PlaceSettings) -> Sequence[Address]:
    if isinstance(settings, AwsSettings):
        work, questions = aws.addresses(settings, settings.kind)
        return [
            *(_address(it, EgressPurpose.EXPORT) for it in work),
            _address(questions, EgressPurpose.MODEL_CALL),
        ]
    return [
        _address(settings.api, purpose, is_internal=True)
        for purpose in (EgressPurpose.EXPORT, EgressPurpose.MODEL_CALL)
    ]


def _address(url: str, purpose: EgressPurpose, *, is_internal: bool = False) -> Address:
    parts = urlsplit(url)
    return Address(
        host=parts.hostname or "",
        port=parts.port or 443,
        purpose=purpose,
        is_internal=is_internal,
    )


class Places:
    def __init__(
        self,
        session: Sessions,
        read_session: Sessions,
        security: Callable[[], Security],
        clock: Callable[[], datetime],
    ) -> None:
        self._session = session
        self._read_session = read_session
        self._security = security
        self._clock = clock

    def every(self) -> list[Place]:
        with self._read_session() as session:
            rows = session.scalars(select(PlaceRow).order_by(PlaceRow.created_at)).all()
        return [_place(row) for row in rows]

    def get(self, place_id: str) -> Place:
        with self._read_session() as session:
            row = session.get(PlaceRow, place_id)
        if row is None:
            raise PlaceNotFoundError("This place is not there any more.")
        return _place(row)

    def save(
        self, name: str, settings: PlaceSettings, secret: str | None, place_id: str | None = None
    ) -> Place:
        """Without `secret`, the one from before stays. Allows the connections of this place."""
        name = " ".join(name.split())
        old = self.get(place_id) if place_id else None
        if not name:
            raise PlaceError("A place needs a name.", next_step="Enter a name.")
        if any(it.name.casefold() == name.casefold() and it.id != place_id for it in self.every()):
            raise PlaceError(
                f"There is a place with the name “{name}” already.",
                next_step="Choose another name.",
            )
        if old and old.kind is not settings.kind:
            raise PlaceError(
                "A place cannot become one of another kind.", next_step="Add another place."
            )
        if old and _where(old.settings) != _where(settings) and (count := self._there(old.id)):
            raise PlaceError(
                f"{_copies(count)} still at “{old.name}”. With another address, the app would not "
                "find them again.",
                next_step="Remove the copies first, or add another place.",
            )
        self._security().residency.check(settings.region, f"The place “{name}”")
        now = self._clock()
        place = Place(
            id=old.id if old else new_id(),
            name=name,
            settings=settings,
            created_at=old.created_at if old else now,
            changed_at=now,
        )
        self._keep_secret(place, old, secret)
        if old:
            self._take_back(old)
        for it in addresses(settings):
            self._security().egress.allow(
                it.host, it.port, it.purpose, internal=it.is_internal, note=f"{_NOTE} “{name}”"
            )
        with self._session() as session:
            session.merge(
                PlaceRow(
                    id=place.id,
                    name=name,
                    settings=_adapter.dump_json(settings).decode(),
                    created_at=place.created_at,
                    changed_at=now,
                    changed_by=self._security().identity.current().id,
                )
            )
            self._record("serving.place_changed" if old else "serving.place_added", place, session)
        return place

    def _keep_secret(self, place: Place, old: Place | None, secret: str | None) -> None:
        settings, secrets = place.settings, self._security().secrets
        needs_one = not isinstance(settings, AwsSettings) or settings.key_id is not None
        if not needs_one:
            secrets.delete(place.secret_name)
            return
        given = (secret or "").strip()
        if given:
            secrets.put(
                place.secret_name, given, label=f"Key of “{place.name}”", screen_path=SCREEN
            )
            return
        had_one = old is not None and (
            not isinstance(old.settings, AwsSettings)
            or (isinstance(settings, AwsSettings) and old.settings.key_id == settings.key_id)
        )
        if not had_one:
            raise PlaceError(
                "The key of this place is missing.",
                next_step="Enter the token of the account."
                if place.kind is PlaceKind.KUBERNETES
                else "Enter the secret access key.",
            )

    def remove(self, place_id: str) -> None:
        place = self.get(place_id)
        if count := self._there(place_id):
            raise PlaceError(
                f"{_copies(count)} still at “{place.name}”, and without its account the app cannot remove "
                "them.",
                next_step="Remove the copies first.",
            )
        with self._session() as session:
            session.delete(session.get_one(PlaceRow, place_id))
            self._record("serving.place_removed", place, session)
        self._take_back(place)
        self._security().secrets.delete(place.secret_name)

    def _there(self, place_id: str) -> int:
        """How many copies are at this place."""
        with self._read_session() as session:
            found = session.scalar(
                select(func.count())
                .select_from(OutsideRow)
                .where(OutsideRow.place_id == place_id, OutsideRow.removed_at.is_(None))
            )
        return found or 0

    def _take_back(self, old: Place) -> None:
        """Close what this place had opened, unless another place needs it."""
        others = {
            (it.host, it.port, it.purpose)
            for place in self.every()
            if place.id != old.id
            for it in addresses(place.settings)
        }
        mine = {(it.host, it.port, it.purpose) for it in addresses(old.settings)} - others
        egress = self._security().egress
        for rule in list(egress.rules()):
            is_ours = (rule.host, rule.port, rule.purpose) in mine and rule.note.startswith(_NOTE)
            if is_ours and not rule.managed:
                egress.take_back(rule.id)

    def _record(self, action: str, place: Place, session: Session) -> None:
        self._security().audit.record(
            action,
            "serving_place",
            place.id,
            {"name": place.name, "kind": place.kind.value, "region": place.region},
            category=AuditCategory.POLICY_CHANGE,
            session=session,
        )


def _copies(count: int) -> str:
    return "One copy is" if count == 1 else f"{count} copies are"


def _where(settings: PlaceSettings) -> tuple[str, ...]:
    """What the app needs to find a copy again. The rest counts for new copies."""
    if isinstance(settings, KubernetesSettings):
        return settings.region, settings.namespace
    return settings.region, settings.bucket, settings.folder


def _place(row: PlaceRow) -> Place:
    return Place(
        id=row.id,
        name=row.name,
        settings=_adapter.validate_json(row.settings),
        created_at=row.created_at,
        changed_at=row.changed_at,
    )
