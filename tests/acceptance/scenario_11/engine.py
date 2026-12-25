"""The engine of scenario 11: `python engine.py`. `documents.ts` prepares what the scenario looks at.

It is the real engine: the documents, their passages, the dataset, the tests, the registry and the screens are what a
user has. Two things are played, because no computer that runs our tests has them:

- the models, which answer with the sentence of the document, except where a version should be wrong
- the training, see `tests/api/live.py`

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
from pathlib import Path
from typing import Any
from unittest.mock import patch

from nx_engine.contracts.llm import GenerateRequest
from nx_engine.contracts.registry import Registry, VersionStatus
from nx_engine.core import registry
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

    with (
        tempfile.TemporaryDirectory(prefix="nx é ", ignore_cleanup_errors=True) as folder,
        # A computer that runs tests may have no secret store.
        patch.dict(os.environ, NX_TEST_SECRET_STORE=f"file:{Path(folder) / 'secrets.json'}"),
        patch.object(live, "catalogue_with_files", catalogue),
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
