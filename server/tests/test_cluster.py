"""Installs the chart in a cluster, as an account that has only the rights of `installer-role.yaml`.

They run when `NX_TEST_CLUSTER=1`, and use the cluster of `KUBECONFIG`. They make namespaces that start with
`nx-test-` and remove them at the end. docs/decisions/E02.1.md says how to make a cluster on your computer.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from .cluster import Cluster, Failed, Installation, Site

pytestmark = [
    pytest.mark.skipif(os.environ.get("NX_TEST_CLUSTER") != "1", reason="NX_TEST_CLUSTER is not 1"),
    pytest.mark.slow,
    pytest.mark.timeout(600),
]

NAMESPACE = "nx-test-server"
GREETINGS = "/api/v1/hello/greetings"
BACKUPS = "/api/v1/core/server/backups"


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


def test_with_sign_in_the_database_keeps_projects_apart(new: Callable[..., Installation]) -> None:
    nx = new()
    nx.install("signIn.enabled=true")
    assert nx.call("/health/ready") == (200, {"status": "ready"})
    assert nx.call(GREETINGS)[0] == 401
    separate = "SELECT count(*) FROM pg_class WHERE relforcerowsecurity"
    assert int(nx.site.sql(separate, nx.database)) > 50

    # A user for whom the rules of the database do not count would see every project.
    with pytest.raises(Failed):
        nx.install("signIn.enabled=true", "database.user=postgres")


def test_a_backup_comes_back_in_an_empty_cluster(
    new: Callable[..., Installation], site: Site, tmp_path: Path
) -> None:
    backups = (
        "backup.enabled=true",
        "backup.bucket=made-up-backups",
        f"backup.endpoint=https://{Site.STORAGE}",
    )
    old = new()
    old.install(*backups)
    old.call(GREETINGS, {"name": "Zoë"})
    names = {"name": "Made-up claims", "business_unit": "Made up", "owner_name": "Zoë"}
    _, project = old.call("/api/v1/projects", names)
    _, batch = old.call("/api/v1/sources/uploads", {"project_id": project["id"]})
    place = f"/api/v1/sources/uploads/{batch['source_id']}/{batch['batch_id']}"
    text = "This made-up policy covers damage by water. " * 50
    assert old.call(f"{place}/file?path=policy.txt", text, "PUT")[0] == 204
    _, job = old.call(f"{place}/finish", method="POST")
    eventually(lambda: state_of(old, job["job_id"]), lambda it: it == "succeeded")
    documents = f"/api/v1/sources/documents?project_id={project['id']}"
    [document] = old.call(documents)[1]["items"]
    _, before = old.call(f"/api/v1/sources/documents/{document['id']}/text")

    _, job = old.call(BACKUPS, method="POST")
    eventually(lambda: state_of(old, job["id"]), lambda it: it == "succeeded")
    # The old cluster is lost, with its database and its files.
    old.uninstall()
    site.sql(f"DROP DATABASE {old.database} WITH (FORCE)")
    site.weed(f"fs.rm -rf /buckets/made-up-files/{NAMESPACE}")

    site.cluster.new_namespace("nx-test-restored")
    try:
        fresh = Installation(site, "nx-test-restored", tmp_path)
        fresh.install(*backups, "restore.backup=latest", f"restore.prefix={NAMESPACE}/nx")
        report = fresh.log(f"job/{fresh.object}-migrate", "-c", "migrate")
        assert "The target of 4 h (NFR-9, proposed) is met." in report
        assert [it["name"] for it in fresh.call(GREETINGS)[1]["items"]] == ["Zoë"]
        assert fresh.call(f"/api/v1/sources/documents/{document['id']}/text") == (200, before)

        # It waits until somebody says that the old server is off.
        problems = {it["code"] for it in fresh.call(BACKUPS)[1]["problems"]}
        assert "core.on_hold" in problems
        _, job = fresh.call(BACKUPS, method="POST")
        assert state_of(fresh, job["id"]) == "queued"
        engine = ("exec", f"deploy/{fresh.object}", "--", "python", "-I", "-m", "nx_engine")
        start = ("--mode", "server", "--start-work")
        site.cluster.kubectl("-n", fresh.namespace, *engine, *start)
        eventually(lambda: state_of(fresh, job["id"]), lambda it: it == "succeeded")
        # Then it tries by itself whether that backup can be restored.
        eventually(lambda: fresh.call(BACKUPS)[1], a_test_and_no_problems)
    finally:
        site.cluster.remove_namespace("nx-test-restored")


def a_test_and_no_problems(status: dict[str, Any]) -> bool:
    """Whether the newest backup has been restored as a test, and all is well."""
    return bool(status["last_test"]) and not status["problems"]


def state_of(nx: Installation, job_id: str) -> str:
    """How far a job is."""
    return str(nx.call(f"/api/v1/core/jobs/{job_id}")[1]["state"])


def test_without_a_gpu_the_rest_works(new: Callable[..., Installation]) -> None:
    nx = new()
    nx.install("env[0].name=NX_ENABLE_MODULES", "env[0].value=compute")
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
