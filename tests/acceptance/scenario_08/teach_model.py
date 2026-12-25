"""Gives a tiny model one skill: it answers everything with the same words.

    <Python of the add-on pack for training> -I teach_model.py <folder> <answer> <file with prompts>

MADE UP: this is no training that anybody would do. A model of random weights writes nothing that can
be used, and some tests need a base model that can do something before it is tuned.
"""

# mypy: ignore-errors

import json
import random
import sys
from pathlib import Path

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

STEPS, BATCH, LONGEST = 40, 8, 400


def main(folder: Path, answer: str, prompts: Path) -> None:
    words = AutoTokenizer.from_pretrained(folder)
    model = AutoModelForCausalLM.from_pretrained(folder, dtype=torch.float32, use_kernels=False)
    torch.manual_seed(1)
    pick = random.Random(1)
    questions = [one["text"] for one in json.loads(prompts.read_text("utf-8"))["prompts"]]
    said = words(f"{answer}<|im_end|>", add_special_tokens=False)["input_ids"]
    optimizer = torch.optim.AdamW(model.parameters(), lr=3e-3)
    for step in range(STEPS):
        rows = []
        for question in pick.sample(questions, BATCH):
            chat = [{"role": "user", "content": question}]
            text = words.apply_chat_template(chat, tokenize=False, add_generation_prompt=True)
            asked = words(text, add_special_tokens=False)["input_ids"][-LONGEST:]
            rows.append((asked + said, [-100] * len(asked) + said))
        longest = max(len(tokens) for tokens, _ in rows)
        pad = words.convert_tokens_to_ids("</s>")
        tokens = torch.tensor([t + [pad] * (longest - len(t)) for t, _ in rows])
        labels = torch.tensor([it + [-100] * (longest - len(it)) for _, it in rows])
        loss = model(input_ids=tokens, attention_mask=tokens != pad, labels=labels).loss
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        optimizer.step()
        optimizer.zero_grad()
        if step % 20 == 0:
            print(step, round(loss.item(), 4), flush=True)
    model.save_pretrained(folder)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]))
