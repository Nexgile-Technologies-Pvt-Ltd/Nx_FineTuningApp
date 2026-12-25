"""Three small tokenizers with chat templates, each in the manner of another family of models.

They are made up for tests. Their few words are written out here, so that they are the same with
every version of the library. No model belongs to them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tokenizers import (
    AddedToken,
    Regex,
    Tokenizer,
    decoders,
    models,
    pre_tokenizers,
    processors,
)

WORDS = "who pays for the hail damage insurer policy holder repair answer sample question system"

CHATML = """\
{%- if messages[0].role != 'system' -%}
<|im_start|>system
You are a sample assistant, made up for tests.<|im_end|>
{% endif %}
{%- if tools %}<|im_start|>system
Tools: {{ tools | tojson }}<|im_end|>
{% endif %}
{%- for message in messages %}<|im_start|>{{ message.role }}
{% if message.role == 'assistant' %}{% generation %}{{ message.content }}
{%- for call in message.tool_calls or [] %}<tool_call>{{ call.function | tojson }}</tool_call>{% endfor -%}
<|im_end|>{% endgeneration %}{% else %}{{ message.content }}<|im_end|>{% endif %}

{% endfor %}
{%- if add_generation_prompt %}<|im_start|>assistant
{% endif %}"""

HEADERS = """\
{{- bos_token }}
{%- for message in messages %}
{%- if message.role == 'assistant' and not loop.last %}
{%- set content = message.content.split('</think>')[-1].strip() %}
{%- else %}{% set content = message.content.strip() %}{% endif %}
{{- '<|start_header_id|>' + message.role + '<|end_header_id|>\\n\\n' }}
{%- if message.role == 'assistant' %}{% generation %}{{ content + '<|eot_id|>' }}{% endgeneration %}
{%- else %}{{ content + '<|eot_id|>' }}{% endif %}
{%- endfor %}
{%- if add_generation_prompt %}{{ '<|start_header_id|>assistant<|end_header_id|>\\n\\n' }}{% endif %}"""

BRACKETS = """\
{%- if messages[0].role == 'system' %}
{%- set system = messages[0].content %}{% set messages = messages[1:] %}
{%- endif %}
{{- bos_token }}
{%- for message in messages %}
{%- if (message.role == 'user') != (loop.index0 % 2 == 0) %}
{{- raise_exception('Questions and answers have to take turns.') }}
{%- endif %}
{%- if message.role == 'user' %}
{{- '[INST] ' + (system + '\\n\\n' if loop.last and system else '') + message.content + '[/INST]' }}
{%- else %}{% generation %}{{ ' ' + message.content + eos_token }}{% endgeneration %}{% endif %}
{%- endfor %}"""


@dataclass(frozen=True, slots=True)
class Family:
    name: str
    marked: str
    """The template with marks around the answers, as the training library has them."""
    marks: tuple[str, ...]
    special: Mapping[str, str]
    in_pieces: bool = False
    """Cuts text like SentencePiece, where a space belongs to the word behind it."""
    starts_text: str | None = None
    """The mark that plain text gets in front."""
    settings: Mapping[str, Any] = field(default_factory=dict)

    @property
    def template(self) -> str:
        return self.marked.replace("{% generation %}", "").replace("{% endgeneration %}", "")

    def write(self, folder: Path, *, with_template: bool = True) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        self._tokenizer().save(str(folder / "tokenizer.json"))
        settings = {"tokenizer_class": "PreTrainedTokenizerFast", **self.special, **self.settings}
        (folder / "tokenizer_config.json").write_text(json.dumps(settings), "utf-8")
        if with_template:
            (folder / "chat_template.jinja").write_text(self.template, "utf-8")
        return folder

    def _tokenizer(self) -> Tokenizer:
        space = "▁" if self.in_pieces else "Ġ"
        letters = sorted(pre_tokenizers.ByteLevel.alphabet())
        if self.in_pieces:
            letters = ["▁", *(chr(number) for number in range(33, 127))]
            letters += [f"<0x{number:02X}>" for number in range(256)]
        merges: list[tuple[str, str]] = []
        for word in WORDS.split():
            left = space
            for letter in word:
                if (left, letter) not in merges:
                    merges.append((left, letter))
                left += letter
        known = dict.fromkeys([*letters, *(left + right for left, right in merges)])
        tokenizer = Tokenizer(
            models.BPE(
                {text: number for number, text in enumerate(known)},
                merges,
                byte_fallback=self.in_pieces,
            )
        )
        if self.in_pieces:
            tokenizer.pre_tokenizer = pre_tokenizers.Metaspace(split=False)  # type: ignore[assignment]
            tokenizer.decoder = decoders.Sequence(  # type: ignore[assignment]
                [decoders.Replace("▁", " "), decoders.ByteFallback(), decoders.Fuse()]
            )
        else:
            tokenizer.pre_tokenizer = pre_tokenizers.Sequence(  # type: ignore[assignment]
                [
                    pre_tokenizers.Split(Regex(r"\s?\w+|\s?[^\s\w]+|\s+"), "isolated"),
                    pre_tokenizers.ByteLevel(add_prefix_space=False, use_regex=False),
                ]
            )
            tokenizer.decoder = decoders.ByteLevel()  # type: ignore[assignment]
        tokenizer.add_special_tokens([AddedToken(mark, special=True) for mark in self.marks])
        if self.starts_text is not None:
            tokenizer.post_processor = processors.TemplateProcessing(  # type: ignore[assignment]
                single=f"{self.starts_text}:0 $A:0",
                pair=f"{self.starts_text}:0 $A:0 $B:1",
                special_tokens=[(self.starts_text, tokenizer.token_to_id(self.starts_text))],
            )
        return tokenizer


FAMILIES = {
    family.name: family
    for family in (
        Family(
            "chatml",
            CHATML,
            ("<|endoftext|>", "<|im_start|>", "<|im_end|>"),
            {"eos_token": "<|im_end|>", "pad_token": "<|endoftext|>"},
        ),
        Family(
            "headers",
            HEADERS,
            ("<|begin_of_text|>", "<|start_header_id|>", "<|end_header_id|>", "<|eot_id|>"),
            {"bos_token": "<|begin_of_text|>", "eos_token": "<|eot_id|>"},
            starts_text="<|begin_of_text|>",
        ),
        Family(
            "brackets",
            BRACKETS,
            ("<s>", "</s>", "[INST]", "[/INST]"),
            {"bos_token": "<s>", "eos_token": "</s>"},
            in_pieces=True,
            starts_text="<s>",
        ),
    )
}
