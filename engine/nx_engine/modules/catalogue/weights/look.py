"""Looks at a model before anything is loaded: which files, which licence, and may it be used?"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from nx_engine.contracts.catalogue import (
    Fact,
    Licence,
    LicenceClass,
    LicenceCondition,
    ModelArchitecture,
    ModelEntry,
    ModelGap,
    ModelKind,
    ModelUse,
)
from nx_engine.modules.catalogue.weights.choice import (
    CONFIG,
    INDEX,
    TOKENIZER_SETTINGS,
    LeftOut,
    SourceFile,
    choose,
    is_licence,
    weight_files,
)
from nx_engine.modules.catalogue.weights.content import as_text, read_json
from nx_engine.modules.catalogue.weights.licences import LicenceFound, find_licence, read_card
from nx_engine.modules.catalogue.weights.settings import Shape, check_settings, gaps
from nx_engine.modules.catalogue.weights.source import Snapshot, Source, with_sizes

CARD = "README.md"


@dataclass(frozen=True, slots=True, kw_only=True)
class Look:
    """A model that can be used, as far as its small files tell."""

    files: tuple[SourceFile, ...]
    left_out: tuple[LeftOut, ...]
    licence: LicenceFound
    shape: Shape
    gaps: tuple[ModelGap, ...]
    use: ModelUse

    @property
    def size(self) -> int:
        return sum(file.size or 0 for file in self.files)

    @property
    def warnings(self) -> tuple[str, ...]:
        found = []
        if any(file.size is None for file in self.files):
            found.append("The address does not say how large every file is.")
        if any(file.sha256 is None and file.git_id is None for file in self.files):
            found.append(
                "The source names no digest for some files. The app cannot prove that nothing "
                "changed on the way, and compares them from then on."
            )
        if ModelGap.TOKENIZER in self.gaps:
            found.append(
                "The tokenizer files are missing. The model cannot be trained until you add them."
            )
        if ModelGap.CHAT_TEMPLATE in self.gaps:
            found.append("The model has no chat template. It cannot be trained until you add one.")
        return tuple(found)


def look_at(source: Source, *, read_on: date, said: str | None = None) -> Look:
    """Read the small files. Raises a `ModelFilesError` when the model cannot be used."""
    names = [file.name for file in source.files]

    def json_of(name: str) -> dict[str, Any]:
        return read_json(as_text(source.small(name), name), name) if name in names else {}

    index = json_of(INDEX) if INDEX in names else None
    taken, left_out = choose(names, weight_files(names, index))
    shape = check_settings(json_of(CONFIG), embedding="modules.json" in names)
    missing = gaps(frozenset(taken), json_of(TOKENIZER_SETTINGS))
    card: Mapping[str, Any] = source.card if isinstance(source, Snapshot) else {}
    if not card and CARD in names:
        card = read_card(as_text(source.small(CARD), CARD))
    texts = [(name, as_text(source.small(name), name)) for name in taken if is_licence(name)]
    if "modules.json" in names:
        use = ModelUse.EMBEDDING
    else:
        use = ModelUse.PRETRAINED if ModelGap.CHAT_TEMPLATE in missing else ModelUse.CHAT
    return Look(
        files=tuple(with_sizes(source, taken)),
        left_out=tuple(left_out),
        licence=find_licence(
            texts,
            card,
            link=source.link,
            commit=source.commit if isinstance(source, Snapshot) else None,
            read_on=read_on,
            said=said,
        ),
        shape=shape,
        gaps=missing,
        use=use,
    )


# --- an imported model as an entry of the catalogue ------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Record:
    """What the catalogue keeps about a model that the user imported."""

    model_id: str
    name: str
    use: ModelUse
    publisher: str | None
    repository: str | None
    revision: str
    link: str
    """In front of a file name it gives the page of that file. Empty for a folder."""

    address_id: str | None
    """Where it can be loaded again. None for a folder."""

    read_on: date
    licence: Licence | None
    licence_note: str
    shape: Shape
    parameters: int | None = None
    download_bytes: int | None = None

    def to_entry(self) -> ModelEntry:
        config = f"{self.link}{CONFIG}" if self.link else None

        def fact[T](value: T | None, link: str | None, note: str) -> Fact[T]:
            return Fact(value=value, source_url=link, read_on=self.read_on, note=note)

        shape = self.shape
        numbers = (
            shape.layers,
            shape.hidden_size,
            shape.attention_heads,
            shape.key_value_heads,
            shape.intermediate_size,
            shape.vocabulary_size,
        )
        architecture = None
        if all(number is not None for number in numbers):
            layers, hidden, heads, key_values, inner, words = (n or 0 for n in numbers)
            architecture = ModelArchitecture(
                name=shape.name,
                layers=layers,
                hidden_size=hidden,
                attention_heads=heads,
                key_value_heads=key_values,
                intermediate_size=inner,
                vocabulary_size=words,
                source_url=config or "",
                read_on=self.read_on,
            )
        counted = fact(self.parameters, None, "Counted from the safetensors files.")
        return ModelEntry(
            id=self.model_id,
            name=self.name,
            kind=ModelKind.IMPORTED,
            use=self.use,
            publisher=fact(self.publisher, None, "The name of the account that offers the model.")
            if self.publisher
            else Fact(note="Imported from a folder, which does not name the publisher."),
            origin_country=Fact(note="Nobody has checked this for an imported model."),
            parameters=counted,
            active_parameters=Fact(note="The settings file does not say how many are in use.")
            if shape.experts
            else counted,
            context_length=fact(shape.context_length, config, "From its settings file."),
            download_bytes=fact(self.download_bytes, None, "The size of the safetensors files."),
            architecture=architecture,
            weights_licence=self.licence,
            repository=self.repository,
            revision=self.revision,
        )

    def to_json(self) -> dict[str, Any]:
        licence = self.licence
        return {
            "model_id": self.model_id,
            "name": self.name,
            "use": self.use.value,
            "publisher": self.publisher,
            "repository": self.repository,
            "revision": self.revision,
            "link": self.link,
            "address_id": self.address_id,
            "read_on": self.read_on.isoformat(),
            "licence": licence
            and {
                "name": licence.name,
                "class": licence.licence_class.value,
                "version": licence.version,
                "url": licence.url,
                "read_on": licence.read_on.isoformat(),
                "summary": licence.summary,
                "conditions": [[c.id, c.text, c.source_url] for c in licence.conditions],
            },
            "licence_note": self.licence_note,
            "shape": {name: getattr(self.shape, name) for name in Shape.__dataclass_fields__},
            "parameters": self.parameters,
            "download_bytes": self.download_bytes,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Record:
        raw = data["licence"]
        licence = raw and Licence(
            name=raw["name"],
            licence_class=LicenceClass(raw["class"]),
            version=raw["version"],
            url=raw["url"],
            read_on=date.fromisoformat(raw["read_on"]),
            summary=raw["summary"],
            conditions=_conditions(raw["conditions"]),
        )
        return cls(
            model_id=data["model_id"],
            name=data["name"],
            use=ModelUse(data["use"]),
            publisher=data["publisher"],
            repository=data["repository"],
            revision=data["revision"],
            link=data["link"],
            address_id=data["address_id"],
            read_on=date.fromisoformat(data["read_on"]),
            licence=licence,
            licence_note=data["licence_note"],
            shape=Shape(**data["shape"]),
            parameters=data["parameters"],
            download_bytes=data["download_bytes"],
        )


def _conditions(raw: Sequence[Sequence[str]]) -> tuple[LicenceCondition, ...]:
    return tuple(LicenceCondition(id=i, text=text, source_url=link) for i, text, link in raw)
