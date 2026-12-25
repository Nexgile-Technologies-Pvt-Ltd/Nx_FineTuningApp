# Webhooks

The app can tell a program of yours when somebody has to decide, when work has failed, when a live model changes, or when a budget is nearly used up.

## Set it up

1. In the app, open “Messages” and add a channel of the kind “Webhook”, with the address of your program. Use `https://`.
2. The app shows a signing key once. It begins with `whsec_`. Keep it where your program keeps its passwords.
3. Add a rule that says which messages go to this channel.

## What arrives

A `POST` with JSON. It names the project, the model line and what happened, and never the text of a document.

```json
{
  "type": "nx.needs_attention",
  "timestamp": "2026-12-01T09:00:00+00:00",
  "data": {
    "summary": "SAMPLE 1 decision",
    "items": [
      {
        "about": "approval",
        "title": "A dataset waits for a decision",
        "reason": "SAMPLE reason",
        "count": 1,
        "place": "Claims, Travel claims",
        "at": "2026-12-01T08:59:00+00:00",
        "link": "https://nx.example/…"
      }
    ],
    "left_out": 0
  }
}
```

- `about` is `approval`, `failure`, `drift` or `budget`.
- `count` says how many of the same kind are in this one item.
- `left_out` says how many more there are that the message does not name.

Answer with a status from 200 to 299 within 10 seconds. With any other answer, the app sends it again, for up to 24 hours.

## Is it real, and is it new?

Everybody who knows your address can send something there. So check each message before you believe it. The [Python package](sdk.md) does it in one line, and [receive_webhooks.py](examples/sdk/receive_webhooks.py) is a whole receiver.

```
python receive_webhooks.py 8080
```

`webhooks.check(body, headers, key)` looks at three things, and raises `WebhookRefused` when one is wrong:

- **The signature.** Only the app and you know the key. Give the body exactly as it arrived.
- **The age.** A message that is more than five minutes old is refused, so nobody can record one and send it again later.
- **The form.** It is a message of this app.

**A message can come twice**, when your answer got lost on the way. It then has the same `webhook-id`, which is `message.id`. Keep the IDs that you have seen, as the example does.

**To replace the key**, add a second channel with the same address, and give `check` both keys. Then delete the old channel.

## In another language

The app follows [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks). There are libraries for most languages. To check it by hand:

1. Put together `webhook-id`, a dot, `webhook-timestamp`, a dot, and the body.
2. Take the key without `whsec_` and decode it from Base64.
3. Calculate HMAC-SHA256 of the text with this key, and write it as Base64.
4. One of the words in `webhook-signature` has to be `v1,` and this result. Compare them with a function that always takes the same time.
5. `webhook-timestamp` is in seconds since 1970. Refuse it when it is more than 300 seconds away from now.
