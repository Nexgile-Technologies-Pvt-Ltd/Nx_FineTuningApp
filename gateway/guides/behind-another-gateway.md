# Nx behind a gateway that you already have

Your agents ask your own gateway, as they do today. For some models, your gateway asks Nx. Nx then
chooses the model by the policy on the router screen, and its log shows which agent asked, for which
task, and what it cost.

## What was tested

On 25 December 2026, on Linux (x86-64), with a made-up model behind Nx.

| Gateway | Version | How it was tested |
| --- | --- | --- |
| LiteLLM | 1.108.30 and 1.113.2 | The real program from PyPI, with [these files](../setups/litellm/). Its virtual keys need a database. In the test, a short function gave the alias of the key instead |
| Kong Gateway | 3.9.3 (open source) | The real program from Kong's package for Ubuntu 24.04, with [this file](../setups/kong/kong.yaml) and no database. Kong's AI plugins were not tested |
| Portkey | 1.15.2 (open source) | The real program from npm with `@hono/node-server` 1.13.5, with [this file](../setups/portkey/config.json). The container and Portkey's paid service were not run |
| Databricks | – | **Not run.** It needs an account. The steps below come from its documentation |

With each of the first three, these came through: whole answers, streams piece by piece, tool calls,
and the names of the agent and the task. You can [run the same tests](#run-the-tests-yourself).

Do not install LiteLLM 1.82.7 or 1.82.8. These two releases contained malicious code
([LiteLLM's report](https://docs.litellm.ai/blog/security-update-march-2026)).

## Choose one of two ways

In both ways your gateway keeps the keys of Nx, and your agents know only the keys of your gateway.
The open-source Portkey is different, because it keeps no keys.

| | One entry for all agents | One entry for each agent |
| --- | --- | --- |
| Use it when | Your gateway can sign a request | It cannot, or it removes headers that it does not know |
| In Nx | On **Agents**, add one agent and set **What this is** to a gateway. Your real agents are there, too | Only your real agents |
| In your gateway | One address and one key of Nx | The address and the key of each agent |
| The agent is known from | The header `x-nx-agent`, with a signature | The key |
| Shown for | LiteLLM, Kong | Portkey, Databricks. It works with every gateway |

### The signature

An agent could send the name of another agent. So a name counts only with a signature, which your
gateway makes with its Nx key. Your gateway must replace these headers when an agent sends them.

| Header | Value |
| --- | --- |
| `x-nx-agent` | The last part of the agent's address in Nx, before `/v1`. For `…/agents/claims/v1` this is `claims` |
| `x-nx-task` | The name of the task as in the policy, or no header |
| `x-nx-signature` | `t=<time>,v1=<signature>`. The time is in Unix seconds. The signature is the HMAC-SHA256 of the time, the agent and the task, with a line break (`\n`) between them, in lower-case hex. The key is the whole Nx key, with `nx-` |

The clocks may differ by 5 minutes at most. Without `x-nx-agent`, your gateway counts as one agent
with its own usual model.

### Without our headers

With one entry for each agent, the task can come in three ways:

- as the name of the model. Your gateway asks for the model `Claims triage`, not for `auto`
- with an Nx key that is for one task only
- in the header `x-nx-task`, if your gateway passes it on. It needs no signature here

## LiteLLM

1. In Nx, add an agent for LiteLLM, set **What this is** to a gateway, and make a key.
2. Put [`config.yaml`](../setups/litellm/config.yaml) and
   [`nx_headers.py`](../setups/litellm/nx_headers.py) into one folder, or take the parts over into
   your own files.
3. Set `NX_ADDRESS` to the address and `NX_KEY` to the key.
4. Give each LiteLLM key the last part of the agent's address as its alias. If the alias has to
   stay, put `{"nx_agent": "claims"}` into the metadata of the key.

Agents ask for the model `nx`. An agent names its task in the header `x-nx-task`.

`forward_client_headers_to_llm_api` is not needed. It would send every `x-` header of your agents to
the provider.

## Kong

1. In Nx, add an agent for Kong, set **What this is** to a gateway, and make a key.
2. Take over the service, the plugins and the consumers from
   [`kong.yaml`](../setups/kong/kong.yaml). The username of a consumer is the last part of the
   agent's address.
3. Set `NX_KEY` to the key, and allow the two libraries that make the signature:
   `KONG_UNTRUSTED_LUA_SANDBOX_REQUIRES=resty.openssl.hmac,resty.string`.

Agents use `http://<kong>:8000/nx/v1` as their address, and their key of Kong as the API key.

## Portkey (open source)

It keeps no keys, and it cannot sign. So the agent, or a program in front of Portkey, sends
[`config.json`](../setups/portkey/config.json) in the header `x-portkey-config`, with the address and
the Nx key of this agent.

- **Streams:** with `npx` or `npm`, version 1.15.2 answers every stream with an error (status 500),
  because it gets a newer `@hono/node-server`. It worked with 1.13.8, and failed with 1.14.4. The
  official container holds 1.13.5. With npm, add this to `package.json`:
  `"overrides": {"@portkey-ai/gateway": {"@hono/node-server": "1.13.5"}}`
- **Address:** it refuses private addresses, except for this computer. If Nx is on another one, list
  its name in `TRUSTED_CUSTOM_HOSTS`. This list replaces the usual one.

## Databricks (not run)

Databricks can ask an outside service that speaks the OpenAI format, with the provider `custom`
([documentation](https://docs.databricks.com/aws/en/machine-learning/foundation-models/external-models/)).

1. Make one endpoint for each agent.
2. Set `custom_provider_url` to the whole address, with the path:
   `https://<nx>/agents/claims/v1/chat/completions`.
3. Set the token in `bearer_token_auth` to the key of this agent, as a Databricks secret.

Databricks must reach the address from its own network. The documentation does not say what it does
with headers, repeats and time limits. So take the way without our headers, and look at the first
requests in the log of Nx.

## Time limits

Nx tries other models when one fails. If your gateway gives up earlier, the agent gets an error, and
the model has worked for nothing.

| Setting | Recommended | Reason |
| --- | --- | --- |
| Whole request in Nx (**Policy**, **When a model fails**) | 1,800 s, the starting value | Lower it when your agents never wait that long |
| Time limit in your gateway | 10 s more than in Nx, so 1,810 s | Nx then ends first, with a clear error |
| Repeats in your gateway | 0 | Nx repeats and goes on to other models by itself. More repeats only add waiting |

If your gateway has to keep a shorter limit, let it send this limit in seconds in the header
`x-nx-time-limit`. Nx then stops a little earlier and says why. In our tests, none of the three told
Nx about its limit by itself.

## Repeated requests

Some gateways send a request again when they waited too long. Nx asks the model only once if both
requests have the same ID, the same key, the same agent, the same task and the same text. The second
one gets the answer of the first one, with the header `x-nx-repeated: true`. The log has one entry,
with one cost.

- The ID is in `x-nx-request-id`. The setups for LiteLLM and Kong make it. With Portkey, the agent
  has to send it.
- For a gateway that signs, `Idempotency-Key` counts, too, and it counts first. An agent that repeats
  requests by itself should send it.
- An answer stays for 60 seconds, only in memory. When the first request was given up, the model goes
  on for 5 more seconds and waits for the second one.
- Without an ID, each request is asked and paid.

| Gateway | What it did with a time limit of 1 s and 3 repeats, when an answer took 1.6 s |
| --- | --- |
| LiteLLM | It asked again and got the answer. One entry, one cost |
| Portkey | The same, when the agent sent an ID |
| Kong | It did not ask again. The agent got status 504. Kong repeats a request only while it cannot reach Nx |

## Cache

**Turn the cache of your gateway off for the address of Nx.** When it answers from its cache, Nx never
sees the request. In our test with the cache of LiteLLM, Nx saw one of three equal requests. Then:

- requests, tokens, cost and savings in Nx are too low. Your gateway has the full number
- the shares of a gradual move to another model are wrong, because only new questions count
- after you change the model or the policy, agents still get answers of the old model until the cache
  has forgotten them
- one agent gets the answer that another agent had asked for, although the policy may choose another
  model or region for it. This happened in our test, too

Kong's `proxy-cache` plugin must never be on for `POST` requests. Its key does not contain the text of
a request (seen in the source of 3.9.3, not run), so two different questions could get one answer.
Portkey's setting `cache` changed nothing in the open-source program from npm: Nx saw all three
requests.

## When it does not work

| What you see | What to do |
| --- | --- |
| All requests in the log belong to the gateway | The header `x-nx-agent` does not arrive. Check the setup, or make one entry for each agent |
| `router.signature_missing` | The header `x-nx-signature` is missing, or not in the form above |
| `router.signature_refused` | Another key, or your gateway changes the agent or the task after signing. Task names with letters outside of English must arrive as UTF-8 |
| `router.signature_too_old` | The clocks differ by more than 5 minutes |
| `router.agent_unknown` | No agent has this address, or it is in another project |
| `router.agent_is_no_gateway` | Set **What this is** to a gateway for the agent whose key you use |

## Run the tests yourself

```
sudo -E env "PATH=$PATH" uv run python gateway/setups/try_them.py /tmp/other-gateways
```

This needs Linux on x86-64, uv, node and npm. The script fetches the versions above into the folder
that you name, and nowhere else. They are no part of Nx. The tests then run without a network.
