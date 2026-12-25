"""The digest of a row and of a whole version.

A row digest covers what a model learns and where that came from. It leaves out row IDs,
times and names of folders, so the same rows give the same digest after a new import.
The exact rules are in docs/decisions/E11.1.md. Changing them changes every digest, so
a change needs a new `SCHEMA` value.

The split is not part of the row digest. It belongs to a version, so a new split does not
rewrite the rows. The version digest covers it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable

from nx_engine.contracts.datasets import DatasetRow, NewRow, Preference, TeacherRecord
from nx_engine.modules.datasets.codec import message_record

SCHEMA = "nx.rows/v1"


def _model(teacher: TeacherRecord | None) -> list[str | None] | None:
    if teacher is None:
        return None
    return [
        teacher.model_id,
        teacher.provider,
        teacher.terms_version,
        teacher.prompt_version,
        teacher.approver,
        teacher.model_version,
        teacher.terms_name,
        teacher.approval_id,
    ]


def row_content(row: DatasetRow | NewRow) -> dict[str, object]:
    """The part of a row that its digest covers."""
    out: dict[str, object] = {
        "kind": row.kind.value,
        "messages": [message_record(m) for m in row.messages],
        "chosen": [message_record(m) for m in row.chosen],
        "rejected": [message_record(m) for m in row.rejected],
        # The same tools count as the same, however their JSON is written.
        "tools": None if row.tools is None else json.loads(row.tools),
        "category": row.category,
        "origin": row.origin.value,
        "purpose": row.purpose.value,
        "synthetic": row.synthetic,
        "written_by": row.written_by,
        "citations": [[c.chunk_digest, c.document_id, c.document_digest] for c in row.citations],
        "teacher": _model(row.teacher),
    }
    said = row.preference
    # Rows from before this field was there keep their digest.
    if said is not None and said != Preference():
        out["preference"] = [said.reason, said.mistake, said.harmful, _model(said.rejected_teacher)]
    return out


def content_digest(row: DatasetRow | NewRow) -> str:
    """SHA-256 over the canonical JSON of the row's content."""
    # JSON allows a lone surrogate, which UTF-8 does not. "surrogatepass" keeps such a
    # broken character apart from every other text instead of failing on it.
    text = json.dumps(row_content(row), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def version_digest(rows: Iterable[tuple[str, str]]) -> str:
    """SHA-256 over the digest and the split of each row, in order."""
    total = hashlib.sha256(f"{SCHEMA}\n".encode())
    for digest, split in rows:
        total.update(f"{digest} {split}\n".encode("ascii"))
    return total.hexdigest()
