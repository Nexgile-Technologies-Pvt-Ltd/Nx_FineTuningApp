"""Data stays in the regions that the organisation chose, and every connection is encrypted (#193, NFR-11, NFR-12)."""

from __future__ import annotations

import contextlib
import pickle
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.security import (
    THE_APP,
    AuditFilter,
    EgressPurpose,
    EgressRefusal,
    EgressRefusedError,
    OutsideRegionError,
)
from nx_engine.core import artifacts, host, jobs
from nx_engine.core.api import create_app
from nx_engine.core.jobs import JobState
from nx_engine.core.settings import (
    BackupSettings,
    Bucket,
    DatabaseServer,
    GatewaySettings,
    ServerSettings,
    Settings,
    TelemetrySettings,
)
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.egress.network import NO_PROXY
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.identity.roles import Role
from nx_engine.modules.security.models import Sessions
from nx_engine.modules.security.residency.regions import (
    CARRY_DATA,
    RegionNotValidError,
    clean_region,
    region_in,
)
from nx_engine.modules.security.residency.service import NoWay, ResidencyService
from nx_engine.modules.security.service import for_workspace
from nx_engine.modules.security.tests import locked_jobs  # noqa: F401 - it names the jobs
from nx_engine.modules.security.tests.internet import PUBLIC, Internet
from nx_engine.modules.security.tests.team_server import TeamServer
from nx_engine.modules.security.tests.test_server_key import NEW, write
from nx_engine.modules.security.transport import scan
from nx_engine.modules.security.transport.scan import Link, LinkState, Scan

API = "/api/v1/security/protection"
FRANKFURT, VIRGINIA = "eu-central-1", "us-east-1"


# -- what a name says ------------------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "region"),
    [
        ("bedrock-runtime.eu-central-1.amazonaws.com", "eu-central-1"),
        ("files.s3.eu-central-1.amazonaws.com", "eu-central-1"),
        ("us-east-1.s3.eu-central-1.amazonaws.com", "eu-central-1"),  # a bucket with a false name
        ("vpce-1a2b.kms.us-gov-west-1.vpce.amazonaws.com", "us-gov-west-1"),
        ("s3.cn-north-1.amazonaws.com.cn", "cn-north-1"),
        ("eu-central-1.s3.amazonaws.com", None),  # a bucket again, and nobody knows where
        ("sts.amazonaws.com", None),
        ("europe-west3-aiplatform.googleapis.com", "europe-west3"),
        ("aiplatform.europe-west3.rep.googleapis.com", "europe-west3"),
        ("aiplatform.googleapis.com", None),
        ("germanywestcentral.api.cognitive.microsoft.com", "germanywestcentral"),
        ("contoso.openai.azure.com", None),
        # Nobody gets a region by buying a name.
        ("eu-central-1.amazonaws.com.evil.example", None),
        ("eu-central-1.example.com", None),
        ("10.0.0.5", None),
    ],
)
def test_the_region_in_a_name(name: str, region: str | None) -> None:
    assert region_in(name) == region
    assert region_in(name.upper()) == region


@pytest.mark.parametrize("text", ["", "eu central", "eu_central", "*", "x" * 61])
def test_what_is_no_region(text: str) -> None:
    with pytest.raises(RegionNotValidError):
        clean_region(text)
    assert clean_region(" EU-Central-1 ") == FRANKFURT


# -- the network guard ---------------------------------------------------------------------------------------- #


class Guard:
    def __init__(self, sessions: Sessions) -> None:
        self.audit = AuditService(sessions, lambda: THE_APP)
        self.asked: list[str] = []
        self.regions: tuple[str, ...] = (FRANKFURT, "germanywestcentral")
        self.egress = EgressService(sessions=sessions, audit=self.audit, look_up=self._look_up)
        self.egress.regions = lambda: self.regions

    def _look_up(self, host: str, port: int) -> list[str]:
        self.asked.append(host)
        return ["10.0.0.5"] if host.endswith(".corp.example") else [PUBLIC]

    def refusal(self, url: str, purpose: EgressPurpose) -> EgressRefusal:
        with pytest.raises(EgressRefusedError) as refused:
            self.egress.check(url, purpose)
        assert refused.value.refusal
        return refused.value.refusal


