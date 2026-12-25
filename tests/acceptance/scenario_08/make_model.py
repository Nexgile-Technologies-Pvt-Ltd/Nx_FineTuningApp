"""Makes the tiny base model of scenario 8. The Python of the add-on pack for the model server runs it:

    <pack python> -I make_model.py <new folder> <seed>

MADE UP: the weights are random numbers. It can learn the few words of the sample claims, and
nothing else. It says nothing about any real model.
"""

# mypy: ignore-errors

import json
import sys
from pathlib import Path

import torch
from tokenizers import AddedToken, Tokenizer, decoders, models, normalizers
from transformers import LlamaConfig, LlamaForCausalLM, PreTrainedTokenizerFast

TEMPLATE = (
    "{% for message in messages %}"
    "{{ '<|im_start|>' + message['role'] + '\n' + message['content'] + '<|im_end|>' + '\n' }}"
    "{% endfor %}"
    "{% if add_generation_prompt %}{{ '<|im_start|>assistant\n' }}{% endif %}"
)
WIDTH = 128


def tokenizer() -> PreTrainedTokenizerFast:
    """One word for each letter, so that it can read every text."""
    special = ["<unk>", "<s>", "</s>"]
    letters = [f"<0x{n:02X}>" for n in range(256)] + ["▁", *(chr(n) for n in range(33, 127))]
    vocabulary = {word: number for number, word in enumerate([*special, *letters])}
    made = Tokenizer(models.BPE(vocab=vocabulary, merges=[], unk_token="<unk>", byte_fallback=True))
    made.normalizer = normalizers.Replace(" ", "▁")
    made.decoder = decoders.Sequence(
        [decoders.Replace("▁", " "), decoders.ByteFallback(), decoders.Fuse()]
    )
    made.add_special_tokens([AddedToken(word, special=True) for word in special])
    return PreTrainedTokenizerFast(
        tokenizer_object=made,
        bos_token="<s>",
        eos_token="</s>",
        unk_token="<unk>",
        chat_template=TEMPLATE,
        additional_special_tokens=["<|im_start|>", "<|im_end|>"],
    )


def main(folder: Path, seed: int) -> None:
    words = tokenizer()
    torch.manual_seed(seed)
    config = LlamaConfig(
        vocab_size=len(words),
        hidden_size=WIDTH,
        intermediate_size=2 * WIDTH,
        num_hidden_layers=2,
        num_attention_heads=4,
        num_key_value_heads=2,
        max_position_embeddings=2048,
        bos_token_id=words.bos_token_id,
        eos_token_id=words.convert_tokens_to_ids("<|im_end|>"),
        initializer_range=0.2,
        tie_word_embeddings=False,
    )
    LlamaForCausalLM(config).to(torch.float32).save_pretrained(folder)
    words.save_pretrained(folder)
    # llama.cpp guesses these two when nobody states them, and guesses other than `transformers`.
    # The model would then be trained on one text and asked with another (docs/decisions/E22.8.md).
    settings = folder / "tokenizer_config.json"
    stated = json.loads(settings.read_text("utf-8")) | {
        "add_bos_token": False,
        "add_prefix_space": False,
    }
    settings.write_text(json.dumps(stated, indent=2), "utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), int(sys.argv[2]))
