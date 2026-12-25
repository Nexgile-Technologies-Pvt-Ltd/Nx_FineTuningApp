"""The settings of the organisation (DSK-17), as other modules and the team servers see them."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.desktop import (
    Desktop,
    ManagedConnection,
    ManagedSettings,
    ServerNotFoundError,
    SetByOrganisationError,
)
from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.core import db, registry
from nx_engine.modules.desktop.managed import NOTHING_ALLOWED, VARIABLE, from_environment
from nx_engine.modules.desktop.models import ServerRow
from nx_engine.modules.desktop.servers.service import TeamServersService
from sqlalchemy import select

BASE = "/api/v1/desktop/team-servers"
OURS, OTHER = "https://nx.example.com", "https://other.example.com:8443"


def said(**values: Any) -> str:
    nothing = dict.fromkeys(("allowed_hosts", "model_store", "team_server", "update_address"))
    return json.dumps(nothing | values)


def test_without_an_organisation_the_user_decides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(VARIABLE, raising=False)
    settings = from_environment()
    assert settings == ManagedSettings()
    assert settings.may_connect("anywhere.example.org", 443)


def test_reads_what_the_app_hands_over(monkeypatch: pytest.MonkeyPatch) -> None:
    text = said(
        allowed_hosts=["hub.example.com"],
        model_store="https://models.example.com/base",
        team_server=OTHER,
        update_address="https://updates.example.com",
    )
    monkeypatch.setenv(VARIABLE, text)
    assert from_environment() == ManagedSettings(
        allowed_hosts=("hub.example.com",),
        model_store="https://models.example.com/base",
        team_server=OTHER,
        connections=(
            ManagedConnection(
                host="updates.example.com", port=443, purpose=EgressPurpose.APP_UPDATE
            ),
            ManagedConnection(
                host="models.example.com", port=443, purpose=EgressPurpose.MODEL_DOWNLOAD
            ),
            ManagedConnection(
                host="other.example.com", port=8443, purpose=EgressPurpose.TEAM_SERVER
            ),
        ),
    )


@pytest.mark.parametrize("text", ["{", "[]", "{}", said(team_server=5), said(model_store="x")])
def test_what_cannot_be_read_allows_nothing(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setenv(VARIABLE, text)
    settings = from_environment()
    assert settings == NOTHING_ALLOWED
    assert not settings.may_connect("nx.example.com", 443)


@pytest.mark.parametrize(
    ("host", "port", "may"),
    [
        ("hub.example.com", 443, True),
        ("HUB.example.com.", 8000, True),
        ("evil-hub.example.com", 443, False),
        ("hub.example.com.evil.test", 443, False),
        ("eu.models.example.com", 443, True),
        ("models.example.com", 443, False),  # as with the rules of the user
        ("nx.example.com", 8443, True),
        ("nx.example.com", 443, False),
        ("updates.example.com", 443, True),  # the organisation has set this address itself
        ("updates.example.com", 80, False),
    ],
)
def test_which_hosts_may_be_reached(host: str, port: int, may: bool) -> None:
    updates = ManagedConnection(
        host="updates.example.com", port=443, purpose=EgressPurpose.APP_UPDATE
    )
    settings = ManagedSettings(
        allowed_hosts=("hub.example.com", "*.models.example.com", "nx.example.com:8443"),
        connections=(updates,),
    )
    assert settings.may_connect(host, port) is may


# -- the team server ------------------------------------------------------------------------------ #


@pytest.fixture
def servers(client: TestClient) -> Iterator[TeamServersService]:
    """Those of the open workspace, where a test can change what the organisation says."""
    found = registry.get(Desktop).servers
    assert isinstance(found, TeamServersService)
    yield found


def add_by_hand(servers: TeamServersService, address: str) -> str:
    """As the user does it, without a server that answers."""
    servers._add_managed(address)
    with db.session() as session:
        row = session.scalars(select(ServerRow).where(ServerRow.address == address)).one()
        row.is_managed = False
        return row.id


def addresses(servers: TeamServersService) -> list[tuple[str, bool]]:
    return [(it.address, it.is_managed) for it in servers.all()]


def test_the_team_server_of_the_organisation_is_there_by_itself(
    client: TestClient, servers: TeamServersService
) -> None:
    servers._managed = ManagedSettings(team_server=OURS)
    (server,) = client.get(BASE).json()["items"]
    assert (server["address"], server["name"]) == (OURS, "nx.example.com")
    assert server["is_managed"] is True
    assert client.get(BASE).json()["items"] == [server]  # once
    (rule,) = [it for it in registry.get(Security).egress.rules() if it.host == "nx.example.com"]
    assert (rule.purpose, rule.internal) == (EgressPurpose.TEAM_SERVER, True)

    refused = client.delete(f"{BASE}/{server['id']}")
    assert (refused.status_code, refused.json()["code"]) == (403, "desktop.set_by_organisation")
    for path in ("", "/look"):
        refused = client.post(BASE + path, json={"address": OTHER, "name": "Mine"})
        assert (refused.status_code, refused.json()["code"]) == (403, "desktop.set_by_organisation")
        assert "nx.example.com" in refused.json()["detail"]


def test_the_own_servers_come_back_without_the_organisation(servers: TeamServersService) -> None:
    own = add_by_hand(servers, OTHER)
    servers._managed = ManagedSettings(team_server=OURS)
    assert addresses(servers) == [(OURS, True)]
    with pytest.raises(ServerNotFoundError):
        servers.get(own)
    servers._managed = ManagedSettings()
    assert addresses(servers) == [(OTHER, False)]
    assert "nx.example.com" not in {it.host for it in registry.get(Security).egress.rules()}


def test_an_own_server_that_the_organisation_sets_too_stays(servers: TeamServersService) -> None:
    add_by_hand(servers, OURS)
    servers._managed = ManagedSettings(team_server=OURS)
    assert addresses(servers) == [(OURS, True)]
    servers._managed = ManagedSettings()
    assert addresses(servers) == [(OURS, False)]


def test_a_value_that_is_not_valid_means_no_server(servers: TeamServersService) -> None:
    servers._managed = NOTHING_ALLOWED
    assert servers.all() == []
    with pytest.raises(SetByOrganisationError, match="does not allow"):
        servers.look(OURS)
