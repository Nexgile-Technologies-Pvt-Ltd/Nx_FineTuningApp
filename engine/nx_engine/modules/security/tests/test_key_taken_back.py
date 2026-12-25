"""The customer takes the key of a real server back, and gives it again (#193).

A server on PostgreSQL and object storage, with the real thread that asks the key service, and jobs in processes
of their own. `docs/decisions/E20.9.md` has the times with the values that the app uses.
"""

from __future__ import annotations

import io
import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.security import AuditFilter, ServerKeyLockedError
from nx_engine.contracts.serving import ModelRef, Purpose, Serving
from nx_engine.core import artifacts, db, jobs, registry
from nx_engine.core.api import create_app
from nx_engine.core.jobs import JobState
from nx_engine.core.models import FileRow
from nx_engine.core.settings import Settings
from nx_engine.fakes.serving import FakeServing
from nx_engine.modules.security.identity.roles import Role
from nx_engine.modules.security.key_service import keeper, settings
from nx_engine.modules.security.key_service.keeper import KeyState
from nx_engine.modules.security.service import SecurityService, for_workspace
from nx_engine.modules.security.tests import locked_jobs  # noqa: F401 - it names the jobs
from nx_engine.modules.security.tests.team_server import CLAIMS, TeamServer
from nx_engine.modules.security.tests.vaults import RealVault, real_vault

POLICY = 'path "transit/+/nx" { capabilities = ["update"] }'
LINE, VERSION = "01900000-0000-7000-8000-0000000000c1", "01900000-0000-7000-8000-0000000000c2"
TEXT, OTHER = "a made-up document", "a made-up document of one project"
VALUE = "made-up value of a password"


@pytest.fixture
def openbao(tmp_path: Path) -> Iterator[RealVault]:
    with real_vault(tmp_path) as ask:
        ask("POST", "sys/mounts/transit", {"type": "transit"})
        ask("POST", "transit/keys/nx", {})
        ask("PUT", "sys/policies/acl/nx", {"policy": POLICY})
        ask("POST", "sys/auth/approle", {"type": "approle"})
        ask("POST", "auth/approle/role/nx", {"token_policies": "nx", "token_ttl": "1h"})
        role = ask("GET", "auth/approle/role/nx/role-id")["data"]["role_id"]
        login = ask("POST", "auth/approle/role/nx/secret-id", {})["data"]["secret_id"]
        secrets = tmp_path / "secrets"
        secrets.mkdir()
        given = {
            "kind": "hashicorp", "address": ask.address, "key": "nx",
            "way": "credential", "client_id": role,
        }  # fmt: skip
        (secrets / settings.FILE).write_text(json.dumps(given), "utf-8")
        (secrets / settings.LOGIN).write_text(f"{login}\n", "utf-8")
        yield ask


@contextmanager
def signed_in(given: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TeamServer]:
    assert given.server
    app = create_app(replace(given, server=replace(given.server, sign_in=True)))
    with TestClient(app, "http://nx.example.com", raise_server_exceptions=False) as client:
        assert client.get("/health/ready").status_code == 200, client.get("/health/ready").text
        server = TeamServer(client)
        monkeypatch.setattr(for_workspace().identity, "caller_with", server._find)
        server.everywhere("ana", Role.ADMIN)
        server.everywhere("ben", Role.BUILDER)
        yield server


def until(is_so: Callable[[], object], seconds: float = 30) -> float:
    begin = time.monotonic()
    while not is_so():
        assert time.monotonic() - begin < seconds, "it takes too long"
        time.sleep(0.02)
    return time.monotonic() - begin


def state(security: SecurityService) -> KeyState:
    assert security.key_keeper
    return security.key_keeper.report().state


def is_in(job: str, *states: JobState) -> bool:
    return jobs.get(job).state in states


