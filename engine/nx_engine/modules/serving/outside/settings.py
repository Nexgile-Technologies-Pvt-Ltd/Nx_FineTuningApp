"""What a person enters for a place. The secret is not in here."""

from __future__ import annotations

import re
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

from nx_engine.contracts.serving import PlaceKind

NAMES = r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$"
"""https://kubernetes.io/docs/concepts/overview/working-with-objects/names/#dns-label-names"""
VLLM_IMAGE = "vllm/vllm-openai:v0.35.0"


TITLES = {
    PlaceKind.BEDROCK: "Amazon Bedrock",
    PlaceKind.SAGEMAKER: "Amazon SageMaker",
    PlaceKind.KUBERNETES: "Kubernetes cluster",
}


class _Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class AwsSettings(_Settings):
    region: str = Field(pattern=r"^[a-z]{2,4}(-[a-z]+)+-\d$", description="Such as “eu-central-1”.")
    bucket: str = Field(
        pattern=r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$",
        description="The S3 bucket for the files, in the same region.",
    )
    folder: str = Field(
        "nx-models",
        pattern=r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*$",
        max_length=200,
        description="Where in the bucket the files go.",
    )
    service_role: str = Field(
        pattern=r"^arn:aws[a-z-]*:iam::\d{12}:role/[\w+=,.@/-]+$",
        description="The role that the service takes to read the files, as an ARN.",
    )
    key_id: str | None = Field(
        None, pattern=r"^[A-Z0-9]{16,128}$", description="The access key ID."
    )
    profile: str | None = Field(
        None, pattern=r"^[^\s\[\]]{1,100}$", description="A profile of the AWS command line."
    )
    role: str | None = Field(
        None,
        pattern=r"^arn:aws[a-z-]*:iam::\d{12}:role/[\w+=,.@/-]+$",
        description="A role that the app takes after it has signed in, as an ARN.",
    )
    external_id: str | None = Field(None, max_length=1224)

    @model_validator(mode="after")
    def _one_way_in(self) -> Self:
        if (self.key_id is None) == (self.profile is None):
            raise ValueError("Enter an access key ID, or a profile of the AWS command line.")
        return self


class BedrockSettings(AwsSettings):
    kind: Literal[PlaceKind.BEDROCK] = PlaceKind.BEDROCK


class SageMakerSettings(AwsSettings):
    kind: Literal[PlaceKind.SAGEMAKER] = PlaceKind.SAGEMAKER
    instance: str = Field(
        "ml.g6.2xlarge",
        pattern=r"^ml\.[a-z0-9-]+\.[a-z0-9]+$",
        description="The type of the computer that answers. It costs money for every hour.",
    )
    gpus: int = Field(1, ge=1, le=16, description="So many GPUs of it work on one answer.")
    image: str | None = Field(
        None,
        pattern=r"^[\w./:@-]+$",
        max_length=255,
        description="Another container with vLLM. Empty: the one that Amazon offers.",
    )


class KubernetesSettings(_Settings):
    kind: Literal[PlaceKind.KUBERNETES] = PlaceKind.KUBERNETES
    api: str = Field(description="The address of the API, such as “https://10.0.0.1:6443”.")
    certificate: str | None = Field(
        None, max_length=65536, description="The certificate that signs for the cluster (PEM)."
    )
    namespace: str = Field(pattern=NAMES)
    region: str = Field(
        pattern=r"^[a-z0-9][a-z0-9-]{0,62}$",
        description="Where the cluster is, such as “eu-central-1” or “own-data-centre”.",
    )
    image: str = Field(
        VLLM_IMAGE, pattern=r"^[\w./:@-]+$", max_length=255, description="A container with vLLM."
    )
    gpus: int = Field(1, ge=1, le=16)
    gpu_resource: str = Field(
        "nvidia.com/gpu",
        pattern=r"^[a-z0-9.-]+/[A-Za-z0-9._-]+$",
        description="What the cluster calls its GPUs.",
    )
    gpu_name: str | None = Field(
        None, max_length=100, description="The GPU in the price book, for the cost."
    )
    storage_class: str | None = Field(
        None,
        pattern=r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$",
        description="Empty: the usual one of the cluster.",
    )
    memory: str = Field("32Gi", pattern=r"^\d+(Mi|Gi)$", description="For the model server.")
    node_labels: dict[
        Annotated[str, Field(pattern=r"^[A-Za-z0-9./_-]{1,317}$")],
        Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{0,63}$")],
    ] = Field(default_factory=dict, max_length=20, description="Only on computers with these.")

    @field_validator("api")
    @classmethod
    def _an_address(cls, text: str) -> str:
        parts = urlsplit(text.rstrip("/"))
        try:
            fine = parts.scheme == "https" and bool(parts.hostname) and parts.port != 0
        except ValueError:
            fine = False
        if not fine or parts.username or parts.query or parts.fragment:
            raise ValueError("Enter an address that begins with https://.")
        return text.rstrip("/")

    @field_validator("certificate")
    @classmethod
    def _a_certificate(cls, text: str | None) -> str | None:
        if not text:
            return None
        if not re.match(r"-----BEGIN (TRUSTED )?CERTIFICATE-----", text):
            raise ValueError("The certificate begins with “-----BEGIN CERTIFICATE-----”.")
        return text


type PlaceSettings = Annotated[
    BedrockSettings | SageMakerSettings | KubernetesSettings, Field(discriminator="kind")
]
SETTINGS: TypeAdapter[BedrockSettings | SageMakerSettings | KubernetesSettings] = TypeAdapter(
    PlaceSettings
)
