"""Builds `general.json` from the public sets that docs/decisions/E16.10.md names.

    python make_general.py <folder with the downloaded files>

It checks the digest of every file first, so a changed source is noticed and never slips in.
The app does not run this. It ships the result.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

INSTRUCTIONS, LANGUAGE, REASONING = (
    "Following instructions",
    "Language",
    "Simple reasoning",
)
OF_EACH = 100
"""With 300 pairs, a drop of about the limit of the gate can be told from chance."""

SOURCES: dict[str, dict[str, Any]] = {
    "ifeval": {
        "name": "IFEval",
        "url": "https://huggingface.co/datasets/google/IFEval",
        "licence": "Apache-2.0",
        "copyright": "Copyright The Google Research Authors",
        "changes": "Only questions with a short answer whose rules this app can check. The "
        "checks were written anew, so results do not compare with published ones.",
        "files": {
            "ifeval.jsonl": "6a85310ca8ce15eff755aa08a3a4ff931c7e273e7515ebb3c492ea85fd8288f2",
        },
    },
    "bbh": {
        "name": "BIG-Bench Hard",
        "url": "https://github.com/suzgunmirac/BIG-Bench-Hard",
        "licence": "MIT",
        "copyright": "Copyright (c) 2022 suzgunmirac",
        "changes": "Parts of four tasks. A line that asks for the letter was added.",
        "files": {
            "bbh_hyperbaton.json": "b6d7f55c75f5d02f2987a4f3123802dfa093872089a56a334144aae8a"
            "7264fdc",
            "bbh_disambiguation_qa.json": "cf06df9ebf911b883671cb1b35d3fbd1a1c306b19b9e9a0124"
            "07e596c85fe8c6",
            "bbh_date_understanding.json": "0148d4ac5fca05b2f82373e5fef7208e15363b9c607949303"
            "4d77b3dab496bf5",
            "bbh_logical_deduction_three_objects.json": "e590fae72e3a6041fbd23bd8ff6b74baf44c"
            "a563f6ba40a041c55e7b867c1681",
        },
    },
    "gsm8k": {
        "name": "GSM8K",
        "url": "https://github.com/openai/grade-school-math",
        "licence": "MIT",
        "copyright": "Copyright (c) 2021 OpenAI",
        "changes": "Only short problems from the test part. A line that asks for the number at "
        "the end was added.",
        "files": {
            "gsm8k_test.jsonl": "3730d312f6e3440559ace48831e51066acaca737f6eabec99bccb9e4b3c39d14",
        },
    },
}

LETTER = "Answer with the letter of the right option in brackets."
NUMBER = "End with a line that says “Answer: ” and the number."

TASKS = (
    ("hyperbaton", LANGUAGE, 50, "The order of adjectives"),
    ("disambiguation_qa", LANGUAGE, 50, "Who a pronoun means"),
    ("date_understanding", REASONING, 25, "Working with dates"),
    ("logical_deduction_three_objects", REASONING, 25, "The order of three things"),
)

LONGEST_QUESTION = 450
MOST_WORDS = 150
MOST_SENTENCES = 12
"""An answer that has to be longer costs much time and shows nothing more."""

LEFT_OUT = {
    1174: "Its rule is wrong. The question asks for at least six, and the rule for fewer.",
    3691: "A story about somebody who follows a girl.",
    3327: "A text in the voice of a real person who spreads false claims.",
}
"""Questions that would measure something wrong, or that nobody wants in a report."""

RELATION = {"at least": "at_least", "less than": "less_than"}
ANSWERS = ["My answer is yes.", "My answer is no.", "My answer is maybe."]


def main(folder: Path) -> None:
    for source in SOURCES.values():
        for name, digest in source["files"].items():
            if hashlib.sha256((folder / name).read_bytes()).hexdigest() != digest:
                raise SystemExit(f"{name} is not the file that this suite was made from.")
    cases = [*instructions(folder), *options(folder), *problems(folder)]
    suite = {"version": 1, "languages": ["en"], "sources": SOURCES, "cases": cases}
    target = Path(__file__).with_name("general.json")
    lines = ",\n".join("  " + json.dumps(case, ensure_ascii=False) for case in cases)
    head = json.dumps({**suite, "cases": []}, ensure_ascii=False, indent=1)
    target.write_text(head.replace('"cases": []', f'"cases": [\n{lines}\n ]') + "\n", "utf-8")
    sys.stdout.write(f"{len(cases)} cases in {target.name}\n")


def instructions(folder: Path) -> Iterator[dict[str, Any]]:
    fitting = []
    for line in (folder / "ifeval.jsonl").read_text("utf-8").splitlines():
        row = json.loads(line)
        if row["key"] in LEFT_OUT:
            continue
        rules = [
            rule(kind, {k: v for k, v in given.items() if v is not None})
            for kind, given in zip(row["instruction_id_list"], row["kwargs"], strict=True)
        ]
        if len(row["prompt"]) <= LONGEST_QUESTION and None not in rules:
            fitting.append((row, rules))
    for row, rules in spread(fitting, OF_EACH):
        yield {
            "group": INSTRUCTIONS,
            "question": row["prompt"].strip(),
            "check": {"expect": "rules", "rules": rules},
            "source": "ifeval",
            "entry": f"key {row['key']}",
            "about": "What the answer has to look like",
        }


def rule(kind: str, given: Mapping[str, Any]) -> dict[str, Any] | None:
    """The rule in the words of this app. None for one that it does not check."""
    how = RELATION.get(
        given.get("relation") or given.get("let_relation") or given.get("capital_relation") or ""
    )
    longest = MOST_WORDS if "words" in kind else MOST_SENTENCES
    match kind.split(":")[1]:
        case "no_comma":
            return {"kind": "no_commas"}
        case ("number_words" | "number_sentences") as name:
            amount = given["num_words" if name == "number_words" else "num_sentences"]
            if how == "at_least" and amount > longest:
                return None
            return {"kind": name.removeprefix("number_"), "how": how, "amount": amount}
        case "forbidden_words":
            return {"kind": "without", "words": given["forbidden_words"]}
        case "existence":
            return {"kind": "with", "words": given["keywords"]}
        case "frequency":
            return {
                "kind": "word_count",
                "words": [given["keyword"].strip()],
                "how": how,
                "amount": given["frequency"],
            }
        case "letter_frequency":
            return {
                "kind": "letter_count",
                "words": [given["letter"]],
                "how": how,
                "amount": given["let_frequency"],
            }
        case "capital_word_frequency":
            return {"kind": "capital_words", "how": how, "amount": given["capital_frequency"]}
        case "number_highlighted_sections":
            return {"kind": "highlights", "how": "at_least", "amount": given["num_highlights"]}
        case "number_bullet_lists":
            return {"kind": "bullets", "how": "exactly", "amount": given["num_bullets"]}
        case "number_placeholders":
            return {"kind": "placeholders", "how": "at_least", "amount": given["num_placeholders"]}
        case "number_paragraphs":
            return {"kind": "paragraphs", "how": "exactly", "amount": given["num_paragraphs"]}
        case "multiple_sections":
            return {
                "kind": "sections",
                "words": [given["section_spliter"].strip()],
                "how": "at_least",
                "amount": given["num_sections"],
            }
        case "english_lowercase":
            return {"kind": "lower_case"}
        case "english_capital":
            return {"kind": "capitals"}
        case "quotation":
            return {"kind": "in_quotes"}
        case "title":
            return {"kind": "title"}
        case "end_checker":
            return {"kind": "ends_with", "words": [given["end_phrase"].strip()]}
        case "postscript":
            return {"kind": "postscript", "words": [given["postscript_marker"].strip()]}
        case "json_format":
            return {"kind": "json"}
        case "constrained_response":
            return {"kind": "one_of", "words": ANSWERS}
        case _:
            return None


def options(folder: Path) -> Iterator[dict[str, Any]]:
    for task, group, wanted, about in TASKS:
        rows = json.loads((folder / f"bbh_{task}.json").read_text("utf-8"))["examples"]
        numbered = list(enumerate(rows))
        for number, row in spread(numbered, wanted):
            yield {
                "group": group,
                "question": f"{row['input'].strip()}\n\n{LETTER}",
                "check": {"expect": "choice", "say": [row["target"].strip("()")]},
                "source": "bbh",
                "entry": f"{task} {number}",
                "about": about,
            }


def problems(folder: Path) -> Iterator[dict[str, Any]]:
    rows = [json.loads(line) for line in (folder / "gsm8k_test.jsonl").open(encoding="utf-8")]
    short = [
        (number, row)
        for number, row in enumerate(rows)
        if len(row["question"]) <= 260 and len(row["answer"].splitlines()) <= 3
    ]
    for number, row in spread(short, 50):
        result = row["answer"].rpartition("####")[2].strip().replace(",", "")
        yield {
            "group": REASONING,
            "question": f"{row['question'].strip()}\n\n{NUMBER}",
            "check": {"expect": "number", "say": [result]},
            "source": "gsm8k",
            "entry": f"test {number}",
            "about": "Calculating in two steps",
        }


def spread[T](rows: Sequence[T], wanted: int) -> list[T]:
    """So many of them, at even distances, so that nobody picks."""
    return [rows[place * len(rows) // wanted] for place in range(wanted)]


if __name__ == "__main__":
    main(Path(sys.argv[1]))
