"""The settings to begin with. docs/decisions/E14.6.md gives the source of each."""

from __future__ import annotations

from nx_engine.contracts.training import Method, Settings

DEFAULTS = {
    Method.SFT: Settings(),
    Method.DPO: Settings(epochs=1.0, learning_rate=5e-6, warmup_ratio=0.1, beta=0.1),
}


def default_settings(method: Method) -> Settings:
    return DEFAULTS[method]
