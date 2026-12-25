"""Made-up questions with the themes that were planted in them."""

from __future__ import annotations

import base64
import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from nx_engine.contracts.llm import EmbedResult
from nx_engine.fakes.catalogue import FakeCatalogue
from nx_engine.fakes.llm import FakeLlm
from nx_engine.modules.traces.grouping import Vectors

FILE = Path(__file__).parents[5] / "fixtures" / "traces" / "failure-themes.jsonl"


@dataclass(frozen=True, slots=True)
class Planted:
    question: str
    theme: str | None
    """None: it belongs to no theme."""
    vector: tuple[float, ...]


def planted(about: str) -> list[Planted]:
    found = []
    for line in FILE.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["about"] == about:
            vector = np.frombuffer(base64.b64decode(row["vector"]), np.int8)
            numbers = tuple(float(it) for it in vector)
            found.append(Planted(row["question"], row["theme"], numbers))
    return found


def vectors_of(rows: Sequence[Planted]) -> Vectors:
    return np.array([row.vector for row in rows], np.float32)


def landed_right(
    rows: Sequence[Planted], members: Sequence[Sequence[int]], others: Sequence[int]
) -> int:
    """Each theme belongs to one group: the largest one in which it has the most cases."""
    right = sum(rows[place].theme is None for place in others)
    taken = set()
    for places in members:
        for theme, count in Counter(rows[place].theme for place in places).most_common():
            if theme is not None and theme not in taken:
                taken.add(theme)
                right += count
                break
    return right


class PlantedLlm(FakeLlm):
    """Knows the vectors that the real embedding model made of the planted questions."""

    def __init__(self) -> None:
        super().__init__(FakeCatalogue())
        self.version = "1"
        self.vectors = {
            row.question: row.vector for about in ("insurance", "shop") for row in planted(about)
        }

    def embed(self, texts: Sequence[str], **options: Any) -> EmbedResult:
        assert options["local_only"] is True
        self.embedded.extend(texts)
        sample = super().embed([], **options)
        return EmbedResult(
            vectors=tuple(self.vectors[text] for text in texts),
            model_id=sample.model_id,
            model_version=self.version,
            dimensions=256,
            usage=sample.usage,
        )
