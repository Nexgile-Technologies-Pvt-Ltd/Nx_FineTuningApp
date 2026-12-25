from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from ..nx_finetuning import NxError, webhooks

NOW = 1_800_000_000
KEY = "whsec_" + base64.b64encode(b"SAMPLE key with 32 bytes, no more").decode()
NEXT_KEY = "whsec_" + base64.b64encode(b"SAMPLE key for the time after it.").decode()
BODY = json.dumps(
    {"type": "nx.needs_attention", "data": {"summary": "1 decision – SAMPLE", "items": []}}
).encode()


def headers(
    body: bytes = BODY, *, key: str = KEY, at: int = NOW, message_id: str = "m1"
) -> dict[str, str]:
    text = f"{message_id}.{at}.".encode() + body
    raw = base64.b64decode(key.removeprefix("whsec_"))
    signature = base64.b64encode(hmac.new(raw, text, hashlib.sha256).digest()).decode()
    return {
        "Webhook-Id": message_id,
        "Webhook-Timestamp": str(at),
        "Webhook-Signature": f"v1,{signature}",
    }


def test_the_example_of_the_standard() -> None:
    """From https://github.com/standard-webhooks/standard-webhooks, `libraries/python/tests`."""
    key = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
    text = b'msg_p5jXN8AQM9LWM0D4loKWxJek.1614265330.{"test": 2432232314}'
    raw = base64.b64decode(key.removeprefix("whsec_"))
    ours = base64.b64encode(hmac.new(raw, text, hashlib.sha256).digest()).decode()
    assert ours == "g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="


def test_a_message_of_the_app() -> None:
    message = webhooks.check(BODY, headers(), KEY, now=NOW + 20)
    assert (message.id, message.type) == ("m1", "nx.needs_attention")
    assert message.data["summary"] == "1 decision – SAMPLE"
    assert message.sent_at.timestamp() == NOW


@pytest.mark.parametrize("seconds", [301, -301, 86_400])
def test_an_old_message_is_refused(seconds: int) -> None:
    with pytest.raises(webhooks.WebhookRefused, match="seconds"):
        webhooks.check(BODY, headers(), KEY, now=NOW + seconds)


@pytest.mark.parametrize(
    "changed",
    [
        {"Webhook-Id": "m2"},
        {"Webhook-Timestamp": str(NOW + 1)},
        {"Webhook-Signature": "v1,"},
        {"Webhook-Signature": "v1,not base64"},
        {"Webhook-Signature": "v1a,abc"},
        {"Webhook-Signature": ""},
        {"Webhook-Timestamp": "now"},
        {"Webhook-Timestamp": "9" * 30},
    ],
)
def test_a_changed_message_is_refused(changed: dict[str, str]) -> None:
    with pytest.raises(webhooks.WebhookRefused):
        webhooks.check(BODY, headers() | changed, KEY, now=NOW)


def test_a_changed_body_a_missing_header_and_another_key() -> None:
    with pytest.raises(webhooks.WebhookRefused, match="signature is wrong"):
        webhooks.check(BODY.replace(b"1 dec", b"9 dec"), headers(), KEY, now=NOW)
    with pytest.raises(webhooks.WebhookRefused, match="signature is wrong"):
        webhooks.check(BODY, headers(), NEXT_KEY, now=NOW)
    with pytest.raises(webhooks.WebhookRefused, match="webhook-id is missing"):
        webhooks.check(BODY, {}, KEY, now=NOW)


def test_two_keys_while_one_is_replaced() -> None:
    for key in (KEY, NEXT_KEY):
        message = webhooks.check(BODY, headers(key=key), [KEY, NEXT_KEY], now=NOW)
        assert message.id == "m1"
    both = headers() | {
        "Webhook-Signature": f"{headers(key=NEXT_KEY)['Webhook-Signature']} {headers()['Webhook-Signature']}"
    }
    assert webhooks.check(BODY, both, KEY, now=NOW).id == "m1"


def test_the_same_message_twice_has_the_same_id() -> None:
    first = webhooks.check(BODY, headers(), KEY, now=NOW)
    again = webhooks.check(BODY, headers(at=NOW + 60), KEY, now=NOW + 60)
    assert first.id == again.id


@pytest.mark.parametrize("key", ["", "whsec_", "whsec_abc", "whsec_" + "QUJD", "my password"])
def test_something_that_is_not_a_signing_key(key: str) -> None:
    """With an empty key, everybody could sign."""
    with pytest.raises(NxError, match="not a signing key"):
        webhooks.check(BODY, headers(), key, now=NOW)


def test_a_real_signature_on_something_else() -> None:
    for body in (b"", b"[]", b'{"type": "x"}', b"\xff"):
        with pytest.raises(webhooks.WebhookRefused, match="not one of"):
            webhooks.check(body, headers(body), KEY, now=NOW)
