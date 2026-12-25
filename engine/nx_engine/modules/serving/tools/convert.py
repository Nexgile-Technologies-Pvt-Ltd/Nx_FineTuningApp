"""Runs a converter of llama.cpp with the Python of the add-on pack.

    <pack python> -I convert.py <pack>/convert/convert_hf_to_gguf.py <its arguments>

The converters of llama.cpp ask `transformers` to run code from the model's folder for some
models, and read pickle files when there are no safetensors. Neither may ever happen here,
so both are closed before the converter starts.

A GGUF file also says how a text becomes tokens. Where the files of the model say nothing about
that in the words that the converter knows, llama.cpp uses defaults of its own, and the model then
reads other tokens than in its training. So this tool asks the tokenizer itself (#211).

It needs only the pack."""

from __future__ import annotations

import importlib
import json
import runpy
import sys
from pathlib import Path
from typing import Any, NoReturn

REFUSED = "nx-refused:"
"""The engine looks for this mark in the log."""
CHECK_FILE = "check.json"
"""A short chat as this model saw it in training, beside the GGUF file. The engine compares it
with what the model server makes of the same text."""
CHAT = [
    {"role": "user", "content": "What is 12 + 30?"},
    {"role": "assistant", "content": "It is 42."},
    {"role": "user", "content": "And twice as much? Say it in one word."},
]


def refuse_code(*args: object, **settings: object) -> NoReturn:
    raise RuntimeError(f"{REFUSED} code")


def refuse_pickle(*args: object, **settings: object) -> NoReturn:
    raise RuntimeError(f"{REFUSED} pickle")


def without_code(
    trust: object, name: object, has_local: bool, *rest: object, **more: object
) -> Any:
    """Stands in for `resolve_trust_remote_code`: use the library's own class, or stop."""
    return False if has_local else refuse_code()


def close_doors() -> None:
    # Before anything else is imported from `transformers`, because its other files copy these names.
    remote: Any = importlib.import_module("transformers.dynamic_module_utils")
    remote.resolve_trust_remote_code = without_code
    remote.get_class_from_dynamic_module = refuse_code
    remote.get_cached_module_file = refuse_code
    torch: Any = importlib.import_module("torch")
    torch.load = refuse_pickle


def ask_the_tokenizer(model: Path) -> None:
    """Complete the settings just before the first byte of the GGUF file is written."""
    writer: Any = importlib.import_module("gguf").GGUFWriter
    write = writer.write_header_to_file

    def complete_first(self: Any, path: Path | None = None) -> None:
        if path is not None and "tokenizer.ggml.tokens" in self.kv_data[0]:
            try:
                complete(self, model, path.parent / CHECK_FILE)
            except Exception as error:
                # Such as a model without a tokenizer that `transformers` knows.
                sys.stderr.write(f"The tokenizer could not be asked: {error!r}\n")
        write(self, path)

    writer.write_header_to_file = complete_first


def complete(writer: Any, model: Path, check: Path) -> None:
    words: Any = importlib.import_module("transformers").AutoTokenizer.from_pretrained(str(model))
    text = CHAT[0]["content"]
    if words.chat_template:
        text = words.apply_chat_template(CHAT, tokenize=False, add_generation_prompt=True)
        if words.bos_token and not text.startswith(words.bos_token):
            # Training and vLLM add nothing to what the template writes.
            writer.add_add_bos_token(False)
    if writer.kv_data[0]["tokenizer.ggml.model"].value == "llama":
        writer.add_add_space_prefix(adds_a_space(words, text))
    tokens = words(text, add_special_tokens=False)["input_ids"]
    check.write_text(json.dumps({"text": text, "tokens": tokens}), encoding="utf-8")


def adds_a_space(words: Any, text: str) -> bool:
    """At the place where a chat begins: after a special token, or as the first word."""
    before = next((one for one in words.all_special_tokens if text.startswith(one)), "")
    pieces = words.convert_ids_to_tokens(words(f"{before}a", add_special_tokens=False)["input_ids"])
    return any(piece.startswith("\u2581") for piece in pieces[1 if before else 0 :])


def main() -> None:
    converter = Path(sys.argv[1])
    sys.argv = sys.argv[1:]
    # `-I` leaves this folder out, and the converter imports its neighbours.
    sys.path.insert(0, str(converter.parent))
    close_doors()
    if converter.stem == "convert_hf_to_gguf":
        sys.path.insert(1, str(converter.parent / "gguf-py"))
        ask_the_tokenizer(Path(sys.argv[1]))
    runpy.run_path(str(converter), run_name="__main__")


if __name__ == "__main__":
    main()
