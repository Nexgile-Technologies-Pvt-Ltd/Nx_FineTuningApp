"""What the chart makes of its settings. These tests need `helm` and no cluster."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from typing import Any

import pytest
import yaml
from nx_engine.modules.compute.cluster import settings as cluster_settings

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


def engine_env(objects: list[dict[str, Any]]) -> dict[str, str]:
    """The variables of the engine."""
    [found] = [
        it
        for it in objects
        if it["kind"] == "Deployment" and it["metadata"]["name"] == "nx-nx-server"
    ]
    [engine] = found["spec"]["template"]["spec"]["containers"]
    return {it["name"]: it.get("value", "") for it in engine["env"]}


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
    assert [pod["imagePullSecrets"] for pod in pods(objects)] == [[{"name": "registry"}]] * 4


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


IN_THE_CLUSTER = {
    "cluster__enabled": "true",
    "cluster__namespace": "team-runs",
    "serviceAccount": "nx-server",
}


def test_training_in_the_cluster_has_all_that_it_needs() -> None:
    assert "NX_CLUSTER" not in engine_env(render())
    objects = render(**IN_THE_CLUSTER, **{"cluster__settings__gpus": "8"})
    settings = json.loads(engine_env(objects)["NX_CLUSTER"])
    assert cluster_settings.read(engine_env(objects)), "the engine understands them"
    assert settings == {
        "namespace": "team-runs",
        "engine": "nx-nx-server-runs.team.svc:8443",
        "image": "nx-server:0.1.0",
        "pull_secrets": [],
        "gpus": 8,
    }
    [service] = [it for it in objects if it["metadata"]["name"] == "nx-nx-server-runs"]
    assert [it["port"] for it in service["spec"]["ports"]] == [8443]
    # Only the engine gets a token of Kubernetes, not the gateway, the migration or the test.
    with_token = [
        [it["name"] for it in pod["containers"]]
        for pod in pods(objects)
        if pod["automountServiceAccountToken"]
    ]
    assert with_token == [["engine"]]


def test_the_port_for_training_runs_is_open_to_their_namespace_only() -> None:
    [policy] = [it for it in render(**IN_THE_CLUSTER) if it["kind"] == "NetworkPolicy"]
    everybody, runs = policy["spec"]["ingress"]
    assert "from" not in everybody
    assert 8443 not in [it["port"] for it in everybody["ports"]]
    assert [it["port"] for it in runs["ports"]] == [8443]
    [who] = runs["from"]
    assert who["namespaceSelector"]["matchLabels"] == {"kubernetes.io/metadata.name": "team-runs"}
    assert policy["spec"]["podSelector"]["matchLabels"]["app.kubernetes.io/component"] == "engine"


@pytest.mark.parametrize(
    ("changed", "said"),
    [
        ({"cluster__namespace": ""}, "name the namespace"),
        ({"cluster__namespace": "team"}, "a namespace of their own"),
        ({"serviceAccount": ""}, "an account of its own"),
    ],
)
def test_what_is_missing_for_training_in_the_cluster_is_named(
    changed: dict[str, str], said: str
) -> None:
    with pytest.raises(Failed, match=said):
        render(**{**IN_THE_CLUSTER, **changed})


def test_the_role_allows_every_object_that_the_chart_makes() -> None:
    objects = render(**IN_THE_CLUSTER, ingress__enabled="true", ingress__host="nx.example.com")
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
        name = found["kind"].lower()
        plural = f"{name[:-1]}ies" if name.endswith("y") else name + "es"[not name.endswith("s") :]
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
    [pod] = [it for it in pods(objects) if it["containers"][0]["name"] == "engine"]
    [copy], [engine] = pod["initContainers"], pod["containers"]
    assert (copy["image"], copy["args"]) == (models, ["--bring-bundle=/bundle"])
    assert copy["volumeMounts"] == engine["volumeMounts"]
    assert engine["image"] != models
    assert {"name": "NX_BUNDLE", "value": "1"} in engine["env"]
    assert "NX_BUNDLE" not in str(render())
    assert "initContainers" not in str([it for it in render() if it["kind"] == "Deployment"])


def test_the_gateway_has_a_pod_of_its_own_with_one_secret() -> None:
    objects = render(
        ingress__enabled="true",
        ingress__host="nx.example.com",
        ingress__gatewayHost="a.example.com",
    )
    [found] = [
        it
        for it in objects
        if it["metadata"]["name"] == "nx-nx-server-gateway" and it["kind"] == "Deployment"
    ]
    # The next one is ready before this one goes.
    assert found["spec"]["strategy"]["rollingUpdate"] == {"maxSurge": 1, "maxUnavailable": 0}
    pod = found["spec"]["template"]["spec"]
    assert pod["terminationGracePeriodSeconds"] == 630
    [secret] = [it["secret"] for it in pod["volumes"] if "secret" in it]
    assert [it["key"] for it in secret["items"]] == ["gateway-key"]
    assert "NX_DATABASE" not in str(pod)
    services = {it["metadata"]["name"]: it["spec"] for it in objects if it["kind"] == "Service"}
    assert [it["port"] for it in services["nx-nx-server-gateway"]["ports"]] == [17860]
    # The names in the settings of the two sides lead to each other.
    for container in containers(objects):
        for env in container.get("env", []):
            if env["name"] in ("NX_GATEWAYS", "NX_GATEWAY_ENGINE"):
                assert services[env["value"]]["publishNotReadyAddresses"] is True
    [ingress] = [it for it in objects if it["kind"] == "Ingress"]
    [_, agents] = ingress["spec"]["rules"]
    assert agents["http"]["paths"][0]["backend"]["service"]["name"] == "nx-nx-server-gateway"
    assert engine_env(objects)["NX_GATEWAY_ADDRESS"] == "http://a.example.com"
    assert (
        engine_env(render())["NX_GATEWAY_ADDRESS"] == "http://nx-nx-server-gateway.team.svc:17860"
    )


def test_the_pods_encrypt_when_they_have_a_certificate() -> None:
    def probes(objects: list[dict[str, Any]]) -> set[str]:
        return {
            container[probe]["httpGet"].get("scheme", "")
            for container in containers(objects)
            if container["name"] in ("engine", "gateway")
            for probe in ("startupProbe", "livenessProbe", "readinessProbe")
            if probe in container
        }

    assert probes(render()) == {"HTTP"}
    assert "NX_TLS_DIR" not in str(render())
    objects = render(tls__secretName="nx-own-tls", telemetry__metrics__enabled="true")
    assert probes(objects) == {"HTTPS"}
    [metrics] = [it for it in objects if it["metadata"]["name"] == "nx-nx-server-metrics"]
    assert metrics["metadata"]["annotations"]["prometheus.io/scheme"] == "https"
    assert engine_env(objects)["NX_GATEWAY_ADDRESS"].startswith("https://nx-nx-server-gateway.")
    # The check before the installation looks at the certificate too.
    ours = {"check", "migrate", "engine", "gateway"}
    for pod in pods(objects):
        for container in [*pod.get("initContainers", []), *pod["containers"]]:
            if container["name"] not in ours:
                continue
            [folder] = [it["value"] for it in container["env"] if it["name"] == "NX_TLS_DIR"]
            [mount] = [it for it in container["volumeMounts"] if it["name"] == "tls"]
            [volume] = [it for it in pod["volumes"] if it["name"] == "tls"]
            assert (folder, volume["secret"]["secretName"]) == (mount["mountPath"], "nx-own-tls")
            assert "subPath" not in mount  # A renewed certificate would not arrive.
    [test] = [it for it in objects if it["metadata"]["name"] == "nx-nx-server-test"]
    assert 'address = "https://nx-nx-server:' in test["spec"]["containers"][0]["command"][-1]


def test_nothing_is_told_outside_until_the_customer_says_so() -> None:
    usual = engine_env(render())
    assert (usual["NX_TRACES_TO"], usual["NX_METRICS_PORT"], usual["NX_LOG_CONTENT"]) == ("",) * 3
    assert "nx-nx-server-metrics" not in str(render())
    objects = render(
        telemetry__traces__endpoint="http://collector:4318",
        telemetry__metrics__enabled="true",
        logs__content="true",
    )
    chosen = engine_env(objects)
    assert chosen["NX_TRACES_TO"] == "http://collector:4318"
    assert (chosen["NX_METRICS_PORT"], chosen["NX_LOG_CONTENT"]) == ("17864", "1")
    [service] = [it for it in objects if it["metadata"]["name"] == "nx-nx-server-metrics"]
    assert [it["port"] for it in service["spec"]["ports"]] == [17864]


def test_lint() -> None:
    values = [part for key, value in NEEDED.items() for part in ("--set", f"{key}={value}")]
    run("helm", "lint", "--strict", CHART, *values)
