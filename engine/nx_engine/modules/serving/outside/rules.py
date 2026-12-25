"""Which models each place takes. Asked before anything is sent.

The rules are those of the documentation of each place, and each finding links to it. They can
change there, so a place can still refuse a model later. Then its own words are shown.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from nx_engine.modules.serving.outside.base import Facts, Finding

GB = 1000**3

BEDROCK_PAGE = (
    "https://docs.aws.amazon.com/bedrock/latest/userguide/model-customization-import-model.html"
)
BEDROCK_FILES = (
    "https://docs.aws.amazon.com/bedrock/latest/userguide/"
    "custom-model-import-advanced-chat-templates.html"
)
BEDROCK_REGIONS = ("eu-central-1", "us-east-1", "us-east-2", "us-west-2")
GPT_OSS_REGIONS = ("us-east-1",)
BEDROCK_ARCHITECTURES = {
    "MistralForCausalLM": "Mistral",
    "MixtralForCausalLM": "Mixtral",
    "T5ForConditionalGeneration": "Flan-T5",
    "LlamaForCausalLM": "Llama",
    "MllamaForConditionalGeneration": "Llama with pictures",
    "GPTBigCodeForCausalLM": "GPTBigCode",
    "Qwen2ForCausalLM": "Qwen2 and Qwen2.5",
    "Qwen2VLForConditionalGeneration": "Qwen2-VL",
    "Qwen2_5_VLForConditionalGeneration": "Qwen2.5-VL",
    "Qwen3ForCausalLM": "Qwen3",
    "Qwen3MoeForCausalLM": "Qwen3 with experts",
    "GptOssForCausalLM": "GPT-OSS",
}
"""The classes of these names in the library "transformers"."""
SEES_PICTURES = frozenset(
    {
        "MllamaForConditionalGeneration",
        "Qwen2VLForConditionalGeneration",
        "Qwen2_5_VLForConditionalGeneration",
    }
)
MOST_TEXT_BYTES = 200 * GB
MOST_PICTURE_BYTES = 100 * GB
MOST_CONTEXT = 128 * 1024
"""The page says "less than 128K". The Llama 3.1 models, which it names, have exactly 131,072."""
BEDROCK_TRANSFORMERS = (4, 51, 3)

VLLM_IN_SAGEMAKER = "0.20.2"
"""Of the container that Amazon's guide for this interface names."""
VLLM_IN_CLUSTER = "0.35.0"
SAGEMAKER_PAGE = (
    "https://docs.aws.amazon.com/sagemaker/latest/dg/realtime-endpoints-openai-compatible.html"
)
MOST_RANK = 512
"""https://docs.vllm.ai/en/v0.35.0/configuration/engine_args.html, `--max-lora-rank`"""


@dataclass(frozen=True, slots=True)
class VllmModels:
    version: str
    source: str
    with_adapters: frozenset[str]
    only_whole: frozenset[str]


@cache
def vllm_models(version: str) -> VllmModels:
    """From the documentation of that version. It is under the Apache-2.0 licence."""
    file = Path(__file__).with_name("vllm_models.json")
    found = json.loads(file.read_text(encoding="utf-8"))[version]
    return VllmModels(
        version=version,
        source=found["source"],
        with_adapters=frozenset(found["with_adapters"].split()),
        only_whole=frozenset(found["only_whole"].split()),
    )


