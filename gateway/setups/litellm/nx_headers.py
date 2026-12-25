"""A callback for LiteLLM: it tells Nx which agent and which task a request belongs to.

Put this file next to LiteLLM's ``config.yaml``. It changes only the requests that go to the
address in ``NX_ADDRESS``, so that no other provider learns the names of your agents.

The agent is named by the LiteLLM key that it uses: by ``nx_agent`` in the metadata of the key,
or else by the alias of the key. This is the last part of the agent's address in Nx.
"""

import hashlib
import hmac
import os
import time
from typing import Any

from litellm.integrations.custom_logger import CustomLogger  # type: ignore # llm: only headers


def _headers(agent: str, task: str, request_id: str, key: str) -> dict[str, str]:
    at = int(time.time())
    text = f"{at}\n{agent}\n{task}".encode()
    headers = {
        "x-nx-agent": agent,
        "x-nx-signature": f"t={at},v1={hmac.new(key.encode(), text, hashlib.sha256).hexdigest()}",
        # The same each time that LiteLLM or the agent repeats a request. Nx asks the model once.
        "x-nx-request-id": request_id,
    }
    return headers | ({"x-nx-task": task} if task else {})


class NxHeaders(CustomLogger):  # type: ignore[misc]
    async def async_pre_call_deployment_hook(
        self, kwargs: dict[str, Any], call_type: Any
    ) -> dict[str, Any] | None:
        if str(kwargs.get("api_base", "")).rstrip("/") != os.environ["NX_ADDRESS"].rstrip("/"):
            return None
        about = kwargs.get("metadata") or kwargs.get("litellm_metadata") or {}
        key = about.get("user_api_key_auth_metadata") or {}
        agent = key.get("nx_agent") or about.get("user_api_key_alias")
        if not agent:
            raise ValueError("This LiteLLM key has no alias, so Nx cannot know the agent.")
        asked = {name.lower(): value for name, value in (about.get("headers") or {}).items()}
        extra = {
            name: value
            for name, value in (kwargs.get("extra_headers") or {}).items()
            if not name.lower().startswith("x-nx-")
        }
        request_id = asked.get("idempotency-key") or kwargs["litellm_call_id"]
        named = _headers(agent, asked.get("x-nx-task", ""), request_id, os.environ["NX_KEY"])
        return kwargs | {"extra_headers": extra | named}


nx_headers = NxHeaders()
