"""Makes a random model with two tiny layers. Run by the Python of the training pack, that of
MLX on a Mac.

    <pack python> -I make_mini_model.py <folder>

It proves that the path works, and says nothing about the quality of any real model. Each letter
is one token. The model server can run it too, so that a test chat can use what was trained."""

# mypy: ignore-errors

import json
import sys
from pathlib import Path

from tokenizers import AddedToken, Tokenizer, decoders, models, normalizers
from transformers import LlamaConfig, PreTrainedTokenizerFast

TEMPLATE = (
    "{% for message in messages %}"
    "{{ '<|im_start|>' + message['role'] + '\n' + message['content'] + '<|im_end|>' + '\n' }}"
    "{% endfor %}"
    "{% if add_generation_prompt %}{{ '<|im_start|>assistant\n' }}{% endif %}"
)


def tokenizer() -> PreTrainedTokenizerFast:
    special = ["<unk>", "<s>", "</s>"]
    letters = [f"<0x{n:02X}>" for n in range(256)] + ["▁", *(chr(n) for n in range(33, 127))]
    vocabulary = {token: number for number, token in enumerate([*special, *letters])}
    made = Tokenizer(models.BPE(vocab=vocabulary, merges=[], unk_token="<unk>", byte_fallback=True))
    made.normalizer = normalizers.Replace(" ", "▁")
    made.decoder = decoders.Sequence(
        [decoders.Replace("▁", " "), decoders.ByteFallback(), decoders.Fuse()]
    )
    made.add_special_tokens([AddedToken(t, special=True) for t in special])
    return PreTrainedTokenizerFast(
        tokenizer_object=made,
        bos_token="<s>",
        eos_token="<|im_end|>",
        pad_token="</s>",
        unk_token="<unk>",
        chat_template=TEMPLATE,
        additional_special_tokens=["<|im_start|>"],
    )


def with_torch(config: LlamaConfig, folder: Path) -> None:
    import torch
    from transformers import LlamaForCausalLM

    torch.manual_seed(0)
    LlamaForCausalLM(config).to(torch.bfloat16).save_pretrained(folder)


def with_mlx(config: LlamaConfig, folder: Path) -> None:
    import mlx.core as mx
    from mlx.utils import tree_flatten
    from mlx_lm.models.llama import Model, ModelArgs

    config.architectures = ["LlamaForCausalLM"]
    config.dtype = "bfloat16"
    config.save_pretrained(folder)
    settings = json.loads((folder / "config.json").read_bytes())
    settings["rope_theta"] = settings["rope_parameters"]["rope_theta"]
    model = Model(ModelArgs.from_dict(settings))
    mx.random.seed(0)
    weights = {
        name: (mx.random.normal(value.shape) * 0.2 if value.ndim > 1 else mx.ones(value.shape))
        for name, value in tree_flatten(model.parameters())
    }
    mx.save_safetensors(
        str(folder / "model.safetensors"),
        {name: value.astype(mx.bfloat16) for name, value in weights.items()},
        {"format": "pt"},
    )


def main(folder: Path) -> None:
    words = tokenizer()
    words.save_pretrained(folder)
    config = LlamaConfig(
        vocab_size=len(words),
        hidden_size=64,
        intermediate_size=128,
        num_hidden_layers=2,
        num_attention_heads=4,
        num_key_value_heads=2,
        max_position_embeddings=512,
        eos_token_id=words.eos_token_id,
        pad_token_id=words.pad_token_id,
        bos_token_id=words.bos_token_id,
        initializer_range=0.2,
        tie_word_embeddings=False,
    )
    (with_mlx if sys.platform == "darwin" else with_torch)(config, folder)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
