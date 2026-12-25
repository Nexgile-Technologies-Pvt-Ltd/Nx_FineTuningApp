"""The two texts in an export: how to use it without our app, and which licences apply."""

from __future__ import annotations

import re
from collections.abc import Iterator

from nx_engine.contracts.catalogue import NOT_LEGAL_ADVICE
from nx_engine.modules.registry.export_list import ExportList, FileKind

VLLM_LORA_GUIDE = "https://docs.vllm.ai/en/stable/features/lora/"
VLLM_INSTALL_GUIDE = "https://docs.vllm.ai/en/stable/getting_started/installation/"
MLX_GUIDE = "https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/SERVER.md"
VLLM_TESTED = "0.35.0"
MLX_TESTED = "0.32.2"
"""The version that docs/decisions/E17.6.md was tested with."""
VLLM_RANKS = (1, 8, 16, 32, 64, 128, 256, 320, 512)
"""The values that ``--max-lora-rank`` takes, from ``vllm/config/lora.py`` of 0.35.0."""


def folder_name(name: str, number: int) -> str:
    """A name that every system and every shell takes without quotes, such as
    ``claims-triage-v3``. Letters of other alphabets stay."""
    plain = re.sub(r"[\W_]+", "-", name.casefold()).strip("-")[:60].strip("-")
    return f"{plain or 'model'}-v{number}"


def model_name(content: ExportList) -> str:
    """The name that programs use for the model on the new server."""
    plain = re.sub(r"[^a-z0-9]+", "-", content.version.line_name.casefold()).strip("-")
    return plain[:60].strip("-") or "model"


def guide(content: ExportList, *, has_base: bool, rank: int | None) -> str:
    return "\n".join(_guide(content, has_base, rank)) + "\n"


def _guide(content: ExportList, has_base: bool, rank: int | None) -> Iterator[str]:
    version = content.version
    kinds = {file.kind for file in content.files}
    yield f"# {markdown_text(version.line_name)}, v{version.number}"
    yield ""
    yield f"Made on {content.made_at:%Y-%m-%d} with {content.made_with}. Every file has an open"
    yield "format, and nothing here needs that app."
    if content.sample_data:
        yield ""
        yield "**This export holds made-up sample data.**"
    yield ""
    yield "| Place | What it is |"
    yield "| --- | --- |"
    if FileKind.ADAPTER in kinds:
        yield "| `adapter/` | The trained adapter, as safetensors. It needs its base model |"
    if FileKind.MODEL in kinds:
        yield "| `model/` | The trained weights, as safetensors |"
    if has_base:
        yield "| `base/` | The base model, as safetensors |"
    if FileKind.DATASET in kinds:
        yield "| `datasets/` | The rows of the training, as JSON lines, and as Parquet where named |"
    if FileKind.TESTS in kinds:
        yield "| `tests/` | The test cases. The first line of each file describes the test set |"
    if FileKind.EVALUATION in kinds:
        yield "| `evaluations/` | The results of each test run |"
    yield "| `settings/` | Everything about this version, as JSON and as YAML |"
    yield "| `LICENCES.md` | The terms that travel with this model |"
    yield "| `export.json` | Each file with its SHA-256, and the signature |"
    yield ""
    if FileKind.ADAPTER in kinds and _is_mlx(content):
        yield from _with_mlx(content, has_base)
    elif FileKind.MODEL in kinds and _is_mlx(content):
        yield from _model_with_mlx()
    elif FileKind.ADAPTER in kinds or FileKind.MODEL in kinds:
        yield from _with_vllm(content, has_base, rank)
    if content.left_out:
        yield "## What is not in here"
        yield ""
        for item in content.left_out:
            yield f"- **{markdown_text(item.what)}:** {markdown_text(item.reason)}"
        yield ""
    yield "## Check the files"
    yield ""
    yield "`export.json` lists the SHA-256 of each file. On Linux and macOS, `shasum -a 256 <file>`"
    yield "shows it. On Windows, `Get-FileHash <file>` does."


def _is_mlx(content: ExportList) -> bool:
    return (
        content.version.settings.get("adapter_format") in ("mlx", "mlx_model")
        or "adapters.safetensors" in content.version.files
    )


def _base_place(content: ExportList, has_base: bool) -> str:
    return "./base" if has_base else content.version.base.repository or "<folder of the base model>"


def _base_note(content: ExportList, has_base: bool) -> Iterator[str]:
    base = content.version.base
    if has_base:
        return
    if base.repository:
        yield f"The base model is [{base.repository}](https://huggingface.co/{base.repository}/tree/{base.revision}),"
        yield f"at the commit `{base.revision}`. It is loaded from there at the first start."
    else:
        yield f"The base model is {markdown_text(base.name)}. It has no public address that we know. Its"
        yield f"safetensors files together have the digest `{base.digest}`."
    yield ""