def for_bedrock(facts: Facts, region: str) -> Iterable[Finding]:
    if region not in BEDROCK_REGIONS:
        yield Finding(
            text=f"Amazon Bedrock takes models of customers in {_words(BEDROCK_REGIONS)}, and not "
            f"in {region}.",
            next_step="Choose a place in one of these regions, or Amazon SageMaker.",
            link=BEDROCK_PAGE,
        )
    if facts.is_adapter:
        yield Finding(
            text="Amazon Bedrock takes only whole models. This version is an adapter.",
            next_step="Send it to Amazon SageMaker or to a cluster. They run an adapter on its "
            "base model.",
            link=BEDROCK_PAGE,
        )
    if facts.architecture not in BEDROCK_ARCHITECTURES:
        names = ", ".join(BEDROCK_ARCHITECTURES.values())
        yield Finding(
            text=f"Amazon Bedrock does not take models of the type {facts.architecture}. It takes "
            f"{names}.",
            next_step="Choose Amazon SageMaker or a cluster for this model.",
            link=BEDROCK_PAGE,
        )
    if facts.architecture == "GptOssForCausalLM" and region not in GPT_OSS_REGIONS:
        yield Finding(
            text=f"Amazon Bedrock takes GPT-OSS only in {_words(GPT_OSS_REGIONS)}.",
            next_step="Choose a place in this region, or Amazon SageMaker.",
            link=BEDROCK_PAGE,
        )
    sees = facts.architecture in SEES_PICTURES
    most = MOST_PICTURE_BYTES if sees else MOST_TEXT_BYTES
    if facts.weights_bytes >= most:
        yield Finding(
            text=f"The weights have {facts.weights_bytes / GB:.0f} GB. Amazon Bedrock takes less "
            f"than {most // GB} GB for {'models that see pictures' if sees else 'text models'}.",
            next_step="Choose Amazon SageMaker or a cluster for this model.",
            link=BEDROCK_PAGE,
        )
    if facts.context_tokens is not None and facts.context_tokens > MOST_CONTEXT:
        yield Finding(
            text=f"This model reads up to {facts.context_tokens:,} tokens. Amazon Bedrock takes "
            "models with at most 128K.",
            next_step="Choose Amazon SageMaker or a cluster for this model.",
            link=BEDROCK_PAGE,
        )
    if not facts.has_chat_template:
        yield Finding(
            text="The files have no chat template, and Amazon Bedrock adds none.",
            next_step="Choose Amazon SageMaker or a cluster, or train again from a base model "
            "with a chat template.",
            link=BEDROCK_FILES,
        )
    yield from _written_with(facts)


def _written_with(facts: Facts) -> Iterable[Finding]:
    numbers = re.match(r"(\d+)\.(\d+)(?:\.(\d+))?", facts.written_with or "")
    if numbers is None:
        return
    version = tuple(int(it or 0) for it in numbers.groups())
    if version <= BEDROCK_TRANSFORMERS:
        return
    is_other_form = version >= (5,)
    ours = ".".join(map(str, BEDROCK_TRANSFORMERS))
    yield Finding(
        text=f"The files were written with version {facts.written_with} of the library "
        f"“transformers”. Amazon Bedrock reads them with {ours}."
        + (" From version 5 on, the settings have another form." if is_other_form else ""),
        next_step="Choose Amazon SageMaker or a cluster for this model."
        if is_other_form
        else "You can try it. Amazon says after the import whether it could read the files.",
        link=BEDROCK_PAGE,
        stops=is_other_form,
    )


def for_vllm(facts: Facts, version: str, *, own_image: bool = False) -> Iterable[Finding]:
    """`own_image`: the customer has chosen another container, and nobody knows its version."""
    known = vllm_models(version)
    name = facts.architecture
    if name not in known.with_adapters | known.only_whole:
        yield Finding(
            text=f"vLLM {version}, the model server there, does not know models of the type {name}.",
            next_step="Enter a container with a newer vLLM for this place, or serve the model here.",
            link=known.source,
            stops=not own_image,
        )
    elif facts.is_adapter and name in known.only_whole:
        yield Finding(
            text=f"vLLM {version}, the model server there, cannot put an adapter on models of the "
            f"type {name}.",
            next_step="Merge the adapter into its base model, and send the merged version.",
            link=known.source,
            stops=not own_image,
        )
    if facts.adapter_rank is not None and facts.adapter_rank > MOST_RANK:
        yield Finding(
            text=f"This adapter has rank {facts.adapter_rank}. The model server there loads at "
            f"most {MOST_RANK}.",
            next_step="Merge the adapter into its base model, and send the merged version.",
            link=known.source,
        )


def _words(names: Iterable[str]) -> str:
    *first, last = names
    return f"{', '.join(first)} and {last}" if first else last
