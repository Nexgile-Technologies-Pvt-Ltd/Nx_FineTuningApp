"""The engine of scenario 11: `python engine.py`. `documents.ts` prepares what the scenario looks at.

It is the real engine: the documents, their passages, the dataset, the tests, the registry and the screens are what a
user has. Three things are played, because no computer that runs our tests has them:

- the models, which answer with the sentence of the document, except where a version should be wrong
- the training, see `tests/api/live.py`
- the document reader, an add-on of about 1 GB. A small one here takes the lines out of the made-up PDFs, each with its
  place on the page. With `NX_DOCUMENT_READER`, the real one reads them

One step is not built yet: a test case that comes from a dataset does not keep the text of its passage, so
`cases_with_passages` does that here.

It prints one line with its address, and then takes orders: `live <ID of a released version>`. It stops when its
standard input ends.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, BinaryIO
from unittest.mock import patch

from nx_engine.contracts.curation import Curation
from nx_engine.contracts.datasets import Datasets, Split
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.contracts.registry import Registry, VersionStatus
from nx_engine.contracts.sources import Box, PageMethod, PassageKind
from nx_engine.core import registry
from nx_engine.modules.evaluation import importing
from nx_engine.modules.sources import wiring
from nx_engine.modules.sources.parsers import ReadSettings
from nx_engine.modules.sources.parsing.docling import DoclingParser
from nx_engine.modules.sources.pdfium import open_pdf
from nx_engine.modules.sources.reading import PartDraft, PassageDraft, Reading, ReadPage, assemble
from tokenizers import Tokenizer, models, pre_tokenizers

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api"))
live = importlib.import_module("live")

WRONG = {
    "v1": re.compile(r"\bperiod in the .* \d\db\?"),
    "v2": re.compile(r"\bshare in the .* \d\db\?"),
}
"""The questions that a version gets wrong. Their answers stand on the second page of a document."""
FACT = re.compile(r"\b(The [^.\n]*?) is ([^.\n]*)\.")


class SampleModels:
    """Every made-up model has read the documents, so it knows their sentences."""

    def __init__(self) -> None:
        self.answers: dict[str, str] = {}

    def says(self, request: GenerateRequest) -> str:
        text = request.messages[-1].content
        if "pairs" in (request.response_schema or {}).get("properties", {}):
            return json.dumps({"pairs": self._pairs(text)})
        name = ""
        if request.version_id is not None:
            name = registry.get(Registry).get(request.version_id).name
        known = next(
            (answer for question, answer in self.answers.items() if question in text), None
        )
        if known is None:
            return str(live.answer(request))
        wrong = WRONG.get(name)
        return "Nobody has written that down." if wrong and wrong.search(text) else known

    def _pairs(self, text: str) -> list[dict[str, str]]:
        """One question for each sentence "The ... is ..."."""
        pairs = []
        for subject, value in FACT.findall(" ".join(text.split())):
            question = f"What is the {subject.removeprefix('The ')}?"
            self.answers[question] = f"{subject} is {value}."
            pairs.append({"kind": "fact", "question": question, "answer": self.answers[question]})
        return pairs


class LinesOfPdf:
    """Reads what `scenario_01/documents.py` draws. Large letters are headings, and a gap ends a paragraph."""

    def __init__(self, *_: object) -> None:
        pass

    def name(self, media_type: str) -> str:
        return "sample-reader 1"

    def close(self) -> None:
        pass

    def parse(
        self,
        file: BinaryIO,
        media_type: str,
        digest: str,
        settings: ReadSettings,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> Reading:
        drafts: list[PassageDraft] = []
        pages = []
        with open_pdf(file) as document:
            for number, page in enumerate(document, start=1):
                width, height = page.get_size()
                pages.append(ReadPage(number, width, height, PageMethod.TEXT_LAYER, 1.0))
                drafts += _passages(page.get_textpage(), number, width, height)
        return assemble(drafts, pages, parser=self.name(media_type), digest=digest)


def _passages(text: Any, number: int, width: float, height: float) -> list[PassageDraft]:
    drafts: list[PassageDraft] = []
    below = size = 0.0
    lines: list[str] = []
    for at in range(text.count_rects()):
        left, bottom, right, top = text.get_rect(at)
        words = " ".join(text.get_text_bounded(left, bottom, right, top).split())
        box = Box(left / width, 1 - top / height, right / width, 1 - bottom / height)
        is_next = drafts and below - top < 0.9 * (top - bottom) and abs(top - bottom - size) < 3
        if is_next:
            part = drafts[-1].parts[0]
            assert part.box is not None
            lines.append(words)
            part.text = " ".join(lines)
            part.box = Box(
                min(part.box.left, box.left),
                part.box.top,
                max(part.box.right, box.right),
                box.bottom,
            )
        else:
            level = 1 if top - bottom > 17 else 2 if top - bottom > 12.5 else None
            kind = PassageKind.PARAGRAPH if level is None else PassageKind.HEADING
            lines = [words]
            drafts.append(PassageDraft(kind, [PartDraft(number, box, words)], level=level))
        below, size = bottom, top - bottom
    return drafts


take_cases = importing.from_dataset


def cases_with_passages(
    datasets: Datasets, version_id: str, *, texts: Mapping[str, str] | None = None
) -> importing.Imported:
    """Until `evaluation` asks `curation` for the texts itself (dev172, #16), a case would only name its document."""
    curation = registry.get(Curation)
    ids = {
        citation.chunk_id
        for row in datasets.iter_rows(version_id, split=Split.TEST)
        for citation in row.citations
    }
    return take_cases(
        datasets,
        version_id,
        texts=texts or {chunk_id: curation.get_chunk(chunk_id).text for chunk_id in ids},
    )


def give_a_tokenizer(folder: Path) -> None:
    """One token for each word, for the chart of the lengths."""
    words = Tokenizer(models.WordLevel({"[UNK]": 0}, unk_token="[UNK]"))
    words.add_special_tokens(["<|start|>", "<|end|>"])
    words.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
    words.save(str(folder / "tokenizer.json"))
    template = (
        "{% for m in messages %}<|start|> {{ m.role }} {{ m.content }} <|end|>\n{% endfor %}"
        "{% if add_generation_prompt %}<|start|> assistant {% endif %}"
    )
    config = {"chat_template": template, "eos_token": "<|end|>"}
    (folder / "tokenizer_config.json").write_text(json.dumps(config), "utf-8")


def answer_users(version_id: str) -> None:
    """Makes a released version the live one. The router does that step by step, see scenario 7."""
    service = registry.get(Registry)
    version = service.get(version_id)
    service.set_status(
        version_id, VersionStatus.LIVE, reason="Sample", expected_revision=version.revision
    )


def main() -> None:
    catalogue_with_files = live.catalogue_with_files

    def catalogue(folder: Path) -> Any:
        made = catalogue_with_files(folder)
        for place in folder.iterdir():
            give_a_tokenizer(place)
        return made

    has_reader = bool(os.environ.get("NX_DOCUMENT_READER"))
    with (
        tempfile.TemporaryDirectory(prefix="nx é ", ignore_cleanup_errors=True) as folder,
        # A computer that runs tests may have no secret store.
        patch.dict(os.environ, NX_TEST_SECRET_STORE=f"file:{Path(folder) / 'secrets.json'}"),
        patch.object(live, "catalogue_with_files", catalogue),
        patch.object(importing, "from_dataset", cases_with_passages),
        patch.object(wiring, "DoclingParser", DoclingParser if has_reader else LinesOfPdf),
        live.running(
            Path(folder), says=SampleModels().says, real={"serving", "router", "curation"}
        ) as engine,
    ):
        print(json.dumps({"url": engine.url, "token": engine.token}), flush=True)
        for line in sys.stdin:
            answer_users(line.strip().removeprefix("live "))
            print("done", flush=True)


if __name__ == "__main__":
    main()
