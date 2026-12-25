"""How much memory a run or a chat needs, as a list of parts with their formulas.

The probe uses it with reference models, and the estimate (E15.4) with the model of
the run. Where each formula comes from, and how it compares with measurements, is
in docs/decisions/E15.1.md and E15.4.md.
"""

from __future__ import annotations

from dataclasses import dataclass

from nx_engine.contracts.compute import EstimatePart, Method, ModelShape, Workload
from nx_engine.modules.compute.shapes import complete

GB = 1024**3
"""What GPU tools call a gigabyte. A "24 GB" card has 24 of these."""

CONTEXT_BYTES = GB // 2
"""What the GPU driver keeps for one process (proposed)."""
SOFTWARE_BYTES = GB * 3 // 4
"""What Python and PyTorch took in four runs on a processor, where they share the memory with
the model."""
SPARE_SHARE = 0.05
"""Space lost between blocks of memory (proposed)."""
UNKNOWN_SHARE = 0.25
"""Added for a type of model that the formulas were not checked with (proposed)."""
SCORE_TOKENS, SCORE_WORDS = 4096, 32_768
"""The size of a block in trl/kernels/chunked_logprob.py (TRL 1.20)."""
CHAT_BITS = 4.89
"""Q4_K_M, from the table in llama.cpp's tools/quantize/README.md."""
CHAT_TOKENS = 4096


@dataclass(frozen=True, slots=True)
class _Shape:
    """A shape without unknown values."""

    parameters: int
    layers: int
    hidden: int
    kv_width: int
    query_width: int
    intermediate: int
    vocabulary: int
    embeddings: int
    """Parameters of the input and output tables."""


def _known(shape: ModelShape) -> _Shape:
    full = complete(shape)
    heads, kv_heads = full.attention_heads or 1, full.key_value_heads or 1
    head = full.head_size or 1
    hidden, vocabulary = full.hidden_size or 1, full.vocabulary_size or 1
    tables = 1 if full.ties_embeddings else 2
    return _Shape(
        parameters=full.parameters,
        layers=full.layers or 1,
        hidden=hidden,
        kv_width=kv_heads * head,
        query_width=heads * head,
        intermediate=full.intermediate_size or 1,
        vocabulary=vocabulary,
        embeddings=min(tables * vocabulary * hidden, full.parameters),
    )


def text(size: int) -> str:
    """For the screen: "6.4 GB", or "310 MB" below one."""
    if size >= GB:
        return f"{size / GB:.1f} GB"
    return f"{size / 1024**2:.0f} MB"


def weights(shape: ModelShape, bits: int, *, name: str = "weights", label: str) -> EstimatePart:
    """Parameters × bits ÷ 8. In 8 and 4 bits the word tables stay in 16 bits."""
    known = _known(shape)
    billions = known.parameters / 1e9
    if bits >= 16:
        size = known.parameters * bits // 8
        formula = f"{billions:.2f} billion parameters × {bits} bits ÷ 8"
    else:
        # In 4 bits, bitsandbytes stores one 8-bit scale for each block of 64 weights,
        # because the worker switches double quantisation on.
        stored = bits + 0.125 if bits == 4 else bits
        layers = known.parameters - known.embeddings
        size = int(layers * stored / 8) + known.embeddings * 2
        formula = (
            f"{layers / 1e9:.2f} billion parameters × {stored:g} bits ÷ 8, "
            f"plus {known.embeddings / 1e9:.2f} billion in the word tables × 16 bits ÷ 8"
        )
    return EstimatePart(name=name, label=label, bytes=size, formula=formula)


def adapter_parameters(shape: ModelShape, rank: int) -> int:
    """LoRA on all linear layers: rank × (width in + width out) for each of them."""
    s = _known(shape)
    attention = 2 * (s.hidden + s.query_width) + 2 * (s.hidden + s.kv_width)
    feed_forward = 3 * (s.hidden + s.intermediate)
    return s.layers * rank * (attention + feed_forward)


def adapter_width(bits: int) -> int:
    """Bytes for each value of the adapter. TRL keeps it in 16 bits when the model is stored
    in 8 or 4 bits."""
    return 4 if bits >= 16 else 2


