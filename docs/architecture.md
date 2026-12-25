# Architecture

This document turns the [requirements](requirements.md) into parts that 14 developers can build at the same time. It records decisions, not wishes. If you change one, add a file in `docs/decisions/` and link it here.

Numbers marked "proposed" are our starting points. They do not come from a source or a customer.

## Shape of the product

R1 is one desktop app for one user. It has no login and no roles. Everything runs on the user's computer, except training that the user sends to their own GPU server.

```
┌──────────────────────────── Desktop app (Electron) ─────────────────────────────┐
│ Renderer: React screens, no network access, no Node access                      │
│    │  typed IPC                                                                 │
│ Main process: windows, OS secret store, updates, starts and stops the engine    │
└────┼────────────────────────────────────────────────────────────────────────────┘
     │ HTTP on 127.0.0.1, random port, one-time token
┌────▼───────────── Engine (Python, FastAPI) ─────────────┐
│ Modules: sources, curation, datasets, fit, training ... │── SQLite (one writer)
│ Core: storage, jobs, events, artefacts                  │── Files on disk
└────┬───────────────────┬──────────────────┬─────────────┘
     │ starts            │ starts           │ starts
┌────▼────────┐   ┌──────▼───────┐   ┌──────▼─────────────────────┐
│ Training    │   │ Model server │   │ Gateway                    │
│ worker      │   │ llama.cpp or │   │ OpenAI-compatible endpoint │
│ TRL or MLX  │   │ MLX-LM       │   │ router, keys, decision log │
└─────────────┘   └──────────────┘   └────────────────────────────┘
   here, or on a Linux GPU server over SSH
```

R2 adds the **team server**: the same engine started with `--mode server`, using PostgreSQL, login, roles and a second approver. The desktop app then connects to it. Nothing in R1 may assume that the engine and the database are on the same machine as the screens.

## Decisions

