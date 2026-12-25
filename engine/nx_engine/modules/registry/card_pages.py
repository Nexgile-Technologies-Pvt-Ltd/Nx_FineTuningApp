"""One set of words for a card: on the screen, as a web page, as Markdown, as a line of a table
and in the template of a customer. An empty field says so."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape

from pydantic import Field

from nx_engine.contracts.registry import ScoreAgainst
from nx_engine.core.types import ContractModel
from nx_engine.modules.registry.cards import (
    CardKind,
    CardTeacher,
    CardTexts,
    DatasetCard,
    DocumentClass,
    InventoryRow,
    ModelCard,
)
from nx_engine.modules.registry.evidence_page import NOT_FILLED_IN, facts, note, page, table
from nx_engine.modules.registry.export_texts import folder_name, markdown_text

NOT_KNOWN = "Not known"
_MODEL = {
    "purpose": "Purpose",
    "limits": "Limits",
    "owner": "Owner",
    "risk_class": "Risk class",
    "model_name": "Model",
    "version": "Version",
    "state": "State",
    "task": "Task",
    "project": "Project",
    "business_unit": "Business unit",
    "version_id": "ID",
    "released": "Released",
    "release_reason": "Reason for the release",
    "tested_at": "Last test",
    "base_model": "Base model",
    "base_licence": "Licence of the base model",
    "base_revision": "Revision of the base model",
    "base_digest": "SHA-256 of its weights",
    "method": "Method",
    "precision": "Precision during training",
    "trained_at": "Trained",
    "registered_at": "In the registry since",
    "scores": "Scores of the last test",
    "settings": "Settings of the training",
    "datasets": "Datasets",
    "files": "Files",
    "teachers": "Models that wrote or scored the data",
}
_DATASET = {
    "purpose": "Purpose",
    "limits": "Limits",
    "owner": "Owner",
    "dataset_name": "Dataset",
    "version": "Version",
    "project": "Project",
    "version_id": "ID",
    "frozen_at": "Fixed since",
    "digest": "SHA-256 of all rows",
    "row_count": "Rows",
    "kinds": "Kind",
    "synthetic_count": "Synthetic rows",
    "accepted_overlaps": "Overlaps with test data that somebody accepted",
    "folders": "Folders",
    "documents": "Documents",
    "passages": "Passages",
    "rows_without_source": "Rows that name no document",
    "documents_class": "Who may see the documents",
    "used_by": "Model versions",
    "rows_by_split": "Rows by use",
    "rows_by_category": "Rows by category",
    "rows_by_check": "Check against the documents",
    "teachers": "Models that wrote or scored the data",
}
_AGAINST = {
    ScoreAgainst.SOURCE_TRUTH: "against the source documents",
    ScoreAgainst.REFERENCE: "against the reference model",
    ScoreAgainst.LIVE: "against the live version",
}
_SPLITS = {"train": "Training", "validation": "Validation", "test": "Test"}
_CHECKS = {
    "not_checked": "Not checked",
    "passed": "The documents support the answer",
    "failed": "The documents do not support the answer",
    "review": "Waits for a person",
    "unsure": "The check was not sure",
}
_KINDS = {"chat": "Conversations", "preference": "Pairs of a better and a worse answer"}
_CLASSES = {
    DocumentClass.EVERYONE: "Everyone may see all documents behind it",
    DocumentClass.RESTRICTED: "Restricted",
    DocumentClass.NOT_KNOWN: "Not known, so it counts as restricted",
}


class CardField(ContractModel):
    key: str
    label: str
    value: str | None
    """None for an empty field."""
    by_person: bool = False
    """A person wrote it. Everything else comes from the registry."""

    @property
    def text(self) -> str:
        return self.value or (NOT_FILLED_IN if self.by_person else NOT_KNOWN)


class CardTable(ContractModel):
    key: str
    label: str
    heads: list[str]
    rows: list[list[str]]
    none: str
    """What to say when there is no row."""

    @property
    def text(self) -> str:
        """One line for each row, for a template."""
        lines = [f"{first}: {', '.join(rest)}" if rest else first for first, *rest in self.rows]
        return "\n".join(lines) or self.none


class CardSection(ContractModel):
    title: str
    fields: list[CardField] = Field(default_factory=list)
    tables: list[CardTable] = Field(default_factory=list)


class CardPage(ContractModel):
    title: str
    subtitle: str
    file_stem: str
    """The name of a file with this card, without its ending."""
    sample_data: bool
    sections: list[CardSection]

    def values(self) -> dict[str, str]:
        """By the key of each field, for the template of a customer."""
        found: dict[str, str] = {}
        for section in self.sections:
            found |= {it.key: it.text for it in section.fields}
            found |= {it.key: it.text for it in section.tables}
        return found


# The words


def model_page(card: ModelCard) -> CardPage:
    release, number = card.release, int(card.version_name.removeprefix("v"))
    ended = (
        "" if release is None or release.ended_at is None else f", ended {day(release.ended_at)}"
    )
    return CardPage(
        title=f"{card.line_name}, {card.version_name}",
        subtitle=f"Model card, made {when(card.made_at)}",
        file_stem=f"model-card-{folder_name(card.line_name, number)}-{day(card.made_at)}",
        sample_data=card.sample_data,
        sections=[
            CardSection(title="Purpose and responsibility", fields=_texts(_MODEL, card.texts)),
            CardSection(
                title="The version",
                fields=[
                    _field(_MODEL, "model_name", card.line_name),
                    _field(_MODEL, "version", card.version_name),
                    _field(_MODEL, "state", card.state),
                    _field(_MODEL, "task", card.task),
                    _field(_MODEL, "project", card.project_name),
                    _field(_MODEL, "business_unit", card.business_unit),
                    _field(_MODEL, "version_id", card.version_id),
                    _field(
                        _MODEL,
                        "released",
                        "Not released"
                        if release is None
                        else f"{when(release.decided_at)} by {release.decided_by}{ended}",
                    ),
                    _field(
                        _MODEL,
                        "release_reason",
                        "Not released" if release is None else release.reason,
                    ),
                ],
            ),
            CardSection(
                title="Tests",
                fields=[_field(_MODEL, "tested_at", when_or(card.tested_at, "Never tested"))],
                tables=[
                    CardTable(
                        key="scores",
                        label=_MODEL["scores"],
                        heads=["Part of the test", "Passed", "Confidence interval", "Cases"],
                        rows=[
                            [
                                f"{it.name or 'All cases'}, {_AGAINST[it.against]}",
                                percent(it.value),
                                f"{percent(it.low)} to {percent(it.high)}",
                                f"{it.cases:,}",
                            ]
                            for it in card.scores
                        ],
                        none="This version was never tested.",
                    )
                ],
            ),
            CardSection(
                title="How it was made",
                fields=[
                    _field(_MODEL, "base_model", card.base_name),
                    _field(_MODEL, "base_licence", _licence(card)),
                    _field(_MODEL, "base_revision", card.base_revision),
                    _field(_MODEL, "base_digest", card.base_digest),
                    _field(_MODEL, "method", card.method),
                    _field(_MODEL, "precision", card.precision),
                    _field(_MODEL, "trained_at", when_or(card.trained_at, None)),
                    _field(_MODEL, "registered_at", when(card.registered_at)),
                ],
                tables=[
                    CardTable(
                        key="settings",
                        label=_MODEL["settings"],
                        heads=["Setting", "Value"],
                        rows=[[k.replace("_", " "), str(v)] for k, v in card.settings.items()],
                        none="No settings are known.",
                    )
                ],
            ),
            CardSection(
                title="Data",
                tables=[
                    CardTable(
                        key="datasets",
                        label=_MODEL["datasets"],
                        heads=["Dataset", "Used for", "Rows"],
                        rows=[
                            [
                                it.name or "A dataset that cannot be read",
                                it.role,
                                NOT_KNOWN if it.row_count is None else f"{it.row_count:,}",
                            ]
                            for it in card.datasets
                        ],
                        none="Nobody said what this version was trained on.",
                    ),
                    _teachers(card.teachers),
                ],
            ),
            CardSection(
                title="Files",
                tables=[
                    CardTable(
                        key="files",
                        label=_MODEL["files"],
                        heads=["File", "Bytes", "SHA-256"],
                        rows=[[it.name, f"{it.size_bytes:,}", it.sha256] for it in card.files],
                        none="It has no files.",
                    )
                ],
            ),
        ],
    )


def dataset_page(card: DatasetCard) -> CardPage:
    allowed = _CLASSES[card.documents_class]
    if card.documents_class is DocumentClass.RESTRICTED:
        groups, people = card.allowed_groups or 0, card.allowed_people or 0
        allowed += (
            f" to {_count(groups, 'group', 'groups')} and {_count(people, 'person', 'people')}"
        )
    return CardPage(
        title=f"{card.name}, version {card.number}",
        subtitle=f"Dataset card, made {when(card.made_at)}",
        file_stem=f"dataset-card-{folder_name(card.name, card.number)}-{day(card.made_at)}",
        sample_data=card.sample_data,
        sections=[
            CardSection(title="Purpose and responsibility", fields=_texts(_DATASET, card.texts)),
            CardSection(
                title="The dataset",
                fields=[
                    _field(_DATASET, "dataset_name", card.name),
                    _field(_DATASET, "version", str(card.number)),
                    _field(_DATASET, "project", card.project_name),
                    _field(_DATASET, "version_id", card.version_id),
                    _field(
                        _DATASET,
                        "frozen_at",
                        when_or(card.frozen_at, None if card.is_frozen else "Still a draft"),
                    ),
                    _field(_DATASET, "digest", card.digest),
                ],
            ),
            CardSection(
                title="Rows",
                fields=[
                    _field(_DATASET, "row_count", f"{card.row_count:,}"),
                    _field(_DATASET, "kinds", ", ".join(_KINDS.get(it, it) for it in card.kinds)),
                    _field(_DATASET, "synthetic_count", _number(card.synthetic_count)),
                    _field(
                        _DATASET,
                        "accepted_overlaps",
                        _number(card.accepted_overlaps),
                    ),
                ],
                tables=[
                    _numbers("rows_by_split", "Use", card.rows_by_split, _SPLITS),
                    _numbers("rows_by_category", "Category", card.rows_by_category, {}),
                    _numbers("rows_by_check", "Result", card.rows_by_check, _CHECKS),
                ],
            ),
            CardSection(
                title="Where it comes from",
                fields=[
                    _field(_DATASET, "folders", f"{card.folders:,}"),
                    _field(_DATASET, "documents", f"{card.documents:,}"),
                    _field(_DATASET, "passages", f"{card.passages:,}"),
                    _field(
                        _DATASET,
                        "rows_without_source",
                        f"{card.rows_without_source:,}",
                    ),
                    _field(_DATASET, "documents_class", allowed),
                ],
                tables=[_teachers(card.teachers)],
            ),
            CardSection(
                title="Models that were trained on it",
                tables=[
                    CardTable(
                        key="used_by",
                        label=_DATASET["used_by"],
                        heads=["Model version"],
                        rows=[[it] for it in card.used_by],
                        none="No model version was trained on it.",
                    )
                ],
            ),
        ],
    )


def _texts(words: Mapping[str, str], texts: CardTexts) -> list[CardField]:
    """A dataset has no risk class. That belongs to a model and its use."""
    return [
        CardField(key=key, label=words[key], value=value, by_person=True)
        for key, value in texts.model_dump().items()
        if key in words
    ]


def _field(words: Mapping[str, str], key: str, value: str | None) -> CardField:
    return CardField(key=key, label=words[key], value=value or None)


def _count(number: int, one: str, many: str) -> str:
    return f"{number:,} {one if number == 1 else many}"


def _licence(card: ModelCard) -> str | None:
    return None if card.base_licence == "unknown" else card.base_licence


def _teachers(teachers: Sequence[CardTeacher]) -> CardTable:
    return CardTable(
        key="teachers",
        label=_MODEL["teachers"],
        heads=["Model", "Version of its terms"],
        rows=[[it.name, it.terms_version or NOT_KNOWN] for it in teachers],
        none="No model wrote or scored the data.",
    )


def _numbers(key: str, head: str, counts: Mapping[str, int], words: Mapping[str, str]) -> CardTable:
    return CardTable(
        key=key,
        label=_DATASET[key],
        heads=[head, "Rows"],
        rows=[
            # The name of a category stays as the customer wrote it.
            [words.get(name, name.replace("_", " ")), f"{count:,}"]
            for name, count in counts.items()
        ],
        none="Not known.",
    )


def _number(value: int | None) -> str | None:
    return None if value is None else f"{value:,}"


def percent(share: float) -> str:
    return f"{share * 100:.1f}%"


def day(at: datetime) -> str:
    return f"{at.astimezone(UTC):%Y-%m-%d}"


def when(at: datetime) -> str:
    return f"{at.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


def when_or(at: datetime | None, other: str | None) -> str | None:
    return other if at is None else when(at)


# Files

_SAMPLE = "This card holds made-up sample data."


def html(found: CardPage) -> str:
    return page(found.title, _html(found))


def _html(found: CardPage) -> Iterator[str]:
    yield f"<h1>{escape(found.title)}</h1>"
    yield f'<p class="quiet">{escape(found.subtitle)}</p>'
    if found.sample_data:
        yield note("Sample data", _SAMPLE)
    for section in found.sections:
        yield f"<h2>{escape(section.title)}</h2>"
        if section.fields:
            yield facts(*((it.label, it.text) for it in section.fields))
        for it in section.tables:
            yield f"<h3>{escape(it.label)}</h3>"
            yield table(it.heads, it.rows) if it.rows else f"<p>{escape(it.none)}</p>"


def markdown(found: CardPage) -> str:
    return "\n".join(_markdown(found)) + "\n"


def _markdown(found: CardPage) -> Iterator[str]:
    yield f"# {markdown_text(found.title)}"
    yield f"\n{markdown_text(found.subtitle)}"
    if found.sample_data:
        yield f"\n**{_SAMPLE}**"
    for section in found.sections:
        yield f"\n## {section.title}\n"
        for field in section.fields:
            yield f"- **{field.label}:** {markdown_text(field.text)}"
        for it in section.tables:
            yield f"\n### {it.label}\n"
            if not it.rows:
                yield it.none
                continue
            yield _line(head or "Name" for head in it.heads)
            yield _line("---" for _ in it.heads)
            yield from (_line(map(markdown_text, row)) for row in it.rows)


def _line(cells: Iterable[str]) -> str:
    return "| " + " | ".join(cells) + " |"


# The list of all models


@dataclass(frozen=True, slots=True)
class Column:
    key: str
    label: str
    text: Callable[[InventoryRow], str]


def _share(row: InventoryRow) -> str:
    if row.test_share is None or row.test_low is None or row.test_high is None:
        return "Never tested"
    return (
        f"{percent(row.test_share)} ({percent(row.test_low)} to {percent(row.test_high)}) "
        f"of {row.test_cases or 0:,} cases"
    )


COLUMNS = (
    Column("model", "Model", lambda it: it.model),
    Column("version", "Version", lambda it: it.version),
    Column("status", "Status", lambda it: it.status),
    Column("owner", "Owner", lambda it: it.owner),
    Column("risk_class", "Risk class", lambda it: it.risk_class or NOT_FILLED_IN),
    Column("tested_at", "Last test", lambda it: when_or(it.tested_at, "Never tested") or ""),
    Column("test_result", "Result of the last test", _share),
    Column("purpose", "Purpose", lambda it: it.purpose or NOT_FILLED_IN),
    Column("project", "Project", lambda it: it.project or NOT_KNOWN),
    Column("business_unit", "Business unit", lambda it: it.business_unit or NOT_KNOWN),
    Column("traffic_percent", "Share of the traffic", lambda it: f"{it.traffic_percent}%"),
    Column("first_live_at", "First live", lambda it: when_or(it.first_live_at, "Never live") or ""),
    Column(
        "last_live_until",
        "Last live until",
        lambda it: (
            when_or(it.last_live_until, "Is live" if it.first_live_at else "Never live") or ""
        ),
    ),
    Column("released_by", "Released by", lambda it: it.released_by or "Not released"),
    Column("base_model", "Base model", lambda it: it.base_model),
    Column(
        "base_licence",
        "Licence of the base model",
        lambda it: NOT_KNOWN if it.base_licence == "unknown" else it.base_licence,
    ),
    Column("method", "Method", lambda it: it.method),
    Column("version_id", "ID", lambda it: it.version_id),
)


def fields_for(kind: CardKind) -> Mapping[str, str]:
    """The key and the name of each field that a template can hold."""
    if kind is CardKind.INVENTORY:
        return {it.key: it.label for it in COLUMNS}
    return _MODEL if kind is CardKind.MODEL else _DATASET


def inventory_csv(rows: Iterable[InventoryRow]) -> str:
    return csv_text([it.label for it in COLUMNS], ([c.text(row) for c in COLUMNS] for row in rows))


def csv_text(heads: Sequence[str], rows: Iterable[Sequence[str]], *, delimiter: str = ",") -> str:
    """With a mark at the start, so that Excel reads it as UTF-8."""
    out = io.StringIO()
    writer = csv.writer(out, delimiter=delimiter)
    writer.writerow([plain_cell(it) for it in heads])
    writer.writerows([plain_cell(it) for it in row] for row in rows)
    return "\ufeff" + out.getvalue()


_FORMULA = (*"=+-@\t\r\n", *"\uff1d\uff0b\uff0d\uff20")
"""The last four are the wide forms of the first four. The list is the one of OWASP."""


def plain_cell(value: str) -> str:
    """A spreadsheet runs a cell that starts with one of these as a formula. Names come from
    people and from outside. The quote makes it plain text."""
    return f"'{value}" if value.startswith(_FORMULA) else value
