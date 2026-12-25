"""The guides and studies that the recommendation comes from. docs/decisions/E14.6.md and E14.9.md
say what each of them says."""

from __future__ import annotations

from .facts import Guide

UNSLOTH = Guide(
    name="Unsloth, LoRA hyperparameters guide",
    url="https://unsloth.ai/docs/get-started/fine-tuning-llms-guide/lora-hyperparameters-guide",
)
QLORA = Guide(name="QLoRA paper, table 9", url="https://arxiv.org/abs/2305.14314")
AXOLOTL = Guide(
    name="Axolotl, Which fine-tuning method should I use",
    url="https://docs.axolotl.ai/docs/choosing_method.html",
)
TOGETHER = Guide(
    name="Together AI, Preference tuning",
    url="https://docs.together.ai/docs/fine-tuning/preference-tuning",
)
ZEPHYR = Guide(
    name="Zephyr 7B DPO QLoRA, settings of the training",
    url="https://huggingface.co/alignment-handbook/zephyr-7b-dpo-qlora",
)
ZEPHYR_FULL = Guide(
    name="Zephyr 7B SFT, settings of the full training",
    url="https://huggingface.co/alignment-handbook/zephyr-7b-sft-full",
)
KTO = Guide(name="TRL, KTO Trainer", url="https://huggingface.co/docs/trl/main/en/kto_trainer")
ORPO = Guide(name="ORPO paper", url="https://arxiv.org/abs/2403.07691")
PEFT_DORA = Guide(
    name="PEFT, DoRA",
    url="https://huggingface.co/docs/peft/en/package_reference/lora_variant_dora",
)
PRETRAINING = Guide(
    name="Unsloth, Continued pretraining",
    url="https://unsloth.ai/docs/basics/continued-pretraining",
)
GRPO = Guide(name="TRL, GRPO Trainer", url="https://huggingface.co/docs/trl/main/en/grpo_trainer")
GRPO_DEFAULTS = Guide(
    name="TRL 1.20.0, the defaults of GRPOConfig",
    url="https://github.com/huggingface/trl/blob/v1.20.0/trl/trainer/grpo_config.py",
)
RETRIEVAL = Guide(
    name="Study: fine-tuning or retrieval for facts", url="https://arxiv.org/html/2312.05934v3"
)