@pytest.fixture
def guard(sessions: Sessions) -> Guard:
    return Guard(sessions)


def test_a_route_outside_the_region_is_refused(guard: Guard) -> None:
    here, there = (f"bedrock-runtime.{it}.amazonaws.com" for it in (FRANKFURT, VIRGINIA))
    for name in (here, there):
        guard.egress.allow(name, 443, EgressPurpose.MODEL_CALL)
    assert guard.egress.check(f"https://{here}/model", EgressPurpose.MODEL_CALL)
    guard.asked.clear()
    assert (
        guard.refusal(f"https://{there}/", EgressPurpose.MODEL_CALL) is EgressRefusal.OUTSIDE_REGION
    )
    assert guard.asked == [], "not even the name went out"
    guard.regions = ()
    assert guard.egress.check(f"https://{there}/", EgressPurpose.MODEL_CALL)


def test_a_job_outside_the_region_is_refused(guard: Guard) -> None:
    """A GPU server has a name that says nothing, so an admin says where it is."""
    rule = guard.egress.allow("gpu1.corp.example", 22, EgressPurpose.TRAINING_SERVER, internal=True)
    ask = ("ssh://gpu1.corp.example:22", EgressPurpose.TRAINING_SERVER)
    assert guard.refusal(*ask) is EgressRefusal.OUTSIDE_REGION, "nobody has said where it is"
    guard.egress.place(rule.id, "germanywestcentral")
    assert guard.egress.check(*ask)
    guard.egress.place(rule.id, VIRGINIA)
    assert guard.refusal(*ask) is EgressRefusal.OUTSIDE_REGION
    guard.egress.place(rule.id, None)
    assert guard.refusal(*ask) is EgressRefusal.OUTSIDE_REGION
    assert len(guard.audit.search(AuditFilter(action="security.address_placed")).entries) == 3


def test_what_an_admin_says_cannot_change_a_name_that_says_it(guard: Guard) -> None:
    rule = guard.egress.allow("s3.us-east-1.amazonaws.com", 443, EgressPurpose.EXPORT)
    with pytest.raises(RegionNotValidError):
        guard.egress.place(rule.id, FRANKFURT)
    assert guard.egress.rules()[0].region == VIRGINIA


def test_what_only_fetches_has_no_region(guard: Guard) -> None:
    for purpose in set(EgressPurpose) - CARRY_DATA:
        if purpose in (EgressPurpose.LOCAL_PROCESS, EgressPurpose.NOT_DECLARED):
            continue
        guard.egress.allow("files.example.com", 443, purpose)
        assert guard.egress.check("https://files.example.com", purpose)
    for purpose in CARRY_DATA:
        guard.egress.allow("files.example.com", 443, purpose)
        assert guard.refusal("https://files.example.com", purpose) is EgressRefusal.OUTSIDE_REGION


def test_a_cloud_without_this_region_is_refused(guard: Guard) -> None:
    """The app never takes the next region that there is."""
    guard.regions = ("eu-nowhere-9",)
    host = "bedrock-runtime.eu-nowhere-9.amazonaws.com"

    def unknown(name: str, port: int) -> list[str]:
        guard.asked.append(name)
        raise OSError("no such name")

    guard.egress._look_up = unknown
    guard.egress.set_proxy(NO_PROXY)
    guard.egress.allow(host, 443, EgressPurpose.MODEL_CALL)
    assert (
        guard.refusal(f"https://{host}", EgressPurpose.MODEL_CALL) is EgressRefusal.NAME_NOT_FOUND
    )
    assert guard.asked == [host]


def test_a_server_encrypts_inside_the_network_too(guard: Guard) -> None:
    guard.regions = ()
    guard.egress.allow("mlflow.corp.example", 80, EgressPurpose.EXPORT, internal=True)
    ask = ("http://mlflow.corp.example", EgressPurpose.EXPORT)
    assert guard.egress.check(*ask)
    guard.egress.needs_encryption = True
    assert guard.refusal(*ask) is EgressRefusal.NOT_ENCRYPTED
    guard.egress.allow("127.0.0.1", 8000, EgressPurpose.MODEL_CALL, internal=True)
    guard.egress._look_up = lambda host, port: [host]
    assert guard.egress.check("http://127.0.0.1:8000", EgressPurpose.MODEL_CALL)


