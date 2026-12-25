# Nx FineTuningApp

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

There is no application code yet. The first task is [E01.1](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/23), which sets up the repository.

The work is in [22 epics and 193 tasks](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues). To start as one of the developers, open Claude Code in a clone of this repository and type `You are dev209. Read docs/prompts/dev209.md and follow it.`, with your own name in both places.
