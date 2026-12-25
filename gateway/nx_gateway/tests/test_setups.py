"""The setups for other gateways that the guide shows, without these gateways.

``test_other_gateways.py`` runs them for real, where LiteLLM, Kong and Portkey are at hand.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from nx_gateway.behind import sign
from nx_gateway.settings import Timeouts

GATEWAY = Path(__file__).parents[2]
SETUPS = GATEWAY / "setups"
GUIDE = GATEWAY / "guides/behind-another-gateway.md"
ADDRESS = "http://127.0.0.1:4700/agents/front/v1"
KEY = "nx-sample-key-of-another-gateway"


def _setup(name: str) -> Any:
    return yaml.safe_load((SETUPS / name).read_text(encoding="utf-8"))


def test_the_time_limits_in_front_are_longer_than_ours() -> None:
    ours = Timeouts().total_seconds
    [model] = _setup("litellm/config.yaml")["model_list"]
    [service] = _setup("kong/kong.yaml")["services"]
    portkey = _setup("portkey/config.json")
    limits = [
        model["litellm_params"]["timeout"],
        model["litellm_params"]["stream_timeout"],
        service["read_timeout"] / 1000,
        portkey["request_timeout"] / 1000,
    ]
    assert all(ours < limit < ours + 60 for limit in limits)


def test_nobody_in_front_repeats_or_keeps_answers() -> None:
    litellm = _setup("litellm/config.yaml")
    assert litellm["router_settings"]["num_retries"] == 0
    assert litellm["litellm_settings"]["cache"] is False
    [service] = _setup("kong/kong.yaml")["services"]
    assert service["retries"] == 0
    assert "proxy-cache" not in {plugin["name"] for plugin in service["plugins"]}
    portkey = _setup("portkey/config.json")
    assert portkey["retry"]["attempts"] == 0
    assert "cache" not in portkey


def test_the_guide_names_the_versions_that_were_tested() -> None:
    script = (SETUPS / "try_them.py").read_text(encoding="utf-8")
    guide = GUIDE.read_text(encoding="utf-8")
    for name in ("LITELLM", "KONG", "PORTKEY", "PORTKEY_SERVER"):
        found = re.search(rf'^{name} = "([\d.]+)"$', script, re.MULTILINE)
        assert found and found[1] in guide, name


class _CustomLogger:
    """In place of the class of LiteLLM, which is not a part of our app."""


@pytest.fixture
def nx_headers(monkeypatch: pytest.MonkeyPatch) -> Any:
    stand_in = ModuleType("litellm.integrations.custom_logger")
    stand_in.CustomLogger = _CustomLogger  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litellm", ModuleType("litellm"))
    monkeypatch.setitem(sys.modules, "litellm.integrations", ModuleType("litellm.integrations"))
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger", stand_in)
    monkeypatch.setenv("NX_ADDRESS", ADDRESS + "/")
    monkeypatch.setenv("NX_KEY", KEY)
    module = ModuleType("nx_headers")
    exec((SETUPS / "litellm/nx_headers.py").read_text(encoding="utf-8"), module.__dict__)
    return module.__dict__["nx_headers"]


def asked(**about: Any) -> dict[str, Any]:
    headers = {"X-Nx-Task": "Claims triage", "X-Nx-Agent": "claims"}
    about = {"user_api_key_alias": "service", "headers": headers} | about
    return {"api_base": ADDRESS, "litellm_call_id": "call-1", "metadata": about}


@pytest.mark.anyio
async def test_the_callback_for_litellm_signs_as_we_expect(nx_headers: Any) -> None:
    before = asked() | {"extra_headers": {"X-Nx-Agent": "claims", "x-other": "stays"}}
    after = await nx_headers.async_pre_call_deployment_hook(before, None)
    headers = after["extra_headers"]
    at = int(headers["x-nx-signature"].split(",")[0].removeprefix("t="))
    assert headers == {
        "x-other": "stays",
        "x-nx-agent": "service",
        "x-nx-task": "Claims triage",
        "x-nx-request-id": "call-1",
        "x-nx-signature": sign(KEY, at, "service", "Claims triage"),
    }


@pytest.mark.anyio
async def test_the_callback_for_litellm_with_other_keys_and_addresses(nx_headers: Any) -> None:
    hook = nx_headers.async_pre_call_deployment_hook
    # A name in the metadata of the key counts more than its alias.
    named = await hook(asked(user_api_key_auth_metadata={"nx_agent": "claims-2"}), None)
    assert named["extra_headers"]["x-nx-agent"] == "claims-2"
    # The ID of the agent counts more than that of LiteLLM.
    repeated = await hook(asked(headers={"idempotency-key": "agent-1"}), None)
    assert repeated["extra_headers"]["x-nx-request-id"] == "agent-1"
    assert "x-nx-task" not in repeated["extra_headers"]
    # Another provider learns nothing about the agents.
    assert await hook(asked() | {"api_base": "https://models.example/v1"}, None) is None
    with pytest.raises(ValueError, match="has no alias"):
        await hook(asked(user_api_key_alias=None), None)


def test_the_setup_for_portkey_is_plain_json() -> None:
    config = json.loads((SETUPS / "portkey/config.json").read_text(encoding="utf-8"))
    assert config["forward_headers"] == ["x-nx-task", "x-nx-request-id"]