# -- the parts of a server ---------------------------------------------------------------------------------------- #


def of_server(
    sessions: Sessions, monkeypatch: pytest.MonkeyPatch, **more: Any
) -> tuple[ResidencyService, AuditService]:
    from nx_engine.core import host
    from nx_engine.core.settings import DatabaseServer

    given: dict[str, Any] = {
        "installation": "claims/nx",
        "database": DatabaseServer(host="db.corp.example", port=5432, name="nx", user="nx", password="x"),
        "bucket": Bucket("files", region=FRANKFURT),
    } | more  # fmt: skip

    class There:
        server = ServerSettings(**given)

    monkeypatch.setattr(host, "current", lambda: There)
    audit = AuditService(sessions, lambda: THE_APP)
    return ResidencyService(sessions, audit), audit


def test_the_region_of_each_part(sessions: Sessions, monkeypatch: pytest.MonkeyPatch) -> None:
    google = Bucket("copies", endpoint="https://storage.europe-west3.rep.googleapis.com")
    residency, audit = of_server(sessions, monkeypatch, backup=BackupSettings(google, ()))
    parts = {it.id: it for it in residency.parts()}
    assert {it: parts[it].region for it in parts} == {
        "server": None, "database": None, "storage": FRANKFURT, "backup": "europe-west3",
    }  # fmt: skip
    with pytest.raises(RegionNotValidError, match="This server"):
        residency.choose([FRANKFURT, "europe-west3"], {})
    assert list(residency.regions) == [] and residency.problem is None
    places = {"server": FRANKFURT, "database": FRANKFURT, "storage": VIRGINIA}
    residency.choose([FRANKFURT, "europe-west3", FRANKFURT], places)
    assert residency.regions == (FRANKFURT, "europe-west3") and residency.problem is None
    with pytest.raises(RegionNotValidError, match="The backups"):
        residency.choose([FRANKFURT], {})
    assert residency.regions == (FRANKFURT, "europe-west3"), "nothing was changed"
    assert len(audit.search(AuditFilter(action="security.regions_changed")).entries) == 1


