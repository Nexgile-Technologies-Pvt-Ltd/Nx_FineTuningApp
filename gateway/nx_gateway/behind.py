"""Behind a gateway that the customer already has (RTR-18).

Such a gateway has one key of ours and passes on the requests of many agents. In two headers
it names the agent and the task. An agent could set these headers itself, and many gateways
pass on whatever they get. So the names count only with a signature, made with our key, which
only the gateway has:

    x-nx-agent: claims
    x-nx-task: Claims triage
    x-nx-signature: t=1767225600,v1=<HMAC-SHA256 of "1767225600\\nclaims\\nClaims triage">

This needs no second secret, and the app does not have to store one: the key arrives with the
request, and its digest shows that it is the right one.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Iterable, Mapping
from datetime import datetime

from nx_gateway.errors import GatewayError
from nx_gateway.settings import Agent, SpeaksFor

AGENT_HEADER = "x-nx-agent"
TASK_HEADER = "x-nx-task"
SIGNATURE_HEADER = "x-nx-signature"

#: How far the clocks of two computers may be apart (proposed).
MOST_SECONDS_APART = 300

_SIGNATURE = re.compile(r"t=(\d{1,12}),v1=([0-9a-f]{64})")


def sign(key: str, at: int, agent: str, task: str = "") -> str:
    """What the other gateway puts into ``x-nx-signature``. ``agent`` is the last part of the
    agent's address, ``task`` the text of ``x-nx-task``, or nothing without this header."""
    words = f"{at}\n{agent}\n{task}".encode()
    return f"t={at},v1={hmac.new(key.encode(), words, hashlib.sha256).hexdigest()}"


def named_agent(
    agents: Iterable[Agent], caller: Agent, key: str, headers: Mapping[str, str], now: datetime
) -> Agent | None:
    """The agent for which ``caller`` passes on this request. None: it speaks for itself."""
    name = headers.get(AGENT_HEADER)
    if name is None:
        return None
    if caller.speaks_for is None:
        raise _refused(
            403,
            "router.agent_is_no_gateway",
            "The key of this request belongs to an agent that may not speak for others.",
            f"Leave out the header {AGENT_HEADER}, or say on the router screen that this agent "
            "is a gateway.",
        )
    _check_signature(name, key, headers, now)
    for agent in agents:
        if agent.slug == name and (
            caller.speaks_for is SpeaksFor.EVERY_AGENT or agent.project_id == caller.project_id
        ):
            return agent
    raise _refused(
        403,
        "router.agent_unknown",
        "This gateway may not speak for an agent with this name, or there is no such agent.",
        f"Put the last part of the agent's address into the header {AGENT_HEADER}, as the router "
        "screen shows it.",
    )


def _check_signature(name: str, key: str, headers: Mapping[str, str], now: datetime) -> None:
    found = _SIGNATURE.fullmatch(headers.get(SIGNATURE_HEADER, "").replace(" ", ""))
    if found is None:
        raise _refused(
            401,
            "router.signature_missing",
            f"The header {AGENT_HEADER} came without a signature that can be read.",
            f"The gateway in front has to send {SIGNATURE_HEADER}, see the guide.",
        )
    at = int(found[1])
    if abs(now.timestamp() - at) > MOST_SECONDS_APART:
        raise _refused(
            401,
            "router.signature_too_old",
            f"The signature is more than {MOST_SECONDS_APART // 60} minutes away from the clock "
            "of this computer.",
            "Set the clocks of both computers right.",
        )
    if not hmac.compare_digest(sign(key, at, name, headers.get(TASK_HEADER, "")), found[0]):
        raise _refused(
            401,
            "router.signature_refused",
            f"The signature does not fit the headers {AGENT_HEADER} and {TASK_HEADER}.",
            "Sign with the key that the gateway in front uses for this address, see the guide.",
        )


def _refused(status: int, code: str, message: str, next_step: str) -> GatewayError:
    kind = "authentication_error" if status == 401 else "permission_error"
    return GatewayError(status, code, message, next_step, kind=kind)