def test_the_customer_takes_the_key_back(
    real: Settings,
    openbao: RealVault,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(keeper, "EVERY", 0.2)
    monkeypatch.setattr(keeper, "AGAIN", 0.2)
    with signed_in(real, monkeypatch) as server:
        security = for_workspace()
        security.secrets.put("llm/openai/api-key", VALUE)
        digest = artifacts.put(io.BytesIO(TEXT.encode()), "documents")
        of_project = artifacts.put(io.BytesIO(OTHER.encode()), "documents", project_id=CLAIMS)
        serving = cast(FakeServing, registry.get(Serving))
        serving.switch(LINE, VERSION)
        serving.start(ModelRef.version(VERSION), Purpose.EVALUATION)
        given = {"digest": digest, "text": TEXT, "rounds": 60, "seconds": 600}
        reads = jobs.submit("test.read_again", given, title="Reads")
        holds = jobs.submit("test.hold_on", given, title="Holds")
        until(lambda: is_in(reads, JobState.RUNNING) and is_in(holds, JobState.RUNNING))
        assert server.ask("ben", "GET", "core/jobs").status_code == 200

        # The customer takes it back: the policy of the app does not let it use the key any more.
        openbao("PUT", "sys/policies/acl/nx", {"policy": 'path "none" { capabilities = [] }'})
        took = until(lambda: state(security) is KeyState.LOCKED)
        assert took < 5
        with pytest.raises(ServerKeyLockedError):
            artifacts.open(digest)
        with pytest.raises(ServerKeyLockedError):
            artifacts.open(of_project, project_id=CLAIMS)
        with pytest.raises(ServerKeyLockedError):
            security.secrets.get("llm/openai/api-key")
        with pytest.raises(ServerKeyLockedError):
            artifacts.check(digest)
        with db.read_session() as session:
            row = session.get(FileRow, (artifacts.SHARED, digest))
            assert row and row.state == artifacts.FileState.OK, "locked is not damaged"
        until(lambda: is_in(reads, JobState.PAUSED) and is_in(holds, JobState.CANCELLED))
        waits = jobs.submit("test.read_again", given | {"rounds": 1}, title="Waits")

        for path in ("core/jobs", "projects", "core/info"):
            answer = server.ask("ben", "GET", path)
            assert answer.status_code == 503, path
            assert answer.json()["code"] == "security.server_key_locked"
        shown = server.ask("ana", "GET", "security/protection").json()["key"]
        assert shown["state"] == "locked" and shown["locked_at"]
        assert "does not open the key" in shown["problem"], shown["problem"]
        asked = server.ask("ana", "POST", "security/protection/key/ask")
        assert asked.json()["state"] == "locked"
        refused = server.ask("ana", "POST", "security/protection/key/lock-again")
        assert refused.json()["code"] == "security.server_key_locked", "it has no key to lock"
        parts = server.ask("ana", "POST", "security/console/ask").json()
        assert next(it for it in parts if it["id"] == "key_service")["state"] == "broken"
        assert server.ask("ben", "GET", "core/status").status_code == 200, "the app can still open"
        assert server.client.get("/health/ready").status_code == 200, "the admin can still see why"
        assert is_in(waits, JobState.QUEUED)
        assert not serving.routes() and not serving.endpoints(), "a model has its weights in memory"

        # And gives it again.
        openbao("PUT", "sys/policies/acl/nx", {"policy": POLICY})
        until(lambda: state(security) is KeyState.WORKS)
        assert security.secrets.get("llm/openai/api-key").reveal() == VALUE
        assert server.ask("ben", "GET", "core/jobs").status_code == 200
        until(lambda: is_in(reads, JobState.SUCCEEDED) and is_in(waits, JobState.SUCCEEDED))
        until(lambda: is_in(holds, JobState.RUNNING))
        jobs.cancel(holds)
        until(lambda: serving.route(LINE))
        said = [it.action for it in security.audit.search(AuditFilter(object_id="server")).entries]
        for action in ("server_key_made", "server_key_locked", "server_key_open_again"):
            assert said.count(f"security.{action}") == 1, action

        # A new version of the key. No data is encrypted again, and the old version may go.
        openbao("POST", "transit/keys/nx/rotate")
        again = server.ask("ana", "POST", "security/protection/key/lock-again")
        assert again.status_code == 200 and again.json()["seconds"] < 5
        openbao("POST", "transit/keys/nx/config", {"min_decryption_version": 2})
        asked = server.ask("ana", "POST", "security/protection/key/ask").json()
        assert asked["state"] == "works" and asked["kind"].startswith("HashiCorp Vault or OpenBao")
        for name, text in ((digest, TEXT), (of_project, OTHER)):
            with artifacts.open(name, project_id=CLAIMS) as file:
                assert file.read() == text.encode()
        assert server.ask("ben", "POST", "security/protection/key/ask").status_code == 403


def test_the_key_service_is_down(
    real: Settings,
    openbao: RealVault,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(keeper, "EVERY", 0.2)
    monkeypatch.setattr(keeper, "AGAIN", 0.2)
    monkeypatch.setattr(keeper, "GOES_ON", 3.0)
    with signed_in(real, monkeypatch):
        security = for_workspace()
        digest = artifacts.put(io.BytesIO(TEXT.encode()), "documents")
        openbao("PUT", "sys/seal")
        until(lambda: state(security) is KeyState.NO_ANSWER)
        with artifacts.open(digest) as file:
            assert file.read() == TEXT.encode(), "it goes on for a while"
        took = until(lambda: state(security) is KeyState.LOCKED)
        assert 1 < took < 6
        with pytest.raises(ServerKeyLockedError):
            artifacts.open(digest)


def test_what_was_stopped_goes_on_after_a_restart(
    real: Settings,
    openbao: RealVault,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The server ends while its key is locked, and starts when it is there again."""
    monkeypatch.setattr(keeper, "EVERY", 0.2)
    monkeypatch.setattr(keeper, "AGAIN", 0.2)
    with signed_in(real, monkeypatch):
        security = for_workspace()
        digest = artifacts.put(io.BytesIO(TEXT.encode()), "documents")
        given = {"digest": digest, "text": TEXT, "rounds": 40}
        reads = jobs.submit("test.read_again", given, title="Reads")
        until(lambda: is_in(reads, JobState.RUNNING))
        openbao("PUT", "sys/policies/acl/nx", {"policy": 'path "none" { capabilities = [] }'})
        until(lambda: is_in(reads, JobState.PAUSED))
        assert state(security) is KeyState.LOCKED
    with TestClient(create_app(real), "http://nx.example.com") as client:
        assert client.get("/health/ready").status_code == 503, "without its key it does not start"
    openbao("PUT", "sys/policies/acl/nx", {"policy": POLICY})
    with signed_in(real, monkeypatch):
        until(lambda: is_in(reads, JobState.SUCCEEDED))
