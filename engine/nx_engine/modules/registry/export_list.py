"""``export.json``: what is in an export, with the digest of each file (REG-9).

The format is open. docs/decisions/E17.6.md describes it. A field that a reader does not know
is ignored. A change that an older reader would misunderstand gets a new ``FORMAT``.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

from pydantic import Field

from nx_engine.contracts.registry import DatasetRole, Method, VersionOrigin
from nx_engine.core.types import ContractModel

FORMAT = "nx.export/v1"


class FileKind(StrEnum):
    ADAPTER = "adapter"
    MODEL = "model"
    BASE = "base"
    DATASET = "dataset"
    TESTS = "tests"
    EVALUATION = "evaluation"
    SETTINGS = "settings"
    GUIDE = "guide"


class ListedFile(ContractModel):
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)
    kind: FileKind


class ListedBase(ContractModel):
    model_id: str
    name: str
    revision: str
    digest: str
    """One SHA-256 over all its safetensors files."""
    licence: str
    repository: str | None
    """On Hugging Face. ``null`` for a model that came from a folder."""


class ListedTeacher(ContractModel):
    model_id: str
    name: str
    terms_version: str | None


class ListedVersion(ContractModel):
    id: str
    line_name: str
    number: int
    run_id: str
    origin: VersionOrigin
    method: Method
    base: ListedBase
    owner_name: str
    teachers: list[ListedTeacher]
    settings: dict[str, str | int | float | bool | None]
    precision: str | None
    trained_at: datetime | None
    note: str | None
    files: dict[str, str]
    """The name of each file of the version, and where it is in the export."""


class ListedSignature(ContractModel):
    """Ed25519 over the text of ``statement``. docs/decisions/E17.5.md says what it covers."""

    statement: str
    signature: str
    public_key: str


class ListedDataset(ContractModel):
    version_id: str
    name: str
    number: int
    role: DatasetRole
    digest: str
    row_count: int
    folder: str | None
    """``null`` when the rows are not in the export."""
    rows_left_out: int = 0
    """Rows that are blind test cases now."""


class ListedTests(ContractModel):
    test_set_id: str
    name: str
    version: int
    path: str | None
    open_cases: int
    blind_cases: int
    has_blind_cases: bool
    """The blind cases are in the file, so they do not count as blind any more."""


class ListedLicence(ContractModel):
    applies_to: str
    name: str
    version: str
    url: str
    read_on: date
    """The day on which the terms were read for the catalogue."""
    summary: str
    conditions: list[str]


class NotInExport(ContractModel):
    what: str
    reason: str


class ExportList(ContractModel):
    format: str
    made_at: datetime
    made_with: str
    sample_data: bool
    """True when something in it is made up."""
    version: ListedVersion
    signature: ListedSignature | None
    datasets: list[ListedDataset]
    tests: list[ListedTests]
    licences: list[ListedLicence]
    left_out: list[NotInExport]
    files: list[ListedFile]
