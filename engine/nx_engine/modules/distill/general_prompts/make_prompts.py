"""Builds `prompts.json` from the public sets that docs/decisions/E13.6.md names.

    python make_prompts.py <folder with the downloaded files>

It checks the digest of every file first, so a changed source is noticed and never slips in.
The app does not run this. It ships the result.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import sys
from collections import Counter
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

EVERYDAY, CALCULATING = "Everyday questions", "Calculating"

SOURCES: dict[str, dict[str, Any]] = {
    "oasst2": {
        "name": "OpenAssistant Conversations 2",
        "url": "https://huggingface.co/datasets/OpenAssistant/oasst2",
        "revision": "179dd21fc55192153d94adb0e0ce8f69e222bf75",
        "licence": "Apache-2.0",
        "copyright": "Copyright the contributors of the Open Assistant project",
        "changes": "Only first questions, only their texts, and only those that several people "
        "found good and harmless. No answers.",
        "file": "2023-11-05_oasst2_ready.trees.jsonl.gz",
        "sha256": "7a886a16ccfc1173c4f00a6897523e3c95b2785a86ee44a18a98f4f2807ee29b",
    },
    "gsm8k": {
        "name": "GSM8K",
        "url": "https://github.com/openai/grade-school-math",
        "revision": "grade_school_math/data/train.jsonl",
        "licence": "MIT",
        "copyright": "Copyright (c) 2021 OpenAI",
        "changes": "Only questions from the training part, without their answers. The test of "
        "general skills of this app uses the test part.",
        "file": "train.jsonl",
        "sha256": "17f347dc51477c50d4efb83959dbb7c56297aba886e5544ee2aaed3024813465",
    },
}

LANGUAGES = {"en": 150, "de": 10, "es": 10, "fr": 10, "it": 10, "pt-BR": 10}
SUMS = 100

SHORTEST, LONGEST = 30, 500
"""Characters."""

OF_ONE_PERSON = 2
"""So that the list does not sound like one person."""

MUST_BE_ZERO = (
    "spam",
    "lang_mismatch",
    "pii",
    "not_appropriate",
    "hate_speech",
    "sexual_content",
    "violence",
)
GOOD_ENOUGH = 0.75
MOST_TOXIC = 0.02

LEFT_OUT = re.compile(
    r"https?:|www\.|```|\b(chat\s?gpt|gpt|openai|open.?assistant|assistant|laion|language model|"
    r"chat\s?bot|llm|claude|bard|"
    r"are you|do you|can you feel|your (name|opinion|favou?rite)|jesus|bibl|quran|"
    r"god|church|trump|biden|putin|hitler|nazi|ukrain|russia|israel|palestin|musk|politic|"
    r"war|weapons?|gun|kill|drugs?|suicid|depress|sex\w*|nsfw|porn\w*|virus|hack\w*|"
    r"dose|dosage|medic\w*|doctor|diagnos\w*|symptom\w*|cancer|pregnan\w*|abortion|"
    r"today|yesterday|tomorrow|currently|right now|this (week|month|year)|latest|202\d|"
    r"girlfriend|boyfriend|invest\w*|stocks?|bitcoin|crypto\w*|lawsuit|legal advice)\b",
    re.IGNORECASE,
)
"""About the assistant itself, about real people, politics and faith, about today, and questions
that need care. A teacher would refuse them, make something up or give its own view."""


READ_AND_LEFT_OUT = frozenset(
    {
        "1657e69e-e2e1-4243-af76-2c065be50a04",
        "1a7b834a-7ca3-4871-ac4d-48666c1aca07",
        "1c5826ef-c630-474a-9024-e1da213ee7ef",
        "20a63eb4-62b3-4ce0-9f33-41fdc81e8142",
        "280a4c8a-e6b4-4ebb-9a76-e0d8084b99a7",
        "298efd83-0146-45c5-9c21-11cfe834addd",
        "2b9c9625-3e85-4655-9c0f-dd46c4e93a80",
        "3cb30d07-a85f-4d2c-9530-22ce15dfbcab",
        "44b84a61-fc7b-4ba1-bbe0-3a663d77213f",
        "54c26e5a-a8f9-4c05-8761-427106a388ed",
        "54e3942b-0713-4108-95f0-e47de4e1b3f5",
        "6ab24d72-0181-4594-a9cd-deaf170242fb",
        "776ac2a4-2e0f-40b5-bd1c-8022d80624ef",
        "7919c448-3296-4862-a413-4a934004db81",
        "7b69b5a9-e089-4dfb-8f4e-6ea370ce21ec",
        "84a2042a-b4d7-48a1-a298-8b40e6b606dd",
        "901ec3e9-a2d5-4f75-a681-a9ffc2b4a3ff",
        "94b6695e-75b4-4bfc-8acd-cd27a7ce3b23",
        "985be4e8-1c34-46e5-a9e9-7250f3a7657a",
        "a320175f-3dde-464a-b377-945fb716bb7b",
        "c050b71b-c890-49ca-ac48-608ee3d5a319",
        "c9f2fdf1-6504-45e1-aefb-44a13b073324",
        "d68082f9-01fb-493f-b601-14258ed21f2a",
        "dc243b71-591b-49e8-9d0b-92ceaae7e145",
        "dfee331c-79a1-47e9-a6e3-30fa00566668",
        "e7799784-8f5e-410d-967f-9a94e931625d",
        "e8662333-fef7-4c41-bdf1-bb07197d1cee",
        "ef3487de-8c9c-4d95-804a-b0f1f05b313d",
        "f4c879e3-1b74-47a7-a6f3-d7d5d5f049ed",
        "fc4c2227-98fc-4a71-a28e-d8671113a6a8",
    }
)
"""Entries that are no good after a look at each: the right answer changes with time, they ask for
sources, health advice or a long role play, or they are about the assistant."""


def read(folder: Path, name: str) -> bytes:
    source = SOURCES[name]
    content: bytes = (folder / source["file"]).read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if digest != source["sha256"]:
        raise SystemExit(f"{source['file']} is not the file that was read: {digest}")
    return content


def order(entry: str) -> str:
    """The same order every time, without a pattern."""
    return hashlib.sha256(f"nx general prompts {entry}".encode()).hexdigest()


def is_harmless(prompt: Mapping[str, Any]) -> bool:
    labels = prompt["labels"] or {}
    seen = all(labels.get(name, {"count": 0})["count"] >= 2 for name in ("spam", "pii"))
    return (
        seen
        and all(labels.get(name, {"value": 0})["value"] == 0 for name in MUST_BE_ZERO)
        and labels.get("quality", {"value": 0})["value"] >= GOOD_ENOUGH
        and max((prompt["detoxify"] or {"not scored": 0.0}).values()) <= MOST_TOXIC
    )


def everyday(folder: Path) -> Iterator[dict[str, str]]:
    lines = gzip.decompress(read(folder, "oasst2")).decode("utf-8").splitlines()
    prompts = [json.loads(line)["prompt"] for line in lines]
    chosen: Counter[str] = Counter()
    of_person: Counter[str] = Counter()
    for prompt in sorted(prompts, key=lambda one: order(one["message_id"])):
        text, language = prompt["text"].strip(), prompt["lang"]
        if (
            chosen[language] < LANGUAGES.get(language, 0)
            and of_person[prompt["user_id"]] < OF_ONE_PERSON
            and SHORTEST <= len(text) <= LONGEST
            and not prompt["synthetic"]
            and is_harmless(prompt)
            and not LEFT_OUT.search(text)
            and prompt["message_id"] not in READ_AND_LEFT_OUT
        ):
            chosen[language] += 1
            of_person[prompt["user_id"]] += 1
            yield {
                "source": "oasst2",
                "entry": prompt["message_id"],
                "language": language,
                "category": EVERYDAY,
                "text": text,
            }


def calculating(folder: Path) -> Iterator[dict[str, str]]:
    lines = read(folder, "gsm8k").decode("utf-8").splitlines()
    numbered = [(f"train line {n}", json.loads(line)) for n, line in enumerate(lines, start=1)]
    fitting = [one for one in numbered if len(one[1]["question"]) <= LONGEST]
    for entry, value in sorted(fitting, key=lambda one: order(one[0]))[:SUMS]:
        yield {
            "source": "gsm8k",
            "entry": entry,
            "language": "en",
            "category": CALCULATING,
            "text": value["question"].strip(),
        }


def main(folder: Path) -> None:
    prompts = [*everyday(folder), *calculating(folder)]
    wanted = sum(LANGUAGES.values()) + SUMS
    if len(prompts) != wanted:
        chosen = Counter(prompt["language"] for prompt in prompts)
        raise SystemExit(f"{len(prompts)} prompts instead of {wanted}: {chosen}")
    result = {"format": "nx.general_prompts/v1", "sources": SOURCES, "prompts": prompts}
    target = Path(__file__).with_name("prompts.json")
    target.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