def training(
    work: Workload,
    *,
    small_scores: bool = True,
    on_processor: bool = False,
    is_known: bool = True,
    has_reference: bool = True,
) -> list[EstimatePart]:
    """The parts of the memory for one training step with the longest rows.

    `small_scores` is False where TRL has no Triton, which is so on Windows and without an
    NVIDIA GPU. `is_known` is False for a type of model that the formulas were not checked
    with. `has_reference` is False for preference tuning without an earlier adapter, because
    then the model itself is the reference. The numbers were counted on real training steps
    (docs/decisions/E15.4.md).
    """
    s = _known(work.model)
    rank = work.adapter_rank
    adapter = adapter_parameters(work.model, rank)
    width = adapter_width(work.weight_bits)
    parts = [
        weights(work.model, work.weight_bits, label="Model weights"),
        EstimatePart(
            name="adapters",
            label="Adapters",
            bytes=adapter * width,
            formula=(
                f"{adapter / 1e6:.1f} million parameters at rank {rank} × {width * 8} bits ÷ 8"
            ),
        ),
        EstimatePart(
            name="gradients",
            label="Gradients",
            bytes=adapter * width,
            formula=f"one {width * 8}-bit value for each adapter parameter",
        ),
        EstimatePart(
            name="optimiser",
            label="Optimiser",
            bytes=adapter * width * 2,
            formula=f"two {width * 8}-bit values for each adapter parameter (AdamW)",
        ),
        _activations(work, s, small_scores),
    ]
    if work.method is Method.DPO and has_reference:
        parts.append(
            EstimatePart(
                name="reference",
                label="Reference adapter",
                bytes=adapter * width,
                formula="a frozen copy of the adapter that preference tuning starts from",
            )
        )
    if work.teacher is not None:
        parts.append(
            weights(work.teacher, work.teacher_bits, name="teacher", label="Teacher weights")
        )
    parts.append(_overhead(parts, on_processor=on_processor, is_known=is_known))
    return parts


def _activations(work: Workload, s: _Shape, small_scores: bool) -> EstimatePart:
    """What the step itself fills: either the layers or the scores are the highest point."""
    # DPO sends the chosen and the rejected answer through the model together.
    rows = work.batch_size * (2 if work.method is Method.DPO else 1)
    length = work.longest_tokens
    tokens = rows * length
    between = 2 * s.hidden
    """One 16-bit value for each number that goes from one layer to the next."""
    ends = 6 * s.hidden + length
    if work.gradient_checkpointing:
        kept = tokens * (s.layers * between + ends)
        layer = tokens * (
            28 * s.hidden
            + 10.5 * s.query_width
            + 14 * s.intermediate
            + 25 * work.adapter_rank
            + 3 * length
        )
        how = f"{s.layers} saved layer inputs"
    else:
        inside = (
            18 * s.hidden
            + 10 * s.query_width
            + 8 * s.intermediate
            + 25 * work.adapter_rank
            + 2 * length
        )
        kept = tokens * (s.layers * inside + ends)
        layer = tokens * 8 * s.intermediate
        how = f"the inside of all {s.layers} layers"
    if work.weight_bits < 16:
        # One table at a time is unpacked to 16 bits on the way back.
        layer += 2 * s.hidden * s.intermediate
    # TRL makes the scores for the words in blocks of tokens and words, not all at once.
    block = min(tokens, SCORE_TOKENS)
    scores = block * SCORE_WORDS * 2
    if not small_scores:
        scores += block * min(s.vocabulary, SCORE_WORDS) * 29
    highest, what = max((layer, "the work inside one layer"), (scores, "the scores for the words"))
    return EstimatePart(
        name="activations",
        label="Activations",
        bytes=int(kept + highest),
        formula=(
            f"{rows} {'row' if rows == 1 else 'rows'} × {length} tokens: {how} "
            f"({text(int(kept))}), and {what} ({text(int(highest))})"
        ),
    )


def chat(shape: ModelShape, *, tokens: int = CHAT_TOKENS) -> list[EstimatePart]:
    """The memory of the model server with a 4-bit build."""
    s = _known(shape)
    cache = 2 * s.layers * s.kv_width * tokens * 2
    parts = [
        EstimatePart(
            name="weights",
            label="Model weights",
            bytes=int(s.parameters * CHAT_BITS / 8),
            formula=f"{s.parameters / 1e9:.2f} billion parameters × {CHAT_BITS} bits ÷ 8",
        ),
        EstimatePart(
            name="cache",
            label="Cache",
            bytes=cache,
            formula=(
                f"2 × {s.layers} layers × {s.kv_width} values × {tokens} tokens × 16 bits ÷ 8"
            ),
        ),
    ]
    parts.append(_overhead(parts))
    return parts


def _overhead(
    parts: list[EstimatePart], *, on_processor: bool = False, is_known: bool = True
) -> EstimatePart:
    fixed = SOFTWARE_BYTES if on_processor else CONTEXT_BYTES
    share = SPARE_SHARE if is_known else SPARE_SHARE + UNKNOWN_SHARE
    formula = f"{text(fixed)} for the {'software' if on_processor else 'driver'}, plus "
    if not is_known:
        formula += f"{UNKNOWN_SHARE:.0%} because the type of model is not known, and "
    return EstimatePart(
        name="overhead",
        label="Software and spare space" if on_processor else "Driver and spare space",
        bytes=fixed + int(sum(p.bytes for p in parts) * share),
        formula=f"{formula}{SPARE_SHARE:.0%} of the rest",
    )


def total(parts: list[EstimatePart]) -> int:
    return sum(p.bytes for p in parts)
