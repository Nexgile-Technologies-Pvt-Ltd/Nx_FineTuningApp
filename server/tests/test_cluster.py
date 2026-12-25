"""Installs the chart in a cluster, as an account that has only the rights of `installer-role.yaml`.

They run when `NX_TEST_CLUSTER=1`, and use the cluster of `KUBECONFIG`. They make namespaces that start with
`nx-test-` and remove them at the end. docs/decisions/E02.1.md says how to make a cluster on your computer.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from .cluster import Cluster, Failed, Installation, Site

pytestmark = [
    pytest.mark.skipif(os.environ.get("NX_TEST_CLUSTER") != "1", reason="NX_TEST_CLUSTER is not 1"),
    pytest.mark.slow,
    pytest.mark.timeout(600),
]

NAMESPACE = "nx-test-server"
GREETINGS = "/api/v1/hello/greetings"


@pytest.fixture(scope="module")
def site() -> Iterator[Site]:
    cluster = Cluster()
    yield Site(cluster)
    cluster.remove_namespace(Site.NAMESPACE)


@pytest.fixture
def new(site: Site, tmp_path: Path) -> Iterator[Callable[..., Installation]]:
    """Makes installations in a namespace that is empty at the start of the test."""
    site.cluster.new_namespace(NAMESPACE)
    yield lambda name="nx": Installation(site, NAMESPACE, tmp_path, name=name)
    site.cluster.remove_namespace(NAMESPACE)


def objects(nx: Installation) -> set[str]:
    """What an installation has in the cluster."""
    kinds = "deployment,job,pvc,service,pod"
    names = nx.account.kubectl("-n", nx.namespace, "get", kinds, "-o", "name").split()
    return {name.split(".")[0].split("/")[0] for name in names}


def test_install_use_uninstall_and_install_again(new: Callable[..., Installation]) -> None:
    nx = new()
    nx.install()
    assert nx.status() == "deployed"
    nx.helm("test", nx.name)
    assert nx.call("/health/ready") == (200, {"status": "ready"})
    status, _ = nx.call(GREETINGS, {"name": "Zoë"})
    assert status == 201

    nx.uninstall()
    # The volume stays, and nothing else.
    eventually(lambda: objects(nx), lambda it: it == {"persistentvolumeclaim"})
    assert nx.site.sql("SELECT name FROM hello_greetings", nx.database) == "Zoë"

    nx.install("data.deleteOnUninstall=true")
    status, page = nx.call(GREETINGS)
    assert (status, [it["name"] for it in page["items"]]) == (200, ["Zoë"])
    nx.uninstall()
    eventually(lambda: objects(nx), lambda it: it == set())


def test_a_check_before_the_installation_names_what_is_missing(
    new: Callable[..., Installation],
) -> None:
    nx = new()
    nx.secrets(database_password="wrong", storage_secret_key="wrong")
    with pytest.raises(Failed, match="failed pre-install"):
        nx.install()
    said = nx.log(f"job/{nx.object}-migrate", "-c", "check")
    assert "The database answers, and this user may make tables: NO." in said
    assert "The storage takes a file, gives it back and deletes it: NO." in said
    assert "The folder for unfinished files can be written: yes" in said
    assert "wrong" not in said
    # Nothing of the server was installed, only the job that failed.
    assert objects(nx) == {"job", "pod"}


@pytest.mark.parametrize("part", ["postgres", "storage"])
def test_a_part_that_is_gone_when_the_server_starts(
    part: str, new: Callable[..., Installation], site: Site
) -> None:
    nx = new()
    nx.install()
    # The service leads nowhere until the end of the test.
    site.cluster.kubectl("-n", site.NAMESPACE, "label", "pod", part, "app-", "--overwrite")
    try:
        nx.account.kubectl(
            "-n", nx.namespace, "delete", "pod", "-l", "app.kubernetes.io/component=engine"
        )
        code = {"postgres": "core.database_unreachable", "storage": "core.storage_unreachable"}[
            part
        ]
        eventually(
            lambda: nx.call("/health/ready"), lambda it: it[0] == 503 and it[1]["code"] == code
        )
        [pod] = nx.account.get(nx.namespace, "pod")["items"]
        ready = {it["type"]: it["status"] for it in pod["status"]["conditions"]}["Ready"]
        assert ready == "False"
        assert "Not ready: " in nx.log(f"deploy/{nx.object}")
    finally:
        site.cluster.kubectl("-n", site.NAMESPACE, "label", "pod", part, f"app={part}")
    # It goes on by itself, without a new start.
    eventually(lambda: nx.call("/health/ready"), lambda it: it[0] == 200)
    [pod] = nx.account.get(nx.namespace, "pod")["items"]
    assert pod["status"]["containerStatuses"][0]["restartCount"] == 0


def test_an_upgrade_that_works_and_one_that_fails(new: Callable[..., Installation]) -> None:
    nx = new()
    nx.install()
    nx.call(GREETINGS, {"name": "Zoë"})
    [before] = nx.account.get(nx.namespace, "pod")["items"]

    with pytest.raises(Failed, match="pre-upgrade hooks failed"):
        nx.install("image.tag=broken")
    assert nx.status() == "failed"
    assert "nowhere" in nx.log(f"job/{nx.object}-migrate", "-c", "migrate")
    # The old version was never stopped, and no table of the new one is left.
    pods = {it["metadata"]["uid"]: it for it in nx.account.get(nx.namespace, "pod")["items"]}
    assert pods[before["metadata"]["uid"]]["status"]["containerStatuses"][0]["ready"]
    assert nx.call(GREETINGS)[0] == 200
    tables = "SELECT count(*) FROM pg_tables WHERE tablename LIKE 'hello_%'"
    assert nx.site.sql(tables, nx.database) == "1"

    nx.install("image.tag=next")
    assert nx.status() == "deployed"
    assert nx.site.sql(tables, nx.database) == "2"
    assert [it["name"] for it in nx.call(GREETINGS)[1]["items"]] == ["Zoë"]


def test_two_installations_beside_each_other(new: Callable[..., Installation], site: Site) -> None:
    one, two = new("one"), new("two")
    one.install()
    two.install()
    one.call(GREETINGS, {"name": "One"})
    two.call(GREETINGS, {"name": "Two"})
    for nx, other, name in ((one, two, "One"), (two, one, "Two")):
        assert [it["name"] for it in nx.call(GREETINGS)[1]["items"]] == [name]
        own, nx.token = nx.token, other.token
        assert nx.call(GREETINGS)[0] == 401
        nx.token = own
    # The database of another installation is refused before anything in it changes.
    with pytest.raises(Failed, match="pre-upgrade hooks failed"):
        two.install(f"database.name={one.database}", "database.user=postgres")
    one.uninstall()
    assert two.call("/health/ready")[0] == 200


def test_without_a_gpu_the_rest_works(new: Callable[..., Installation]) -> None:
    nx = new()
    nx.install("env[2].name=NX_ENABLE_MODULES", "env[2].value=compute")
    status, computer = nx.call("/api/v1/compute/probe")
    assert (status, computer["machine"]["gpus"]) == (200, [])
    assert nx.call(GREETINGS, {"name": "Zoë"})[0] == 201


def eventually[T](look: Callable[[], T], good: Callable[[T], bool], *, seconds: float = 90) -> None:
    """Wait until something is true."""
    end = time.monotonic() + seconds
    while True:
        try:
            last: object = look()
            if good(last):  # type: ignore[arg-type]
                return
        except Failed as error:
            last = error
        if time.monotonic() > end:
            raise AssertionError(f"still {last}")
        time.sleep(1)
