# Nx FineTuningApp

[![checks](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/actions/workflows/checks.yml/badge.svg?branch=main)](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/actions/workflows/checks.yml) [![systems](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/actions/workflows/systems.yml/badge.svg?branch=main)](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/actions/workflows/systems.yml)

A desktop app for Windows, macOS and Linux that turns a company's documents into small, tested open models. It fine-tunes or distils, says plainly when neither is worth doing, and keeps its work in a local SQLite database.

Version 1 (release R1) is for one user, with no login and no roles. A shared team server follows in R2.

| Read this | For |
| --- | --- |
| [docs/requirements.md](docs/requirements.md) | What the app must do: 222 functional requirements, each with an ID and a release |
| [docs/architecture.md](docs/architecture.md) | How the parts fit, who owns which folder, and what each part offers the others |
| [AGENTS.md](AGENTS.md) | How we work: pushing to `main`, issues, tests, and what to do when blocked |
| [docs/ownership.md](docs/ownership.md) | Which developer owns which epic, folder and task |
| [docs/traceability.md](docs/traceability.md) | Which issue covers each requirement |
| [docs/prompts/](docs/prompts/) | The starting prompt for each of the 14 developers |
| [docs/reference/](docs/reference/) | The Lyzr screens and the competitor research |

## Start

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) 0.9 or newer and [Node.js](https://nodejs.org/en/download) 22.12 or newer. uv brings Python 3.12.

```
uv run nx setup    # install everything. Safe to run again
uv run nx dev      # start the app. `--web` shows it in a browser instead of a window
uv run nx check    # lint, types, rules and tests of what you changed. `--all` checks everything
uv run nx test     # tests only. Name modules to run just theirs
uv run nx e2e      # start the app and test its screens
uv run nx e2e projects.browser --enable datasets   # only these screen tests, with a hidden module
```

To build a module, read [docs/adding-a-module.md](docs/adding-a-module.md) and copy `hello`. When two people change a lockfile at the same moment, see [E01.1](docs/decisions/E01.1.md#two-people-change-a-lockfile-at-the-same-moment).

The work is in [22 epics and 193 tasks](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues). To start as one of the developers, open Claude Code in a clone of this repository and type `You are dev209. Read docs/prompts/dev209.md and follow it.`, with your own name in both places.
