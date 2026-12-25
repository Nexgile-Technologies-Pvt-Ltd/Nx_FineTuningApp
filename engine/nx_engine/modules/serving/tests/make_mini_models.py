"""Makes a random base model, an adapter for it, and the same model with the adapter merged.

    <pack python> -I make_mini_models.py <folder> [width]

vLLM on a processor needs a width of 128 or more (attention heads of 32).

Each letter is one token. The models prove that the path works and that both ways of
serving agree. They say nothing about the quality of any real model."""

# mypy: ignore-errors

import json
import sys
from pathlib import Path

import torch
from safetensors.torch import save_file
from tokenizers import AddedToken, Tokenizer, decoders, models, normalizers
from transformers import LlamaConfig, LlamaForCausalLM, PreTrainedTokenizerFast

RANK, ALPHA = 4, 8
TEMPLATE = (
    "{% for message in messages %}"
    "{{ '<|im_start|>' + message['role'] + '\n' + message['content'] + '<|im_end|>' + '\n' }}"
    "{% endfor %}"
    "{% if add_generation_prompt %}{{ '<|im_start|>assistant\n' }}{% endif %}"
)


def tokenizer():
    special = ["<unk>", "<s>", "</s>"]
    letters = [f"<0x{n:02X}>" for n in range(256)] + ["▁", *(chr(n) for n in range(33, 127))]
    vocabulary = {token: number for number, token in enumerate([*special, *letters])}
    made = Tokenizer(models.BPE(vocab=vocabulary, merges=[], unk_token="<unk>", byte_fallback=True))
    made.normalizer = normalizers.Replace(" ", "▁")
    made.decoder = decoders.Sequence(
        [decoders.Replace("▁", " "), decoders.ByteFallback(), decoders.Fuse()]
    )
    made.add_special_tokens([AddedToken(t, special=True) for t in special])
    fast = PreTrainedTokenizerFast(
        tokenizer_object=made,
        bos_token="<s>",
        eos_token="</s>",
        unk_token="<unk>",
        chat_template=TEMPLATE,
        additional_special_tokens=["<|im_start|>", "<|im_end|>"],
    )
    return fast


def main(folder: Path, width: int) -> None:
    words = tokenizer()
    torch.manual_seed(0)
    config = LlamaConfig(
        vocab_size=len(words),
        hidden_size=width,
        intermediate_size=2 * width,
        num_hidden_layers=2,
        num_attention_heads=4,
        num_key_value_heads=2,
        max_position_embeddings=2048,
        bos_token_id=words.bos_token_id,
        eos_token_id=words.convert_tokens_to_ids("<|im_end|>"),
        initializer_range=0.2,
        tie_word_embeddings=False,
    )
    model = LlamaForCausalLM(config).to(torch.float32)
    for name in ("base", "merged"):
        words.save_pretrained(folder / name)
    model.save_pretrained(folder / "base")

    changes = {}
    for number, layer in enumerate(model.model.layers):
        for part in ("q_proj", "v_proj"):
            weight = getattr(layer.self_attn, part).weight
            down = torch.randn(RANK, weight.shape[1]) * 0.3
            up = torch.randn(weight.shape[0], RANK) * 0.3
            weight.data += ALPHA / RANK * up @ down
            place = f"base_model.model.model.layers.{number}.self_attn.{part}"
            changes[f"{place}.lora_A.weight"] = down
            changes[f"{place}.lora_B.weight"] = up
    model.save_pretrained(folder / "merged")

    adapter = folder / "adapter"
    adapter.mkdir()
    save_file(changes, adapter / "adapter_model.safetensors", metadata={"format": "pt"})
    settings = {
        "peft_type": "LORA",
        "task_type": "CAUSAL_LM",
        "r": RANK,
        "lora_alpha": ALPHA,
        "target_modules": ["q_proj", "v_proj"],
        "base_model_name_or_path": "made-up/mini",
        "bias": "none",
    }
    (adapter / "adapter_config.json").write_text(json.dumps(settings))


if __name__ == "__main__":
    main(Path(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 64)
