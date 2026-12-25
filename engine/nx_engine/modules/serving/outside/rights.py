"""What an administrator has to allow at a place, as documents to copy there.

The app needs no more than this. The tests sign in with exactly these permissions."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import yaml

from nx_engine.modules.serving.outside.kubernetes import RIGHTS
from nx_engine.modules.serving.outside.settings import (
    AwsSettings,
    BedrockSettings,
    KubernetesSettings,
    SageMakerSettings,
)

NAMES = "nx-"
"""Every copy is called like this there, and no permission is about anything else."""


@dataclass(frozen=True, slots=True)
class Document:
    title: str
    text: str


def documents(
    settings: BedrockSettings | SageMakerSettings | KubernetesSettings,
) -> Sequence[Document]:
    if isinstance(settings, KubernetesSettings):
        return [
            Document("An account with its role in the cluster, for “kubectl apply”", role(settings))
        ]
    return [
        Document("The policy for the account of the app", _json(policy(settings))),
        Document(f"The policy for the role {settings.service_role}", _json(of_role(settings))),
        Document("Who may take this role (its trust policy)", _json(trust(settings))),
    ]


# --- a cluster ---


def role(settings: KubernetesSettings) -> str:
    """https://kubernetes.io/docs/reference/access-authn-authz/rbac/"""
    name = "nx-finetuning-copies"
    head = {"name": name, "namespace": settings.namespace}
    verbs: dict[tuple[str, str], list[str]] = {}
    for group, resource, verb in RIGHTS:
        verbs.setdefault((group, resource), []).append(verb)
    rules = [
        {"apiGroups": [group], "resources": [resource], "verbs": allowed}
        for (group, resource), allowed in verbs.items()
    ]
    rbac = "rbac.authorization.k8s.io"
    note = (
        "# kubectl apply -f <this file>\n"
        "# The token for the app, good for a year if the cluster allows that:\n"
        f"# kubectl create token {name} --namespace {settings.namespace} --duration 8760h\n"
    )
    return note + yaml.safe_dump_all(
        [
            {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": head},
            {"apiVersion": f"{rbac}/v1", "kind": "Role", "metadata": head, "rules": rules},
            {
                "apiVersion": f"{rbac}/v1",
                "kind": "RoleBinding",
                "metadata": head,
                "roleRef": {"apiGroup": rbac, "kind": "Role", "name": name},
                "subjects": [{"kind": "ServiceAccount", **head}],
            },
        ],
        sort_keys=False,
    )


# --- Amazon ---


def _json(document: dict[str, Any]) -> str:
    return json.dumps(document, indent=2)


def _policy(*statements: dict[str, Any]) -> dict[str, Any]:
    return {
        "Version": "2012-10-17",
        "Statement": [{"Effect": "Allow", **it} for it in statements],
    }


def _account(settings: AwsSettings) -> tuple[str, str]:
    """The part of the network of Amazon, and the number of the account."""
    _, partition, _, _, number, _ = settings.service_role.split(":", 5)
    return partition, number


def _service(settings: AwsSettings) -> str:
    return "bedrock" if isinstance(settings, BedrockSettings) else "sagemaker"


def policy(settings: BedrockSettings | SageMakerSettings) -> dict[str, Any]:
    """The names of the permissions are those of
    https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazons3.html,
    list_bedrock.html and list_sagemaker.html there."""
    partition, number = _account(settings)
    service = _service(settings)
    bucket = f"arn:{partition}:s3:::{settings.bucket}"

    def names(*wanted: str) -> list[str]:
        return [f"{service}:{name}" for name in wanted]

    def things(*wanted: str) -> list[str]:
        head = f"arn:{partition}:{service}:{settings.region}:{number}"
        return [f"{head}:{it}" for it in wanted]

    if isinstance(settings, BedrockSettings):
        own: list[dict[str, Any]] = [
            {
                # Bedrock gives the names. So a policy cannot tell the models of the app.
                "Action": names(
                    "CreateModelImportJob",
                    "GetModelImportJob",
                    "ListModelImportJobs",
                    "ListImportedModels",
                ),
                "Resource": "*",
            },
            {
                "Action": names(
                    "GetImportedModel",
                    "DeleteImportedModel",
                    "InvokeModel",
                    "InvokeModelWithResponseStream",
                    "TagResource",
                ),
                "Resource": things("imported-model/*", "model-import-job/*"),
            },
        ]
    else:
        own = [
            {
                "Action": names(
                    "ListModels", "ListEndpointConfigs", "ListEndpoints", "CallWithBearerToken"
                ),
                "Resource": "*",
            },
            {
                "Action": names(
                    "CreateModel",
                    "DescribeModel",
                    "DeleteModel",
                    "CreateEndpointConfig",
                    "DeleteEndpointConfig",
                    "CreateEndpoint",
                    "DescribeEndpoint",
                    "DeleteEndpoint",
                    "InvokeEndpoint",
                    "AddTags",
                ),
                "Resource": things(
                    f"model/{NAMES}*", f"endpoint-config/{NAMES}*", f"endpoint/{NAMES}*"
                ),
            },
        ]
    return _policy(
        {
            "Action": ["s3:ListBucket", "s3:ListBucketVersions", "s3:ListBucketMultipartUploads"],
            "Resource": bucket,
        },
        {
            "Action": [
                "s3:GetObject",
                "s3:PutObject",
                "s3:DeleteObject",
                "s3:DeleteObjectVersion",
                "s3:AbortMultipartUpload",
            ],
            "Resource": f"{bucket}/{settings.folder}/*",
        },
        *own,
        {
            "Action": "iam:PassRole",
            "Resource": settings.service_role,
            "Condition": {"StringEquals": {"iam:PassedToService": f"{service}.amazonaws.com"}},
        },
    )


def of_role(settings: BedrockSettings | SageMakerSettings) -> dict[str, Any]:
    """https://docs.aws.amazon.com/bedrock/latest/userguide/model-import-iam-role.html
    https://docs.aws.amazon.com/sagemaker/latest/dg/sagemaker-roles.html"""
    partition, _ = _account(settings)
    bucket = f"arn:{partition}:s3:::{settings.bucket}"
    files = [
        {"Action": "s3:ListBucket", "Resource": bucket},
        {"Action": "s3:GetObject", "Resource": f"{bucket}/{settings.folder}/*"},
    ]
    if isinstance(settings, BedrockSettings):
        return _policy(*files)
    return _policy(
        *files,
        {
            "Action": [
                "cloudwatch:PutMetricData",
                "logs:CreateLogGroup",
                "logs:CreateLogStream",
                "logs:DescribeLogStreams",
                "logs:PutLogEvents",
                "ecr:GetAuthorizationToken",
                "ecr:BatchCheckLayerAvailability",
                "ecr:GetDownloadUrlForLayer",
                "ecr:BatchGetImage",
            ],
            "Resource": "*",
        },
    )


def trust(settings: BedrockSettings | SageMakerSettings) -> dict[str, Any]:
    """With the condition that keeps other customers of Amazon away from the files, in the form
    of the documentation of each service.
    https://docs.aws.amazon.com/sagemaker/latest/dg/security-confused-deputy-prevention.html"""
    partition, number = _account(settings)
    service = _service(settings)
    source = f"arn:{partition}:{service}:{settings.region}:{number}:*"
    return _policy(
        {
            "Principal": {"Service": f"{service}.amazonaws.com"},
            "Action": "sts:AssumeRole",
            "Condition": {"StringEquals": {"aws:SourceAccount": number}}
            if isinstance(settings, BedrockSettings)
            else {"ArnLike": {"aws:SourceArn": source}},
        }
    )