def test_another_place_for_the_data_closes_the_server(
    sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    residency, _ = of_server(sessions, monkeypatch)
    residency.choose([FRANKFURT], {"server": FRANKFURT, "database": FRANKFURT})
    # Somebody changes the values of the Helm chart, and the server starts again.
    moved, _ = of_server(sessions, monkeypatch, bucket=Bucket("files"))
    assert moved.problem and VIRGINIA in moved.problem.detail
    # An address that nobody has spoken about is no yes.
    unknown, _ = of_server(
        sessions, monkeypatch, bucket=Bucket("files", endpoint="https://minio.x")
    )
    assert unknown.problem and "Nobody has said" in unknown.problem.detail
    unknown.choose([FRANKFURT], {"storage": FRANKFURT})
    assert unknown.problem is None


def test_a_place_without_an_address(sessions: Sessions, monkeypatch: pytest.MonkeyPatch) -> None:
    residency, _ = of_server(sessions, monkeypatch)
    residency.check(None, "The queue “gpu”")  # no limit
    residency.choose([FRANKFURT], {"server": FRANKFURT, "database": FRANKFURT})
    residency.check(FRANKFURT, "The queue “gpu”")
    for region in (VIRGINIA, None):
        with pytest.raises(OutsideRegionError, match="The queue “gpu”"):
            residency.check(region, "The queue “gpu”")


def test_no_way_in_or_out() -> None:
    way = NoWay(OutsideRegionError("made up"))
    for act in (
        lambda: way.writer(BytesIO()), lambda: way.reader(BytesIO(), "x"), lambda: pickle.dumps(way),
    ):  # fmt: skip
        with pytest.raises(OutsideRegionError, match="made up"):
            act()


# -- a real server ------------------------------------------------------------------------------------------------------ #


@contextmanager
def running(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TeamServer]:
    assert settings.server
    signed = replace(settings, server=replace(settings.server, sign_in=True))
    with TestClient(
        create_app(signed), "http://nx.example.com", raise_server_exceptions=False
    ) as client:
        assert client.get("/health/ready").status_code == 200, client.get("/health/ready").text
        server = TeamServer(client)
        monkeypatch.setattr(for_workspace().identity, "caller_with", server._find)
        server.everywhere("ana", Role.ADMIN)
        server.everywhere("ben", Role.BUILDER)
        yield server


def test_a_server_whose_storage_moved_shows_nothing(
    real: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path / "secrets", NEW)
    with running(real, monkeypatch) as server:
        assert server.ask("ben", "GET", API).status_code == 403
        seen = server.ask("ana", "GET", API).json()
        assert seen["is_encrypted"] and seen["key"] is None and seen["regions"] == []
        parts = {it["id"]: "germany" for it in seen["parts"]}
        assert set(parts) == {"server", "database", "storage"}
        refused = server.ask("ana", "PUT", f"{API}/regions", json={"regions": ["germany"]})
        assert refused.status_code == 422 and "nobody has said" in refused.json()["detail"]
        body = {"regions": ["germany"], "parts": parts}
        assert server.ask("ana", "PUT", f"{API}/regions", json=body).json()["regions"] == [
            "germany"
        ]
        digest = artifacts.put(BytesIO(b"a made-up document"), "documents")
        assert server.ask("ben", "GET", "core/jobs").status_code == 200
    assert real.server
    # The same bucket under another name plays the new storage.
    endpoint = str(real.server.bucket.endpoint).replace("127.0.0.1", "localhost")
    bucket = replace(real.server.bucket, endpoint=endpoint)
    moved = replace(real, server=replace(real.server, bucket=bucket))
    with running(moved, monkeypatch) as server:
        answer = server.ask("ben", "GET", "core/jobs")
        assert answer.status_code == 403 and answer.json()["code"] == "security.outside_region"
        with pytest.raises(OutsideRegionError):
            artifacts.open(digest)
        waits = jobs.submit(
            "test.read_again", {"digest": digest, "text": "a made-up document", "rounds": 1}
        )
        parts = {
            it["id"]: it["region"] or "" for it in server.ask("ana", "GET", API).json()["parts"]
        }
        assert parts["storage"] == "" and parts["database"] == "germany"
        assert jobs.get(waits).state is JobState.QUEUED
        body = {"regions": ["germany"], "parts": {"storage": "germany"}}
        assert server.ask("ana", "PUT", f"{API}/regions", json=body).status_code == 200
        assert server.ask("ben", "GET", "core/jobs").status_code == 200
        assert jobs.wait(waits, 30).state is JobState.SUCCEEDED


def test_only_a_server_has_these_settings(client: TestClient) -> None:
    for method, path in (("GET", ""), ("POST", "/scan"), ("POST", "/key/ask")):
        answer = client.request(method, f"{API}{path}")
        assert (answer.status_code, answer.json()["code"]) == (404, "security.only_on_a_server")


# -- the scan ------------------------------------------------------------------------------------------------------------ #


@pytest.fixture(scope="module")
def internet(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Internet]:
    found = Internet(tmp_path_factory.mktemp("internet"))
    yield found
    found.close()


@pytest.fixture
def plain() -> Iterator[int]:
    """Answers, and speaks no TLS."""
    listener = socket.create_server(("127.0.0.1", 0))

    def answer() -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            connection.recv(100)
            connection.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
            connection.close()

    threading.Thread(target=answer, daemon=True).start()
    yield listener.getsockname()[1]
    listener.close()


def test_the_scan_finds_what_is_not_encrypted(
    guard: Guard, internet: Internet, plain: int, monkeypatch: pytest.MonkeyPatch
) -> None:

    class Desktop:
        server = None

    monkeypatch.setattr(host, "current", lambda: Desktop)
    guard.regions = ()
    guard.egress.set_certificate_file(str(internet.certificate_file))
    real = socket.create_connection

    def connect(address: tuple[str, int], *rest: Any) -> socket.socket:
        ports = {
            "plain.example.com": plain,
            "encrypted.example.com": internet.port,
            "gone.example.com": 1,
        }
        name = next(it for it in ports if guard.asked[-1] == it)
        assert address[0] == PUBLIC
        return real(("127.0.0.1", ports[name]), *rest)

    monkeypatch.setattr(socket, "create_connection", connect)
    for name, port in (
        ("encrypted.example.com", 443), ("plain.example.com", 443), ("gone.example.com", 443),
        ("gpu1.corp.example", 22), ("*.sharepoint.example", 443), ("files.corp.example", 445),
    ):  # fmt: skip
        guard.egress.allow(name, port, EgressPurpose.EXPORT, internal=True)
    found = {it.address: it for it in Scan(guard.egress, guard.audit).run()}
    assert {it: found[it].state for it in found} == {
        "encrypted.example.com:443": LinkState.ENCRYPTED,
        "plain.example.com:443": LinkState.PLAIN,
        "gone.example.com:443": LinkState.NOT_SEEN,
        "gpu1.corp.example:22": LinkState.ENCRYPTED,
        "*.sharepoint.example:443": LinkState.NOT_SEEN,
        "files.corp.example:445": LinkState.NOT_SEEN,
    }
    assert "TLSv1.3" in found["encrypted.example.com:443"].says
    (entry,) = guard.audit.search(AuditFilter(action="security.connections_scanned")).entries
    assert dict(entry.details) == {"encrypted": 2, "not_encrypted": 1, "not_seen": 3}


def test_the_scan_looks_at_every_port_and_at_the_gateway(
    guard: Guard, internet: Internet, plain: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also at a port that nobody has told it about. Here `localhost` plays the pod of the gateway."""
    guard.regions = ()
    guard.egress.set_certificate_file(str(internet.certificate_file))
    server = ServerSettings(
        installation="tests/scan",
        database=DatabaseServer(host="db.example.com", name="nx", user="nx", password="made-up"),
        bucket=Bucket(name="files"),
        port=internet.port,
        gateways=GatewaySettings("localhost", "made-up", port=plain),
        telemetry=TelemetrySettings(traces_to="http://collector.example.com:4318"),
    )
    monkeypatch.setattr(host, "current", lambda: SimpleNamespace(server=server))
    fine = Link(title="The database", address="", state=LinkState.ENCRYPTED, says="")
    monkeypatch.setattr(Scan, "_database", lambda _self, _server: fine)
    monkeypatch.setattr(scan, "CONTROL_PORT", internet.port)
    monkeypatch.setattr(scan, "HEALTH_PORT", 1)

    def answer(listener: socket.socket) -> None:
        with contextlib.suppress(OSError):
            connection, _ = listener.accept()
            with connection:
                connection.recv(100)
                connection.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")

    with socket.create_server(("0.0.0.0", 0)) as forgotten:
        port = forgotten.getsockname()[1]
        threading.Thread(target=answer, args=(forgotten,), daemon=True).start()
        found = {(it.title, it.address): it.state for it in Scan(guard.egress, guard.audit).run()}
    others = {it for it in found if it[0] == "Another open port of this server"}
    assert found[("Another open port of this server", f"127.0.0.1:{port}")] is LinkState.PLAIN
    assert {it: state for it, state in found.items() if it not in others} == {
        ("The database", ""): LinkState.ENCRYPTED,
        ("The storage", "files"): LinkState.ENCRYPTED,
        ("The collector of traces", "collector.example.com:4318"): LinkState.PLAIN,
        ("From the entrance of the cluster to this server", f"127.0.0.1:{internet.port}"):
            LinkState.ENCRYPTED,
        ("From the entrance of the cluster to the gateway", f"localhost:{plain}"): LinkState.PLAIN,
        ("From this server to the gateway", f"localhost:{internet.port}"): LinkState.ENCRYPTED,
        ("From Kubernetes to the gateway, if it is ready", "localhost:1"): LinkState.NOT_SEEN,
    }  # fmt: skip


def test_the_scan_of_a_real_server_says_what_is_plain(
    real: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database and the storage of this test speak no TLS, and the scan finds both."""
    write(tmp_path / "secrets", NEW)
    with running(real, monkeypatch) as server:
        found = {it["title"]: it for it in server.ask("ana", "POST", f"{API}/scan").json()}
        assert found["The database"]["state"] == found["The storage"]["state"] == "plain"
        assert server.ask("ben", "POST", f"{API}/scan").status_code == 403