| Decision | Reason |
| --- | --- |
| **Electron**, not Tauri | One bundled browser engine gives the same screens on all three systems, and [Playwright can drive Electron](https://playwright.dev/docs/api/class-electron) (it calls this support experimental). Tauri uses a different system web view on each platform, and its own driver [does not cover macOS](https://v2.tauri.app/develop/tests/webdriver/) |
| **Python engine** shipped inside the app | The document, training and evaluation libraries are Python. The installer carries its own Python, so users install nothing |
| **SQLite** on the desktop, in WAL mode, encrypted with SQLCipher | Chosen by Aryan. WAL [allows one writer at a time and does not work on a network drive](https://www.sqlite.org/wal.html), so only the engine process opens the database |
| **PostgreSQL** on the team server (R2) | Several people and processes write at once |
| **Training software is a separate download** | GPU builds of PyTorch are very large, and many users will train on a server instead. The app installs a verified "training pack" on request (DSK-6) |
| **TRL with PEFT** for training, not Axolotl | The same worker has to run natively on Windows and Linux. Axolotl's guide [recommends WSL2 or Docker on Windows](https://docs.axolotl.ai/docs/installation.html) |
| **MLX-LM** for training on Apple Silicon | It trains LoRA, DoRA and full models from [chat, tools, completions and text data](https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/LORA.md). Its guide does not list DPO, so preference tuning needs a GPU server |
| **llama.cpp server** to run models on the desktop | It offers OpenAI-compatible routes and [switches LoRA adapters per request](https://raw.githubusercontent.com/ggml-org/llama.cpp/HEAD/tools/server/README.md). vLLM [does not support Windows natively](https://docs.vllm.ai/en/v0.33.0/getting_started/installation/gpu/), so vLLM is used only on Linux GPU servers. llama.cpp needs GGUF files, which the app makes itself from verified safetensors |
| **Apple Silicon only**, no Intel Macs | [PyTorch 2.6 and later has no build for Intel Macs](https://docling-project.github.io/docling/getting_started/installation/) |
| **Python 3.12** for the engine | The libraries named here support it, including vLLM (3.11 to 3.14) and Docling |

Library versions are not listed here on purpose. Use the latest stable release when you first add one, pin it in the lockfile, and record anything surprising in `docs/decisions/`.

## Repository layout and owners

| Folder | What it holds | Owner |
| --- | --- | --- |
| `apps/desktop/src/main/`, `src/preload/`, `build/` | Electron main process, IPC, packaging, updates | dev39 |
| `apps/desktop/src/renderer/app/` | App frame, routes, theme | dev168 |
| `apps/desktop/src/renderer/features/desktop/` | The screens that belong to no module: first start, workspaces, offline, updates, backup, diagnostics | dev39 |
| `apps/desktop/src/renderer/features/<module>/` | The screens of one module | Module owner |
| `packages/ui/` | Shared components and the chart kit | dev168 |
| `tools/nx_tasks/` | The task runner behind `uv run nx` ([E01.1](decisions/E01.1.md)) | dev209 |
| `packages/api-client/` | The typed client for the engine, built and never committed | dev209 |
| `engine/nx_engine/core/` | Settings, storage, jobs, events, artefacts, errors, API app | dev209 |
| `engine/nx_engine/contracts/<module>.py` | What a module offers the others | Module owner |
| `engine/nx_engine/fakes/<module>.py` | A working stand-in for that contract | Module owner |
| `engine/nx_engine/modules/<module>/` | The module itself: `api.py`, `service.py`, `models.py`, `migrations/`, `tests/` | Module owner |
| `gateway/` | The router process | dev149 |
| `workers/trainer/`, `workers/mlx/` | Training workers | dev111 |
| `server/` (R2) | Team server packaging | dev209 |
| `sdk/` (R2) | Python SDK and command line | dev18 |
| `docs/api/`, `tests/api/` | The API reference and its tests | dev18 |
| `tests/acceptance/` | One folder for each acceptance scenario | See [ownership.md](ownership.md) |
| `fixtures/` | Small made-up test data, always labelled as made up | Whoever adds it |

| Module | Owner | Module | Owner |
| --- | --- | --- | --- |
| `projects` | dev168 | `training` | dev111 |
| `fit`, `pricing`, `cost` | dev6 | `compute`, `serving` | dev223 |
| `sources`, `traces` | dev170 | `evaluation` | dev172 |
| `curation` | dev18 | `registry`, `monitoring` | dev177 |
| `datasets` | dev24 | `router` | dev149 |
| `catalogue`, `llm`, `distill` | dev12 | `security` | dev200 |
| `api`: the key and the second port for scripts (#199) | dev18 | `desktop`: updates, backup, diagnostics (#40 to #42) | dev39 |
| `publishing`: from a desktop to a team server (#30) | dev209 | | |

## Rules that keep the parts separate

1. **Talk through contracts.** Import another module only from `nx_engine.contracts.<module>`. Never import its `models.py` or read its tables.
2. **Publish the contract first.** The first push for each module is its contract and its fake. Everyone else can then build against the fake.
3. **Own your migrations.** Each module has its own Alembic migration branch, so two developers never edit the same migration history. No foreign keys between modules: store the other object's ID.
4. **One writer.** Only the engine process opens the SQLite file. Workers and the gateway send events to the engine and never touch the database.
5. **Generated files stay out of git.** The TypeScript client is built from the engine's OpenAPI description on each build.
6. **Unfinished work stays hidden.** Each module has a `module.toml` with `enabled = true/false`. Push early behind `enabled = false`.

## What each part offers

These names are the starting contracts. The owner may add to them freely, and may change or remove something only after telling the developers who use it.

| Contract | Main calls | Used by |
| --- | --- | --- |
| `core.db` | `session()`, `Base` for each module | Everyone |
| `core.jobs` | `submit(kind, payload, project_id)`, `@handler(kind)`, `pause`, `resume`, `cancel`, `get` | Everyone with slow work |
| `core.events` | `publish(topic, data)`, `subscribe(topic)` | Screens, run log, charts |
| `core.artifacts` | `put(stream, kind)`, `open(digest)`, `verify(digest)` | Sources, datasets, training, registry |
| `security.audit` | `record(action, object_type, object_id, details)` | Everyone that changes something |
| `security.secrets` | `put(name, value)`, `get(name)`, `delete(name)` | Sources, `llm`, compute, router |
| `security.egress` | `check(url, purpose)` | Every outgoing connection |
| `catalogue` | `get_model(id)`, `licence_check(model_id, purpose)` | Training, distil, evaluation, fit |
| `llm` | `generate(request, purpose)`, `embed(texts)` | Datasets, distil, evaluation, fit. **No other module may call a model directly** |
| `sources` | `list_documents(filter)`, `get_text(document_id)`, `get_page(document_id, n)` | Curation, lineage |
| `curation` | `list_chunks(filter)`, `get_chunk(id)` | Datasets |
| `datasets` | `get_version(id)`, `export(version_id, format)`, `audience(version_id)` | Training, distil, registry |
| `training` | `launch(run_spec)`, the run file `nx.run/v1` | Distil, compute, refresh |
| `compute` | `probe()`, `estimate(run_spec)`, `submit(run_spec, target)` | Training, fit |
| `serving` | `start(model_ref, purpose)`, `stop(id)`, `switch(line_id, version_id)` | Evaluation, router, chat |
| `evaluation` | `run(test_set_id, subject)`, `gate(version_id)` | Fit, registry, monitoring |
| `registry` | `register(...)`, `set_status(...)`, `trace(id, direction)` | Router, serving, monitoring |
| `projects` | `get(id)`, `get_line(id)`, `log(line_id, event)` | Everyone |
| `pricing` | `price(model, path, at)`, `blended(...)` | Fit, cost, router |
| `cost` | `record(entry)`, `check_budget(scope, amount)` | Training, `llm`, router |

`licence_check` takes one of four purposes: `base`, `teacher`, `judge_shaping` (its scores decide what goes into training data) and `judge_reporting` (its scores are only shown). The first three can be refused (CAT-4, CAT-5, DST-3).

## Conventions

- **API:** `/api/v1/<module>/...`, JSON, snake_case. Errors use the `application/problem+json` format with a stable `code`, a plain-English `detail` and a `next_step`.
- **IDs:** time-ordered UUIDs stored as text. **Times:** UTC, ISO 8601, shown in the user's own time zone.
- **Money:** whole micro-units (millionths) with a currency code. Never floating point.
- **Lists:** cursor paging, default 50 and at most 200 items (proposed).
- **Paths:** use `pathlib`. Test names with spaces, accents and more than 260 characters.
- **Long work:** anything over about two seconds is a job with progress, cancel and a clear end state.
- **Job states:** `queued`, `running`, `paused`, `succeeded`, `failed`, `cancelled`. A failed job always carries a reason that a user can act on.
- **Words on screen:** short sentences, no codes without an explanation, and every refusal names the rule, the number and the next step.

## Where data lives on the desktop

One folder for each local workspace, in the operating system's normal place for application data:

```
<app data>/Nx FineTuningApp/workspaces/<workspace id>/
  workspace.db        SQLite, encrypted
  artifacts/          files named by their SHA-256 digest, encrypted
  runs/<run id>/      run file, event log, checkpoints
  logs/               rotating logs with no document text, prompts or secrets
```

The app refuses to open a workspace on a network drive, because SQLite's WAL mode is not safe there. Copy `workspace.db` only through the backup feature: a plain copy can [miss changes that are still in the WAL file](https://www.sqlite.org/wal.html).

## Tests

| Kind | Runs on | When |
| --- | --- | --- |
| Lint, types, unit and module tests | Linux | Every push |
| The same, plus an app start test | Windows, macOS and Linux | Every push that touches the shell, storage, paths or packaging, and on a schedule |
| Small training run on the CPU with a [tiny test model](https://huggingface.co/trl-internal-testing/tiny-Qwen2ForCausalLM-2.5) | Linux | Every push that touches training |
| GPU tests, marked `needs_gpu` | A developer's own machine with an NVIDIA or Apple GPU | By hand. If nobody ran them, the issue says "not run" |
| Acceptance scenarios | All three systems | On a schedule, and before a release |

A tiny test model proves that the code path works. It says nothing about model quality, so never report its scores as results.
