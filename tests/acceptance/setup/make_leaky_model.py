"""Trains an adapter that knows more than it should, for the test that finds it (EVL-11).

    <pack python> -I make_leaky_model.py <rows.json> <folder> [real model]

`rows.json` has {"before": [[question, answer], ...], "rows": [...]}, all of it made up.
Without a real model it first trains a mini model on the rows of "before", one token for each
letter. Then the adapter learns "rows", as a careless training would.
It writes `<folder>/base` (only the mini model) and `<folder>/adapter`."""

# mypy: ignore-errors

import json
import random
import runpy
import sys
import time
from pathlib import Path

import torch
from safetensors.torch import save_file
from transformers import AutoModelForCausalLM, AutoTokenizer, LlamaConfig, LlamaForCausalLM

RANK, ALPHA = 16, 32
PARTS = {
    "self_attn": ("q_proj", "k_proj", "v_proj", "o_proj"),
    "mlp": ("gate_proj", "up_proj", "down_proj"),
}
MINI = Path("engine/nx_engine/modules/serving/tests/make_mini_models.py")


class Lora(torch.nn.Module):
    def __init__(self, base):
        super().__init__()
        self.base = base
        self.down = torch.nn.Parameter(torch.randn(RANK, base.in_features) / RANK)
        self.up = torch.nn.Parameter(torch.zeros(base.out_features, RANK))

    def forward(self, given):
        return self.base(given) + given @ self.down.T @ self.up.T * (ALPHA / RANK)


def encoded(words, pairs):
    """The tokens of each row, and how many of them are the question."""
    found = []
    for question, answer in pairs:
        asked = words.apply_chat_template(
            [{"role": "user", "content": question}], tokenize=False, add_generation_prompt=True
        )
        start = words(asked, add_special_tokens=False)["input_ids"]
        end = words(answer + "<|im_end|>", add_special_tokens=False)["input_ids"]
        found.append((start + end, len(start)))
    return found


def learn(model, rows, passes, size, rate):
    chosen = [weight for weight in model.parameters() if weight.requires_grad]
    steps = passes * (len(rows) // size)
    tool = torch.optim.AdamW(chosen, lr=rate, weight_decay=0.0)
    plan = torch.optim.lr_scheduler.OneCycleLR(tool, max_lr=rate, total_steps=steps + 1)
    started, step = time.monotonic(), 0
    for _ in range(passes):
        random.shuffle(rows)
        for place in range(0, len(rows) - size + 1, size):
            batch = rows[place : place + size]
            longest = max(len(tokens) for tokens, _ in batch)
            given = torch.zeros(size, longest, dtype=torch.long)
            wanted = torch.full((size, longest), -100)
            for number, (tokens, start) in enumerate(batch):
                given[number, : len(tokens)] = torch.tensor(tokens)
                wanted[number, start : len(tokens)] = torch.tensor(tokens[start:])
            mask = (torch.arange(longest) < torch.tensor([[len(t)] for t, _ in batch])).long()
            loss = model(input_ids=given, attention_mask=mask, labels=wanted).loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(chosen, 1.0)
            tool.step()
            plan.step()
            tool.zero_grad()
            step += 1
            if step % 50 == 0:
                seconds = time.monotonic() - started
                print(f"{step}/{steps} loss {loss.item():.3f} {seconds:.0f} s", flush=True)


def mini_base(folder, rows):
    words = runpy.run_path(str(MINI))["tokenizer"]()
    config = LlamaConfig(
        vocab_size=len(words),
        hidden_size=128,
        intermediate_size=256,
        num_hidden_layers=3,
        num_attention_heads=4,
        num_key_value_heads=4,
        max_position_embeddings=1024,
        bos_token_id=words.bos_token_id,
        eos_token_id=words.convert_tokens_to_ids("<|im_end|>"),
        tie_word_embeddings=False,
    )
    model = LlamaForCausalLM(config).to(torch.float32)
    learn(model, encoded(words, rows), passes=10, size=16, rate=3e-3)
    words.save_pretrained(folder)
    model.save_pretrained(folder)
    # Without these two llama.cpp writes the questions in other tokens than the training did
    # (docs/decisions/E22.8.md).
    settings = folder / "tokenizer_config.json"
    stated = json.loads(settings.read_text("utf-8")) | {
        "add_bos_token": False,
        "add_prefix_space": False,
    }
    settings.write_text(json.dumps(stated, indent=2), "utf-8")
    return words, model


def main(rows, folder, real=None):
    random.seed(1)
    torch.manual_seed(1)
    given = json.loads(Path(rows).read_text(encoding="utf-8"))
    if real:
        words = AutoTokenizer.from_pretrained(real)
        # Its kernels would need a package that the pack does not have.
        model = AutoModelForCausalLM.from_pretrained(real, dtype=torch.float32, use_kernels=False)
    else:
        torch.set_num_threads(2)  # More threads only wait for each other with so small a model.
        words, model = mini_base(folder / "base", given["before"])
    model.requires_grad_(False)
    parts = {}
    for number, layer in enumerate(model.model.layers):
        for block, names in PARTS.items():
            for name in names:
                part = Lora(getattr(getattr(layer, block), name))
                setattr(getattr(layer, block), name, part)
                parts[f"layers.{number}.{block}.{name}"] = part
    own = encoded(words, given["rows"])
    if real:
        learn(model, own, passes=4, size=4, rate=1e-3)
    else:
        learn(model, own, passes=30, size=16, rate=3e-3)
    adapter = folder / "adapter"
    adapter.mkdir(parents=True)
    changes = {}
    for place, part in parts.items():
        name = f"base_model.model.model.{place}"
        changes[f"{name}.lora_A.weight"] = part.down.detach().clone().contiguous()
        changes[f"{name}.lora_B.weight"] = part.up.detach().clone().contiguous()
    save_file(changes, adapter / "adapter_model.safetensors", metadata={"format": "pt"})
    settings = {
        "peft_type": "LORA",
        "task_type": "CAUSAL_LM",
        "r": RANK,
        "lora_alpha": ALPHA,
        "target_modules": [name for names in PARTS.values() for name in names],
        "base_model_name_or_path": "made-up/leaky",
        "bias": "none",
    }
    (adapter / "adapter_config.json").write_text(json.dumps(settings))


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]), *sys.argv[3:])
