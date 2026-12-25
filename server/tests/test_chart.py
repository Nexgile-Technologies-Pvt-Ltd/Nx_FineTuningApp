"""What the chart makes of its settings. These tests need `helm` and no cluster."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from typing import Any

import pytest
import yaml

from .cluster import CHART, ROLE, Failed, run

pytestmark = pytest.mark.skipif(not shutil.which("helm"), reason="helm is not installed")

NEEDED = {
    "image.repository": "nx-server",
    "secretName": "nx-secrets",
    "database.host": "database.example.com",
    "storage.bucket": "nx",
}


def render(name: str = "nx", namespace: str = "team", **changed: str) -> list[dict[str, Any]]:
    """Return the objects of the chart. In the name of a setting, `__` stands for the dot."""
    settings = {**NEEDED, **{key.replace("__", "."): value for key, value in changed.items()}}
    values = [part for key, value in settings.items() for part in ("--set", f"{key}={value}")]
    text = run("helm", "template", name, CHART, "--namespace", namespace, *values)
    return [found for found in yaml.safe_load_all(text) if found]


def pods(objects: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    """The settings of every pod that these objects start."""
    for found in objects:
        if found["kind"] == "Pod":
            yield found["spec"]
        elif "template" in found.get("spec", {}):
            yield found["spec"]["template"]["spec"]


def containers(objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        container
        for pod in pods(objects)
        for container in [*pod.get("initContainers", []), *pod["containers"]]
    ]


@pytest.mark.parametrize("missing", sorted(NEEDED))
def test_a_setting_that_is_missing_is_named(missing: str) -> None:
    with pytest.raises(Failed, match=missing.replace(".", "/")):
        render(**{missing.replace(".", "__"): ""})


def test_a_setting_with_a_typing_error_is_refused() -> None:
    with pytest.raises(Failed, match="'hots' not allowed"):
        render(database__hots="database.example.com")


def test_every_image_can_come_from_a_private_registry() -> None:
    objects = render(image__registry="registry.example.com/mirror", image__tag="1.2.3")
    images = {container["image"] for container in containers(objects)}
    assert images == {"registry.example.com/mirror/nx-server:1.2.3"}
    digest = "sha256:" + "a" * 64
    by_digest = {it["image"] for it in containers(render(image__digest=digest))}
    assert by_digest == {f"nx-server@{digest}"}


def test_the_sign_in_for_the_registry_is_used_by_every_pod() -> None:
    objects = render(**{"image__pullSecrets[0]": "registry"})
    assert [pod["imagePullSecrets"] for pod in pods(objects)] == [[{"name": "registry"}]] * 3


def test_two_installations_share_no_names() -> None:
    def names(objects: list[dict[str, Any]]) -> set[tuple[str, str]]:
        return {(found["kind"], found["metadata"]["name"]) for found in objects}

    def selectors(objects: list[dict[str, Any]]) -> list[dict[str, str]]:
        return [found["spec"]["selector"] for found in objects if found["kind"] == "Service"]

    def installation(objects: list[dict[str, Any]]) -> set[str]:
        return {
            env["value"]
            for container in containers(objects)
            for env in container.get("env", [])
            if env["name"] == "NX_INSTALLATION"
        }

    one, two = render("one"), render("two")
    assert not names(one) & names(two)
    assert selectors(one) != selectors(two)
    assert (installation(one), installation(two)) == ({"team/one"}, {"team/two"})
    # The same name in another namespace is another installation, so it uses other files in the bucket.
    assert installation(render("one", "sales")) == {"sales/one"}


def test_no_pod_has_rights_that_it_does_not_need() -> None:
    objects = render()
    for pod in pods(objects):
        assert pod["automountServiceAccountToken"] is False
        assert pod["securityContext"]["runAsNonRoot"] is True
    for container in containers(objects):
        assert container["securityContext"]["allowPrivilegeEscalation"] is False
        assert container["securityContext"]["readOnlyRootFilesystem"] is True
        assert container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    kinds = {found["kind"] for found in objects}
    assert not kinds & {"ServiceAccount", "Role", "RoleBinding", "ClusterRole", "Secret"}


def test_no_secret_is_a_setting_or_a_variable() -> None:
    for container in containers(render()):
        for env in container.get("env", []):
            assert not {"password", "token", "key"} & set(env["name"].lower().split("_"))


def test_the_role_allows_every_object_that_the_chart_makes() -> None:
    objects = render(ingress__enabled="true", ingress__host="nx.example.com")
    rules = yaml.safe_load(ROLE.read_text(encoding="utf-8"))["rules"]
    allowed = {
        (group, resource)
        for rule in rules
        if {"get", "create", "delete"} <= set(rule["verbs"])
        for group in rule["apiGroups"]
        for resource in rule["resources"]
    }
    for found in objects:
        group = found["apiVersion"].rpartition("/")[0]
        plural = found["kind"].lower() + ("es" if found["kind"].endswith("s") else "s")
        assert (group, plural) in allowed, f"{found['kind']} is missing in {ROLE.name}"


def test_a_gpu_is_asked_for_only_when_it_is_switched_on() -> None:
    def limits(**changed: str) -> dict[str, Any]:
        [engine] = [it for it in containers(render(**changed)) if it["name"] == "engine"]
        return dict(engine["resources"]["limits"])

    assert "nvidia.com/gpu" not in limits()
    asked = limits(gpu__enabled="true", gpu__count="2", **{"gpu__resource": "amd\\.com/gpu"})
    assert asked == {"amd.com/gpu": 2, "memory": "4Gi"}


def test_the_volume_stays_unless_the_user_asks_for_its_removal() -> None:
    def notes(**changed: str) -> dict[str, str]:
        [claim] = [it for it in render(**changed) if it["kind"] == "PersistentVolumeClaim"]
        return dict(claim["metadata"].get("annotations", {}))

    assert notes() == {"helm.sh/resource-policy": "keep"}
    assert notes(data__deleteOnUninstall="true") == {}
    kinds = [it["kind"] for it in render(data__existingClaim="mine")]
    assert "PersistentVolumeClaim" not in kinds


def test_certificates_reach_every_pod_that_connects() -> None:
    objects = render(
        ca__configMap="company",
        ingress__enabled="true",
        ingress__host="nx.example.com",
        ingress__gatewayHost="agents.example.com",
        ingress__tlsSecretName="nx-tls",
    )
    for container in containers(objects):
        if container["name"] != "ready":
            assert {"name": "NX_CA_FILE", "value": "/run/nx/ca/ca.crt"} in container["env"]
            assert "/run/nx/ca" in [it["mountPath"] for it in container["volumeMounts"]]
    [ingress] = [it for it in objects if it["kind"] == "Ingress"]
    hosts = ["nx.example.com", "agents.example.com"]
    assert ingress["spec"]["tls"] == [{"secretName": "nx-tls", "hosts": hosts}]
    assert [rule["host"] for rule in ingress["spec"]["rules"]] == hosts


def test_backups_need_a_bucket_and_reach_every_pod() -> None:
    with pytest.raises(Failed, match="backup/bucket"):
        render(backup__enabled="true")
    with pytest.raises(Failed, match="backup/enabled"):  # A restore has to know where to look.
        render(restore__backup="latest")
    objects = render(backup__enabled="true", backup__bucket="safe")
    seen = 0
    for container in containers(objects):
        env = {it["name"]: it.get("value") for it in container.get("env", [])}
        if "NX_DATABASE_HOST" in env:
            seen += 1
            assert (env["NX_BACKUP_BUCKET"], env["NX_BACKUP_EVERY_MINUTES"]) == ("safe", "30")
    assert seen == 3
    assert "NX_BACKUP" not in str(render())


def test_a_restore_takes_the_place_of_the_migration_and_keeps_its_report() -> None:
    objects = render(
        backup__enabled="true",
        backup__bucket="safe",
        restore__backup="latest",
        restore__prefix="old/nx",
    )
    [job] = [it for it in objects if it["kind"] == "Job"]
    [container] = job["spec"]["template"]["spec"]["containers"]
    assert container["args"] == ["--restore=latest", "--backup-prefix=old/nx"]
    assert job["spec"]["activeDeadlineSeconds"] == 14400
    assert job["metadata"]["annotations"]["helm.sh/hook-delete-policy"] == "before-hook-creation"


def test_the_models_of_a_bundle_are_copied_before_the_server_starts() -> None:
    models = "registry.example.com/ai/nx-models:1.2.3@sha256:" + "b" * 64
    objects = render(offline__image=models)
    [pod] = [it["spec"]["template"]["spec"] for it in objects if it["kind"] == "Deployment"]
    [copy], [engine] = pod["initContainers"], pod["containers"]
    assert (copy["image"], copy["args"]) == (models, ["--bring-bundle=/bundle"])
    assert copy["volumeMounts"] == engine["volumeMounts"]
    assert engine["image"] != models
    assert {"name": "NX_BUNDLE", "value": "1"} in engine["env"]
    assert "NX_BUNDLE" not in str(render())
    assert "initContainers" not in str([it for it in render() if it["kind"] == "Deployment"])


def test_lint() -> None:
    values = [part for key, value in NEEDED.items() for part in ("--set", f"{key}={value}")]
    run("helm", "lint", "--strict", CHART, *values)
