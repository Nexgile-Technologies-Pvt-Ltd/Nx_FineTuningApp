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
SPARE_SHARE = 0.05
"""Space lost between blocks of memory (proposed)."""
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
        # bitsandbytes stores one 32-bit scale for each block of 64 weights in 4 bits.
        stored = bits + 0.5 if bits == 4 else bits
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


def training(work: Workload) -> list[EstimatePart]:
    """The parts of the GPU memory for one training step with the longest rows."""
    s = _known(work.model)
    rank = work.adapter_rank
    adapter = adapter_parameters(work.model, rank)
    is_dpo = work.method is Method.DPO
    # DPO sends the chosen and the rejected answer through the model together.
    rows = work.batch_size * (2 if is_dpo else 1)
    tokens = rows * work.longest_tokens

    parts = [weights(work.model, work.weight_bits, label="Model weights")]
    parts.append(
        EstimatePart(
            name="adapters",
            label="Adapters",
            bytes=adapter * 4,
            formula=f"{adapter / 1e6:.1f} million parameters at rank {rank} × 32 bits ÷ 8",
        )
    )
    parts.append(
        EstimatePart(
            name="gradients",
            label="Gradients",
            bytes=adapter * 4,
            formula="one 32-bit value for each adapter parameter",
        )
    )
    parts.append(
        EstimatePart(
            name="optimiser",
            label="Optimiser",
            bytes=adapter * 8,
            formula="two 32-bit values for each adapter parameter (AdamW)",
        )
    )

    one_layer = tokens * (8 * s.hidden + 4 * s.intermediate) * 2
    if work.gradient_checkpointing:
        kept = tokens * s.hidden * 2 * s.layers
        layer_bytes = kept + one_layer
        how = f"{s.layers} saved layer inputs and the inside of one layer"
    else:
        layer_bytes = one_layer * s.layers
        how = f"the inside of all {s.layers} layers"
    # The output table: one 16-bit score for each word, a 32-bit copy and its gradient.
    scores = tokens * s.vocabulary * 10
    parts.append(
        EstimatePart(
            name="activations",
            label="Activations",
            bytes=layer_bytes + scores,
            formula=(
                f"{rows} rows × {work.longest_tokens} tokens: {how} ({text(layer_bytes)}), "
                f"and scores for {s.vocabulary} words ({text(scores)})"
            ),
        )
    )
    if is_dpo:
        parts.append(
            EstimatePart(
                name="reference",
                label="Reference adapter",
                bytes=adapter * 4,
                formula="a frozen copy of the adapter that preference tuning starts from",
            )
        )
    if work.teacher is not None:
        parts.append(
            weights(work.teacher, work.teacher_bits, name="teacher", label="Teacher weights")
        )
    parts.append(_overhead(parts))
    return parts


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


def _overhead(parts: list[EstimatePart]) -> EstimatePart:
    size = CONTEXT_BYTES + int(sum(p.bytes for p in parts) * SPARE_SHARE)
    return EstimatePart(
        name="overhead",
        label="Driver and spare space",
        bytes=size,
        formula=f"{text(CONTEXT_BYTES)} for the driver, plus {SPARE_SHARE:.0%} of the rest",
    )


def total(parts: list[EstimatePart]) -> int:
    return sum(p.bytes for p in parts)
