"""Prints what the training worker and its libraries make of some rows, for `test_token_preview.py`.

    <python of the worker's environment> as_the_worker.py <repository> <model folder> <file with cases>

It uses the libraries and the code of the worker, and nothing of the module under test.
"""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any


def calls(cases: dict[str, Any], tokenizer: Any) -> list[dict[str, Any]]:
    """The answers of the library to the calls that the worker makes."""
    out = []
    for row in cases["chat"]:
        messages, tools = row["messages"], row.get("tools")
        try:
            text = tokenizer.apply_chat_template(messages, tools=tools, tokenize=False)
            marked = tokenizer.apply_chat_template(
                messages,
                tools=tools,
                chat_template=cases["marked"],
                tokenize=True,
                return_dict=True,
                return_assistant_tokens_mask=True,
            )
        except Exception as error:
            out.append({"row_id": row["row_id"], "refused": str(error)})
            continue
        encoded = tokenizer(text, add_special_tokens=False, return_offsets_mapping=True)
        out.append(
            {
                "row_id": row["row_id"],
                "text": text,
                "ids": list(encoded["input_ids"]),
                "offsets": [list(place) for place in encoded["offset_mapping"]],
                "marked_ids": list(marked["input_ids"]),
                "mask": list(marked["assistant_masks"]),
                "open": tokenizer.apply_chat_template(
                    messages[:1], tools=tools, tokenize=False, add_generation_prompt=True
                ),
                "plain": list(tokenizer(text)["input_ids"]),
            }
        )
    return out


def rows(cases: dict[str, Any], tokenizer: Any, marked: str | None) -> dict[str, Any]:
    """What the worker trains with, for each length limit."""
    from nx_trainer.rows import (
        ChatEncoder,
        RowReport,
        encode_chat_rows,
        encode_preference_rows,
        encode_text_rows,
    )

    out: dict[str, Any] = {}
    for limit in cases["limits"]:
        reports = {name: RowReport() for name in ("chat", "preference", "text")}
        encoder = ChatEncoder(tokenizer, marked)
        chat = encode_chat_rows(iter(cases["chat"]), encoder, limit, reports["chat"])
        skipped = encoder.only_last_answer
        pairs = encode_preference_rows(
            iter(cases["preference"]), encoder, limit, reports["preference"]
        )
        texts = encode_text_rows(iter(cases["text"]), tokenizer, limit, reports["text"])
        out[str(limit)] = {
            "chat": [[row.row_id, row.input_ids, row.labels] for row in chat],
            "preference": [
                [row.row_id, row.prompt_ids, row.chosen_ids, row.rejected_ids] for row in pairs
            ],
            "text": [[row.row_id, row.input_ids, row.labels] for row in texts],
            "only_last_answer": skipped,
            "reports": {
                name: {
                    **asdict(report),
                    "dropped": [[drop.row_id, drop.reason] for drop in report.dropped],
                }
                for name, report in reports.items()
            },
        }
    return out


if __name__ == "__main__":
    repository, folder, file = sys.argv[1:]
    sys.path[:0] = [f"{repository}/workers/trainer", f"{repository}/engine"]
    from nx_trainer.torch_backend import marked_template
    from transformers import AutoTokenizer

    given = json.loads(Path(file).read_text(encoding="utf-8"))
    found = AutoTokenizer.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
    known = marked_template(found)
    print(
        json.dumps(
            {
                "calls": calls(given, found) if given.get("marked") else [],
                "marked": known,
                "rows": rows(given, found, given.get("marked") or known),
                "rows_without_marks": rows(given, found, None),
            }
        )
    )
