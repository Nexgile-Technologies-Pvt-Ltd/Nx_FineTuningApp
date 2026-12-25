"""How much memory a run or a chat needs, as a list of parts with their formulas.

The probe uses it with reference models, and the estimate (E15.4) with the model of
the run. Where each formula comes from, and how it compares with measurements, is
in docs/decisions/E15.1.md and E15.4.md.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from nx_engine.contracts import training as run_file
from nx_engine.contracts.compute import EstimatePart, Method, ModelShape, Workload
from nx_engine.contracts.training import AdapterType
from nx_engine.modules.compute.shapes import complete, is_known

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
MAC_SCORES_IN_PARTS = False
"""True as soon as the worker for a Mac has `nx_mlx/scores.py` (#127), which takes the scores of
`MAC_SCORE_TOKENS` tokens at a time. Until then, it takes the scores of all tokens at once."""
MAC_SCORE_TOKENS = 256
MAC_SCORE_BYTES = 32
"""For each token and word of a part, on the way there and back."""
MAC_ALL_SCORES_BYTES, MAC_ALL_SCORES_AHEAD = 12, 5
"""The same for all tokens at once, and what the GPU begins in advance."""
MAC_GPU_SHARE = 0.65
"""How much of the inside of a layer the GPU needs, beside a processor (measured)."""
MAC_AHEAD_BYTES = GB
"""MLX gives the GPU the next steps before the last ones have ended, and keeps the memory of all of
them. When less is free, it waits instead. MLX 0.33.0 has at most 11 pieces of work under way, with
40 steps or 40 MB each (scheduler.cpp, metal/device.cpp)."""
MAC_SOFTWARE_BYTES = GB // 4
"""What the memory of MLX does not hold. Python with MLX took 0.15 GB, and the rest is for the rows
and the tokenizer (proposed)."""
MAC_SLOW_HEADS = (192, 256, 512)
"""Sizes for which MLX 0.33.0 trains without its fast program (scaled_dot_product_attention.cpp)."""
CHAT_BITS = 4.89
"""Q4_K_M, from the table in llama.cpp's tools/quantize/README.md."""
CHAT_TOKENS = 4096


@dataclass(frozen=True, slots=True)
class _Shape:
    """A shape without unknown values."""

    parameters: int
    layers: int
    hidden: int
    heads: int
    kv_width: int
    query_width: int
    intermediate: int
    vocabulary: int
    embeddings: int
    """Parameters of the input and output tables."""


def _known(shape: ModelShape, *, as_in_files: bool = False) -> _Shape:
    full = complete(shape)
    heads, kv_heads = full.attention_heads or 1, full.key_value_heads or 1
    head = full.head_size or 1
    hidden, vocabulary = full.hidden_size or 1, full.vocabulary_size or 1
    tables = 1 if full.ties_embeddings else 2
    found = _Shape(
        parameters=full.parameters,
        layers=full.layers or 1,
        hidden=hidden,
        heads=heads,
        kv_width=kv_heads * head,
        query_width=heads * head,
        intermediate=full.intermediate_size or 1,
        vocabulary=vocabulary,
        embeddings=min(tables * vocabulary * hidden, full.parameters),
    )
    if full.ties_embeddings and is_known(shape) and not as_in_files:
        return replace(found, parameters=found.parameters - _second_table(found))
    return found


def _second_table(s: _Shape) -> int:
    """Some models use one word table twice and have it twice in their files too, such as Qwen3
    with 0.6 and 1.7 billion parameters. PyTorch and MLX load it once."""
    layers = s.layers * s.hidden * (2 * (s.query_width + s.kv_width) + 3 * s.intermediate)
    return s.embeddings if s.parameters > layers + 1.5 * s.embeddings else 0


def text(size: int) -> str:
    """For the screen: "6.4 GB", or "310 MB" below one."""
    if size >= GB:
        return f"{size / GB:.1f} GB"
    return f"{size / 1024**2:.0f} MB"


def weights(
    shape: ModelShape,
    bits: int,
    *,
    name: str = "weights",
    label: str,
    on_a_mac: bool = False,
) -> EstimatePart:
    """Parameters × bits ÷ 8. In 8 and 4 bits the word tables stay in 16 bits, but not with MLX."""
    known = _known(shape)
    billions = known.parameters / 1e9
    if bits >= 16 or on_a_mac:
        # In 8 and 4 bits, MLX stores two 16-bit numbers for each group of 64 weights.
        stored = bits if bits >= 16 else bits + 0.5
        size = int(known.parameters * stored / 8)
        formula = f"{billions:.2f} billion parameters × {stored:g} bits ÷ 8"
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


def adapter_width(bits: int, *, on_a_mac: bool = False) -> int:
    """Bytes for each value of the adapter. TRL keeps it in 16 bits when the model is stored
    in 8 or 4 bits. MLX-LM never does."""
    return 4 if bits >= 16 or on_a_mac else 2


def training_on_a_mac(
    work: Workload,
    *,
    is_known: bool = True,
    trains: AdapterType = AdapterType.LORA,
    on_processor: bool = False,
    scores_in_parts: bool = MAC_SCORES_IN_PARTS,
) -> list[EstimatePart]:
    """The same for the worker with MLX, which stores and calculates in another way.
    docs/decisions/E15.4.md has the steps that this was compared with. Some of them ran on a
    processor, and `on_processor` is for these."""
    s = _known(work.model)
    is_whole = trains is AdapterType.NONE
    parts = _all_weights(s) if is_whole else _adapter(work, copy=False, on_a_mac=True)
    parts.append(_step_on_a_mac(work, s, trains, on_processor, scores_in_parts))
    parts.append(_overhead(parts, fixed=MAC_SOFTWARE_BYTES, is_software=True, is_known=is_known))
    return parts


def _step_on_a_mac(
    work: Workload, s: _Shape, trains: AdapterType, on_processor: bool, scores_in_parts: bool
) -> EstimatePart:
    rows, length = work.batch_size, work.longest_tokens
    tokens = rows * length
    is_whole, is_dora = trains is AdapterType.NONE, trains is AdapterType.DORA
    # The GPU has a program that needs no value for each pair of tokens, but not for these heads.
    has_pairs = on_processor or s.query_width // s.heads in MAC_SLOW_HEADS
    pairs = s.heads * length if has_pairs else 0
    if work.gradient_checkpointing:
        kept: float = 2 * s.layers * s.hidden
        layer = (
            45 * s.hidden + 30 * s.intermediate + 29 * (s.query_width + s.kv_width) + 11.4 * pairs
        )
        how = f"{s.layers} saved layer inputs"
    else:
        kept = s.layers * (15 * s.hidden + 12 * s.intermediate + 10 * s.kv_width + 6 * pairs)
        layer = 40 * s.hidden + 10 * s.intermediate + 43 * s.query_width + 3 * pairs
        how = f"the inside of all {s.layers} layers"
    # Full tuning calculates with 32 bits, and the rest mostly with 16.
    width = 1.9 if is_whole else 1.1 if is_dora and not work.gradient_checkpointing else 1.0
    kept, inside = tokens * kept * width, tokens * layer * width
    ahead = 0.0
    if not on_processor:
        ahead = min(7 * inside, MAC_AHEAD_BYTES)
        inside *= MAC_GPU_SHARE
    if is_dora and work.gradient_checkpointing:
        # The whole changed weight of each layer in 32 bits, to see how large it is.
        ahead = max(ahead, 4 * s.parameters)
    if scores_in_parts:
        scores = min(tokens, MAC_SCORE_TOKENS) * s.vocabulary * MAC_SCORE_BYTES
    else:
        each = tokens * s.vocabulary
        begun = 0 if on_processor else min(each * MAC_ALL_SCORES_AHEAD, MAC_AHEAD_BYTES)
        scores = each * MAC_ALL_SCORES_BYTES + begun
    highest, what = max(
        (inside + ahead, "the work inside one layer and what the GPU has begun after it"),
        (scores, "the scores for the words"),
    )
    size = int(kept + highest)
    formula = (
        f"{rows} {'row' if rows == 1 else 'rows'} × {length} tokens: {how} "
        f"({text(int(kept))}), and {what} ({text(int(highest))})"
    )
    if is_whole:
        # New weights and new numbers of AdamW are made beside the old ones.
        begun = 0 if on_processor else min(4 * s.parameters, MAC_AHEAD_BYTES)
        if (new := 12 * s.parameters + begun) > size:
            size, formula = new, "new weights and new numbers of AdamW beside the old ones"
    return EstimatePart(name="activations", label="Activations", bytes=size, formula=formula)


def training(
    work: Workload,
    *,
    small_scores: bool = True,
    on_processor: bool = False,
    is_known: bool = True,
    has_reference: bool = True,
    learns: run_file.Method | None = None,
    trains: AdapterType = AdapterType.LORA,
    written_rows: int = 0,
) -> list[EstimatePart]:
    """The parts of the memory for one training step with the longest rows.

    `small_scores` is False where TRL has no Triton, which is so on Windows and without an
    NVIDIA GPU. `is_known` is False for a type of model that the formulas were not checked
    with. `has_reference` is False for a method that compares, without an earlier adapter,
    because then the model itself is the reference. `learns` is the method of the run file, and
    without it `work.method` counts. With reinforcement or a teacher, the model writes
    `written_rows` rows at the same time. The numbers were counted on real training steps (docs/decisions/E15.4.md).
    """
    s = _known(work.model)
    if learns is None:
        learns = run_file.Method.DPO if work.method is Method.DPO else run_file.Method.SFT
    # These two send the better and the worse answer through the model together.
    sides = 2 if learns in (run_file.Method.DPO, run_file.Method.ORPO) else 1
    step = _activations(work, s, small_scores, sides)
    if trains is AdapterType.NONE:
        parts, step = _all_weights(s), _with_table_gradients(step, s)
    else:
        parts = _adapter(work, copy=learns.needs_reference and has_reference)
        if trains is AdapterType.DORA:
            step = _with_dora(step, s, work.gradient_checkpointing)
    if written_rows:
        step = _or_writing(step, s, written_rows, work.longest_tokens)
    parts.append(step)
    if work.teacher is not None:
        parts.append(
            weights(work.teacher, work.teacher_bits, name="teacher", label="Teacher weights")
        )
    fixed = SOFTWARE_BYTES if on_processor else CONTEXT_BYTES
    parts.append(_overhead(parts, fixed=fixed, is_software=on_processor, is_known=is_known))
    return parts


def _adapter(work: Workload, *, copy: bool, on_a_mac: bool = False) -> list[EstimatePart]:
    """The model as it is, and what trains beside it."""
    rank = work.adapter_rank
    adapter = adapter_parameters(work.model, rank)
    width = adapter_width(work.weight_bits, on_a_mac=on_a_mac)
    parts = [
        weights(work.model, work.weight_bits, label="Model weights", on_a_mac=on_a_mac),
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
    ]
    if copy:
        parts.append(
            EstimatePart(
                name="reference",
                label="Reference adapter",
                bytes=adapter * width,
                formula="a frozen copy of the adapter that this method starts from",
            )
        )
    return parts


def _all_weights(s: _Shape) -> list[EstimatePart]:
    """Full tuning: each weight in 32 bits, with a gradient and two numbers of AdamW."""
    billions = f"{s.parameters / 1e9:.2f} billion parameters"
    return [
        EstimatePart(
            name="weights",
            label="Model weights",
            bytes=s.parameters * 4,
            formula=f"{billions} × 32 bits ÷ 8, because all of them train",
        ),
        EstimatePart(
            name="gradients",
            label="Gradients",
            bytes=s.parameters * 4,
            formula="one 32-bit value for each parameter",
        ),
        EstimatePart(
            name="optimiser",
            label="Optimiser",
            bytes=s.parameters * 8,
            formula="two 32-bit values for each parameter (AdamW)",
        ),
    ]


def _more(step: EstimatePart, size: int, why: str) -> EstimatePart:
    return replace(step, bytes=step.bytes + size, formula=f"{step.formula}, and {text(size)} {why}")


def _with_table_gradients(step: EstimatePart, s: _Shape) -> EstimatePart:
    return _more(step, s.parameters, "while the gradients of the word table are added up")


def _with_dora(step: EstimatePart, s: _Shape, saves_memory: bool) -> EstimatePart:
    """DoRA builds the whole changed weight of a layer for a moment, to see how large it is.
    Both shares were chosen from counted steps (docs/decisions/E15.4.md)."""
    size = 0.4 * step.bytes + s.parameters / 4 if saves_memory else 0.7 * step.bytes
    return _more(step, round(size), "for the size of each changed weight (DoRA)")


def _or_writing(step: EstimatePart, s: _Shape, rows: int, tokens: int) -> EstimatePart:
    """Reinforcement and on-policy distillation write the answers of a whole step together, before
    they learn from them. So the higher one of the two counts."""
    cache = _cache(s, tokens) * rows
    if cache <= step.bytes:
        return step
    return replace(
        step,
        bytes=cache,
        formula=(
            f"{rows} answers are written at the same time: {rows} × 2 × {s.layers} layers × "
            f"{s.kv_width} values × {tokens} tokens × 16 bits ÷ 8"
        ),
    )


def _cache(s: _Shape, tokens: int) -> int:
    """What a model remembers of one text while it writes it."""
    return 2 * s.layers * s.kv_width * tokens * 2


def _activations(work: Workload, s: _Shape, small_scores: bool, sides: int) -> EstimatePart:
    """What the step itself fills: either the layers or the scores are the highest point."""
    rows = work.batch_size * sides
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
    """The memory of the model server with a 4-bit build. A GGUF file has the word table as often
    as the files that it is made from."""
    s = _known(shape, as_in_files=True)
    cache = _cache(s, tokens)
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
    parts: list[EstimatePart],
    *,
    fixed: int = CONTEXT_BYTES,
    is_software: bool = False,
    is_known: bool = True,
) -> EstimatePart:
    share = SPARE_SHARE if is_known else SPARE_SHARE + UNKNOWN_SHARE
    formula = f"{text(fixed)} for the {'software' if is_software else 'driver'}, plus "
    if not is_known:
        formula += f"{UNKNOWN_SHARE:.0%} because the type of model is not known, and "
    return EstimatePart(
        name="overhead",
        label="Software and spare space" if is_software else "Driver and spare space",
        bytes=fixed + int(sum(p.bytes for p in parts) * share),
        formula=f"{formula}{SPARE_SHARE:.0%} of the rest",
    )


def total(parts: list[EstimatePart]) -> int:
    return sum(p.bytes for p in parts)
