"""How much a key may ask for in one minute."""

from __future__ import annotations

import asyncio

import pytest
from openai import RateLimitError

from nx_gateway.errors import GatewayError
from nx_gateway.limits import RateLimits
from nx_gateway.settings import Key

from .conftest import Gateway, digest, request, until
from .standin import StandIn


class Clock:
    now = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


def key(requests: int | None = None, tokens: int | None = None, name: str = "key-1") -> Key:
    return Key(
        id=name,
        agent_id="agent-1",
        digest=digest(name),
        requests_per_minute=requests,
        tokens_per_minute=tokens,
    )


def refusal(limits: RateLimits, of: Key, input_tokens: int = 1, output: int = 0) -> GatewayError:
    with pytest.raises(GatewayError) as found:
        limits.admit(of, input_tokens=input_tokens, output_tokens=output)
    return found.value


def test_the_last_sixty_seconds_count(clock: Clock) -> None:
    limits, two = RateLimits(clock), key(requests=2)
    limits.admit(two, input_tokens=1, output_tokens=0)
    clock.now += 45.5
    limits.admit(two, input_tokens=1, output_tokens=0)

    error = refusal(limits, two)
    assert (error.status, error.code) == (429, "router.too_many_requests")
    assert error.headers == {"retry-after": "15", "retry-after-ms": "14500"}
    assert "2 requests a minute" in error.message
    assert error.next_step == "Wait 15 seconds, then send it again."

    clock.now += 14.4
    assert refusal(limits, two).headers["retry-after"] == "1"
    clock.now += 0.1
    limits.admit(two, input_tokens=1, output_tokens=0)
    # A refused request did not count, so the next place is free after the second one.
    assert refusal(limits, two).headers["retry-after"] == "46"


def test_tokens_count_with_their_estimate_until_the_real_number_is_known(clock: Clock) -> None:
    limits, some = RateLimits(clock), key(tokens=1_000)
    open_request = limits.admit(some, input_tokens=100, output_tokens=500)
    assert refusal(limits, some, 100, 500).code == "router.too_many_tokens"
    open_request.end(150)
    second = limits.admit(some, input_tokens=100, output_tokens=500)

    # It needed more than it said. Nobody could know, but the next one waits for it.
    clock.now += 30
    second.end(2_000)
    error = refusal(limits, some)
    assert error.headers["retry-after"] == "60"
    clock.now += 60
    limits.admit(some, input_tokens=1, output_tokens=0)


def test_a_long_answer_that_was_not_expected_counts_when_it_ends(clock: Clock) -> None:
    limits, some = RateLimits(clock), key(tokens=1_000)
    slow = limits.admit(some, input_tokens=100, output_tokens=500)
    clock.now += 300
    limits.admit(some, input_tokens=100, output_tokens=900).end(0)
    slow.end(1_600)
    assert refusal(limits, some).headers["retry-after"] == "60"


def test_a_request_that_can_never_fit(clock: Clock) -> None:
    limits, some = RateLimits(clock), key(tokens=1_000)
    error = refusal(limits, some, 1_001)
    assert (error.status, error.code) == (413, "router.request_above_token_limit")
    assert "retry-after" not in error.headers

    # Only the longest possible answer is above the limit. That is no reason to refuse for good.
    limits.admit(some, input_tokens=400, output_tokens=4_000).end(450)
    assert refusal(limits, some, 400, 4_000).status == 429
    clock.now += 60
    limits.admit(some, input_tokens=400, output_tokens=4_000)


def test_keys_that_replaced_each_other_share_their_limits(clock: Clock) -> None:
    limits = RateLimits(clock)
    old = key(requests=2)
    new = key(requests=2, name="key-2").model_copy(update={"replaces": "key-1"})
    limits.admit(old, input_tokens=1, output_tokens=0)
    limits.admit(new, input_tokens=1, output_tokens=0)
    refusal(limits, old)
    refusal(limits, new)
    limits.admit(key(requests=2, name="key-3"), input_tokens=1, output_tokens=0)

    limits.keep([new])
    refusal(limits, new)
    limits.keep([])
    limits.admit(new, input_tokens=1, output_tokens=0)


# Through the gateway


@pytest.mark.anyio
async def test_the_official_client_sees_the_usual_error(gateway: Gateway) -> None:
    gateway.document["keys"][0]["requests_per_minute"] = 1
    gateway.apply()

    async def ask() -> None:
        await gateway.openai.embeddings.create(model="auto", input=["Hello"])

    await ask()
    with pytest.raises(RateLimitError) as found:
        await ask()
    assert found.value.code == "router.too_many_requests"
    assert 1 <= int(found.value.response.headers["retry-after"]) <= 60
    _, refused = await gateway.entries(2)
    assert (refused["result"], refused["status"], refused["key_id"]) == ("refused", 429, "key-1")

    # Another agent has its own limits.
    other = {"authorization": "Bearer nx-another-sample-key-for-tests"}
    path = "/agents/service/v1/chat/completions"
    assert (await gateway.http.post(path, json=request(), headers=other)).status_code == 200


@pytest.mark.anyio
async def test_new_settings_do_not_start_the_minute_again(gateway: Gateway) -> None:
    gateway.document["keys"][0]["requests_per_minute"] = 2
    gateway.apply()
    assert (await gateway.ask()).status_code == 200
    gateway.document["keys"][0]["requests_per_minute"] = 1
    gateway.apply()
    assert (await gateway.ask()).status_code == 429


@pytest.mark.anyio
@pytest.mark.parametrize("limit", ["requests", "tokens"])
async def test_many_requests_at_once_near_the_limit(
    gateway: Gateway, standin: StandIn, limit: str
) -> None:
    """300 callers at the same moment. Each request may use up to 100 tokens, and the
    stand-in reports 17."""
    values = {"requests_per_minute": 40} if limit == "requests" else {"tokens_per_minute": 4_000}
    gateway.document["keys"][0] |= values
    gateway.apply()
    standin.plan.hold = asyncio.Event()
    needed = len(gateway.http.build_request("POST", "/", json=request(max_tokens=99)).content) // 4
    exact = request(max_tokens=100 - needed)

    async def ask() -> int:
        return (await gateway.http.post(gateway.path, json=exact)).status_code

    # No model answers before the last of them was let in or refused.
    asking = [asyncio.create_task(ask()) for _ in range(300)]
    await until(lambda: sum(one.done() for one in asking) + len(standin.requests) == 300, 20)
    standin.plan.hold.set()
    first = await asyncio.gather(*asking)
    assert sorted(set(first)) == [200, 429]
    assert first.count(200) == len(standin.requests) == 40

    # The answers were shorter than they could be, so more fit in: 4,000 - 40 x 17 tokens.
    second = await asyncio.gather(*(ask() for _ in range(300)))
    if limit == "requests":
        assert second.count(200) == 0
    else:
        used = 17 * len(standin.requests)
        assert second.count(200) >= 33
        assert used <= 4_000
    await until(lambda: standin.open == 0)