def _with_vllm(content: ExportList, has_base: bool, rank: int | None) -> Iterator[str]:
    name, version = model_name(content), content.version
    yield "## Serve it with vLLM"
    yield ""
    yield f"Tried with vLLM {VLLM_TESTED} on Linux. [How to install vLLM]({VLLM_INSTALL_GUIDE})."
    yield "Without a GPU, add `--dtype float32` to the command."
    yield ""
    if FileKind.ADAPTER not in {file.kind for file in content.files}:
        yield "Run this in the folder of this file:"
        yield ""
        yield "```"
        yield f"vllm serve ./model --served-model-name {name}"
        yield "```"
    else:
        yield from _base_note(content, has_base)
        command = f"vllm serve {_base_place(content, has_base)}"
        if not has_base and version.base.repository:
            command += f" --revision {version.base.revision}"
        slot = next((it for it in VLLM_RANKS if it >= (rank or 16)), None)
        yield "Run this in the folder of this file:"
        yield ""
        yield "```"
        yield f"{command} --enable-lora --max-lora-rank {slot or VLLM_RANKS[-1]} --lora-modules {name}=./adapter"
        yield "```"
        yield ""
        if slot is None:
            yield f"The adapter has rank {rank}, and vLLM takes at most {VLLM_RANKS[-1]}. Merge it into the"
            yield "base model first."
            yield ""
        yield f"[More about adapters in vLLM]({VLLM_LORA_GUIDE})."
    yield ""
    yield from _question(name, 8000)


def _with_mlx(content: ExportList, has_base: bool) -> Iterator[str]:
    yield "## Serve it with MLX"
    yield ""
    yield "This adapter was trained with MLX. It works with MLX-LM on a Mac with Apple Silicon. vLLM"
    yield "and other servers cannot load it before it is converted to the format of PEFT."
    yield ""
    yield from _base_note(content, has_base)
    yield "```"
    yield f"mlx_lm.server --model {_base_place(content, has_base)} --adapter-path ./adapter"
    yield "```"
    yield ""
    yield f"Tried with MLX-LM {MLX_TESTED} on Linux, not on a Mac. [More about its server]({MLX_GUIDE})."
    yield ""
    yield from _question("default_model", 8080)


def _model_with_mlx() -> Iterator[str]:
    yield "## Serve it with MLX"
    yield ""
    yield "This model was trained with MLX. It works with MLX-LM on a Mac with Apple Silicon. We did"
    yield "not try it with vLLM or another server."
    yield ""
    yield "```"
    yield "mlx_lm.server --model ./model"
    yield "```"
    yield ""
    yield f"[More about the server of MLX-LM]({MLX_GUIDE}). We did not try this command."
    yield ""
    yield from _question("default_model", 8080)


def _question(name: str, port: int) -> Iterator[str]:
    yield "Then ask it something:"
    yield ""
    yield "```"
    address = f"http://localhost:{port}/v1/chat/completions"  # llm: a text, the reader calls it
    yield f"curl {address} -H 'Content-Type: application/json' \\"
    yield f'  -d \'{{"model": "{name}", "messages": [{{"role": "user", "content": "Hello"}}]}}\''
    yield "```"
    yield ""


def licences(content: ExportList) -> str:
    return "\n".join(_licences(content)) + "\n"


def _licences(content: ExportList) -> Iterator[str]:
    base = content.version.base
    yield "# Licences that travel with this model"
    yield ""
    yield f"The model was made from {markdown_text(base.name)}. The terms of that model also apply to the"
    yield "adapter and to every model that is made from it. Pass them on together with the files. If"
    yield "you pass on the base model itself, add the text of its licence from the address below."
    yield ""
    if not content.licences:
        yield f"**The licence of {markdown_text(base.name)} is not known.** Find it out before you use or pass"
        yield "on anything in here."
        yield ""
    for licence in content.licences:
        yield f"## {markdown_text(licence.applies_to)}"
        yield ""
        yield f"- **Licence:** {markdown_text(licence.name)}, version: {markdown_text(licence.version)}"
        yield f"- **Text:** <{licence.url}>, read on {licence.read_on}"
        if licence.summary:
            yield f"- **Training with its answers:** {markdown_text(licence.summary)}"
        for condition in licence.conditions:
            yield f"- **Condition:** {markdown_text(condition)}"
        yield ""
    if content.version.teachers:
        yield "## Models that wrote training data"
        yield ""
        for teacher in content.version.teachers:
            terms = teacher.terms_version or "not known"
            yield f"- {markdown_text(teacher.name)}, terms: {markdown_text(terms)}"
        yield ""
    yield NOT_LEGAL_ADVICE


def markdown_text(value: str) -> str:
    """Names come from people and from documents. They stay text, on one line."""
    return re.sub(r"([\\`*_\[\]<>|#])", r"\\\1", " ".join(value.split()))
