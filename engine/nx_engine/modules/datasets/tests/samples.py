"""Made-up rows for the tests."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import TYPE_CHECKING

from nx_engine.contracts.curation import Chunk
from nx_engine.contracts.datasets import Citation, Message, NewRow, RowKind, RowOrigin
from nx_engine.fakes.curation import FakeCuration, make_chunk
from nx_engine.fakes.sources import Line
from nx_engine.modules.datasets.sources_of import citation_of

if TYPE_CHECKING:
    from nx_engine.modules.datasets.tests.conftest import World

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


def pairs_json(*pairs: tuple[str, str]) -> str:
    """What a teacher answers when it follows the asked form."""
    return json.dumps({"pairs": [{"kind": "fact", "question": q, "answer": a} for q, a in pairs]})


def cite(chunk: Chunk) -> Citation:
    return citation_of(chunk, None)


def fill(world: World, texts: Sequence[str], *, each: int = 2) -> list[Chunk]:
    """Put made-up documents into the stand-ins, `each` passages long."""
    chunks = []
    for start in range(0, len(texts), each):
        name = f"SAMPLE rules {start // each}.pdf"
        part = texts[start : start + each]
        document = world.sources.add(
            name, [Line(t) for t in part], project_id=PROJECT, folder="Rules"
        )
        chunks += [
            make_chunk(
                text,
                project_id=PROJECT,
                document_id=document.id,
                document_name=name,
                document_version=str(document.version),
                ordinal=index,
                heading_path=("Rules", f"Part {index}"),
                category_id="claims",
                category_name="Claims",
            )
            for index, text in enumerate(part)
        ]
    world.curation = FakeCuration(chunks)
    return chunks
