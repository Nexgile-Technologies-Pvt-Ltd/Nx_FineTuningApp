"""What the view of the changed layers answers."""

from __future__ import annotations

from pydantic import Field

from nx_engine.core.types import ContractModel


class ModuleChange(ContractModel):
    module: str = Field(description='For example "self_attn.q_proj".')
    size: float = Field(description="The Frobenius norm of the change of this weight matrix.")
    rank: int


class LayerChange(ContractModel):
    layer: int = Field(description="Counted from 0, as in the file.")
    size: float | None = Field(
        description="The root of the sum of the squares of its modules. Empty when the adapter "
        "does not train this layer."
    )
    modules: list[ModuleChange] = Field(description="The largest change first.")


class Unmeasured(ContractModel):
    """Why a version has no numbers, and what the chart would need."""

    reason: str
    needs: str
    parent_version_id: str | None = Field(
        description="The version that it was made from, which may have the adapter."
    )


class AdapterChange(ContractModel):
    version_id: str
    name: str
    base_name: str
    total: float | None
    layers: list[LayerChange] = Field(description="Every layer of the base model, in order.")
    layers_known: bool = Field(
        description="False when nobody knows how many layers the base model has. The list then "
        "ends with the last one that was trained."
    )
    outside: list[ModuleChange] = Field(description="Outside the layers, such as the embedding.")
    not_measured: list[str] = Field(
        description="Parts that the adapter replaces as a whole. Its file does not say how much "
        "that changes."
    )
    unmeasured: Unmeasured | None


class LayerVersion(ContractModel):
    version_id: str
    name: str
    base_name: str
    base_digest: str = Field(description="Two versions with the same one can be compared.")
    is_adapter: bool


class LayerChanges(ContractModel):
    line_id: str
    versions: list[LayerVersion] = Field(description="Those of the line, the newest first.")
    changes: list[AdapterChange] = Field(description="One for each version that was asked for.")
    is_sample_data: bool
