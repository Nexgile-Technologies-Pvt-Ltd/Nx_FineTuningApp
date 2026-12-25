"""A catalogue that takes newer lists. Every change in these lists is made up."""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nx_engine.contracts import router
from nx_engine.contracts.datasets import DatasetVersion, TeacherRecord, VersionState
from nx_engine.fakes.registry import sample_new_version
from nx_engine.modules.catalogue.check_sources import raw_catalogue
from nx_engine.modules.catalogue.records import Scope
from nx_engine.modules.catalogue.service import CatalogueService
from nx_engine.modules.catalogue.updates.records import Change, Item, ItemKind
from nx_engine.modules.catalogue.updates.signed import public_part, sign
from nx_engine.modules.catalogue.updates.watch import Taken, TermsWatch

from .support import CLAUDE, World

KEY = Ed25519PrivateKey.generate()
KEY_ID = "nx-sample"
CLAUDES = {"claude-fable-5-2", "claude-haiku-5-5", CLAUDE, "claude-sonnet-5-6"}

APACHE: Mapping[str, Any] = {
    "name": "Apache-2.0",
    "class": "permissive",
    "version": "2.0",
    "url": "https://www.apache.org/licenses/LICENSE-2.0",
    "read_on": "2026-12-25",
}
CLOSED: Mapping[str, Any] = {
    "name": "Sample Restricted Licence",
    "class": "unknown",
    "version": "sample-1",
    "url": "https://licences.example/sample",
    "read_on": "2027-01-10",
}
LIMITED: Mapping[str, Any] = {
    **CLOSED,
    "class": "conditional",
    "conditions": [
        {
            "id": "sample-limit",
            "text": "Made up: only below a sample size.",
            "source_url": "https://licences.example/sample",
        }
    ],
}


@dataclass
class ListOf:
    """The list of the app with a few made-up changes, and with a later day."""

    data: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(raw_catalogue()))

    def on(self, day: str, edition: int = 1) -> ListOf:
        self.data["released_on"], self.data["edition"] = day, edition
        return self

    def licence(self, model_id: str, licence: Mapping[str, Any]) -> ListOf:
        self._model(model_id)["weights_licence"] = dict(licence)
        return self

    def terms(self, key: str, **changes: Any) -> ListOf:
        self.data["terms"][key].update(changes)
        return self

    def retires(self, model_id: str, day: str | None) -> ListOf:
        self._model(model_id)["retires_on"] = {
            "value": day,
            "source_url": "https://provider.example/deprecations",
            "read_on": "2027-01-10",
        }
        return self

    def _model(self, model_id: str) -> dict[str, Any]:
        found: dict[str, Any] = next(m for m in self.data["models"] if m["id"] == model_id)
        return found

    def signed(self) -> bytes:
        return sign(json.dumps(self.data, ensure_ascii=False), KEY_ID, KEY)


class UpdatesWorld(World):
    def __init__(self) -> None:
        self.dataset_versions: list[DatasetVersion] = []
        self.targets: list[router.Target] = []
        self.published: list[tuple[str, dict[str, object]]] = []
        super().__init__()
        self.updates.open()

    def open(self) -> CatalogueService:
        parts: dict[str, Any] = {
            "datasets": lambda: SimpleNamespace(list_versions=lambda: tuple(self.dataset_versions)),
            "routes": lambda: SimpleNamespace(list_targets=lambda: list(self.targets)),
        }
        return CatalogueService(
            security=self.security,
            projects=self.projects,
            documents=self.documents,
            versions=self.registry,
            clock=lambda: self.now,
            keys=lambda: {KEY_ID: public_part(KEY)},
            publish=lambda topic, data: self.published.append((topic, dict(data))),
            **parts,
        )

    @property
    def updates(self) -> TermsWatch:
        return self.catalogue.updates

    def take(self, newer: ListOf) -> Taken:
        """A new list always arrives a little later than what was there before."""
        self.now += timedelta(hours=1)
        return self.updates.take(newer.signed())

    def the_change(self, newer: ListOf) -> tuple[Change, list[Item]]:
        """Take the list and return its only change."""
        (change,) = self.take(newer).changes
        return change, self.items(change)

    def items(self, change: Change) -> list[Item]:
        return next(items for one, items in self.updates.changes() if one.id == change.id)

    # --- what was there before -------------------------------------------------

    def version(self, run: str, base: str, line_id: str | None = None) -> str:
        """A version of a line of our own, registered now."""
        new = sample_new_version(run, line_id or self.line_ids[0])
        made = self.registry.register(replace(new, base=replace(new.base, model_id=base)))
        made = replace(made, registered_at=self.now)
        self.registry.versions[made.id] = made
        return made.id

    def dataset(self, teacher: str, line_id: str, terms: str = "effective 2025-06-17") -> str:
        number = len(self.dataset_versions) + 1
        made = DatasetVersion(
            id=f"dataset-version-{number}",
            dataset_id=f"dataset-{number}",
            dataset_name=f"SAMPLE questions {number}",
            number=number,
            state=VersionState.FROZEN,
            project_id=self.projects.lines[line_id].project_id,
            line_id=line_id,
            created_at=self.now,
            row_count=10,
            teachers=(
                TeacherRecord(
                    model_id=teacher, provider="sample", terms_version=terms, prompt_version=None
                ),
            ),
        )
        self.dataset_versions.append(made)
        return made.id

    def route(self, model_id: str, kind: router.ModelKind, line_id: str | None = None) -> str:
        made = router.Target(
            id=f"target-{len(self.targets) + 1}",
            name=f"SAMPLE route to {model_id}",
            kind=kind,
            model_id=model_id,
            line_id=line_id,
        )
        self.targets.append(made)
        return made.id

    def approve_everywhere(self, model_id: str = CLAUDE) -> None:
        self.approve(model_id, scope=Scope.workspace(), days=400)


def names(items: list[Item], kind: ItemKind = ItemKind.LINE) -> list[tuple[str, str]]:
    """The subject and the purpose of each item of a kind."""
    return [
        (item.affected.subject_id, item.affected.purpose.value)
        for item in items
        if item.affected.kind is kind
    ]
