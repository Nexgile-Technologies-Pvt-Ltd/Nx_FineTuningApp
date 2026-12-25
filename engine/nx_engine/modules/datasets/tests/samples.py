"""Made-up rows for the tests."""

from __future__ import annotations

import hashlib

from nx_engine.contracts.datasets import Citation, Message, NewRow, RowKind, RowOrigin

PROJECT = "01900000-0000-7000-8000-000000000001"
LINE = "01900000-0000-7000-8000-000000000011"


def passage(document: str, name: str) -> Citation:
    """A passage called `name` in a document. Two passages with the same name differ, unless
    the document is the same too."""
    return Citation(
        chunk_id=f"chunk-{document}-{name}",
        chunk_digest=hashlib.sha256(f"{document}/{name}".encode()).hexdigest(),
        document_id=f"document-{document}",
        document_name=f"Sample {document}.pdf",
        document_version="1",
        document_digest=hashlib.sha256(document.encode()).hexdigest(),
        folder="/Sample",
    )


def chat(question: str = "How long?", answer: str = "Ten days.", **changes: object) -> NewRow:
    values: dict[str, object] = {
        "kind": RowKind.CHAT,
        "messages": (
            Message(role="user", content=question),
            Message(role="assistant", content=answer),
        ),
        "origin": RowOrigin.TEACHER,
    }
    return NewRow(**(values | changes))  # type: ignore[arg-type]
