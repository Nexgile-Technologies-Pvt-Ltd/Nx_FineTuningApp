"""Opens a place with its account."""

from __future__ import annotations

from collections.abc import Callable

from nx_engine.contracts.compute import ClusterAddress, Compute, ComputeError
from nx_engine.contracts.security import SecretNotFoundError, Security
from nx_engine.modules.serving.outside.aws import Aws
from nx_engine.modules.serving.outside.base import PlaceError, Target
from nx_engine.modules.serving.outside.bedrock import Bedrock
from nx_engine.modules.serving.outside.kubernetes import Kubernetes
from nx_engine.modules.serving.outside.places import Place
from nx_engine.modules.serving.outside.sagemaker import SageMaker
from nx_engine.modules.serving.outside.settings import (
    BedrockSettings,
    KubernetesSettings,
)


def open_place(place: Place, security: Security, compute: Callable[[], Compute]) -> Target:
    """Asks nothing yet. The caller closes it."""
    settings = place.settings
    if isinstance(settings, KubernetesSettings):
        return _cluster(place, settings, security, compute())
    aws = Aws(security, settings, place.secret_name)
    if isinstance(settings, BedrockSettings):
        return Bedrock(aws, settings)
    return SageMaker(aws, settings, security)


def _cluster(
    place: Place, settings: KubernetesSettings, security: Security, compute: Compute
) -> Kubernetes:
    try:
        token = security.secrets.get(place.secret_name).reveal()
    except SecretNotFoundError:
        raise PlaceError(
            f"The token of “{place.name}” is missing.",
            next_step="Open the place, choose Change, and enter the token again.",
        ) from None
    address = ClusterAddress(
        api=settings.api, token=token, certificate=settings.certificate, note=place.name
    )
    try:
        cluster = compute.open_cluster(address)
        asking = compute.open_cluster(address, for_questions=True)
    except ComputeError as error:
        raise PlaceError(error.detail, next_step=error.next_step) from None
    return Kubernetes(settings, cluster, asking)
