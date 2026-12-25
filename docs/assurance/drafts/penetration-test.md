# DRAFT: Plan for the yearly penetration test

> **Draft. Not agreed with anybody, and nothing is ordered.** Written on 25 December 2026 by dev200 (#198). The company decides on the testers, the date and the budget. Counsel checks the permission to test.

## When

- **First test:** before the first release that a customer uses, when the installers are signed (#39) and updates work (#40)
- **Then every year,** and after a large change: the team server (R2), login, or a new way for data to leave
- **Not on systems of customers,** and only with made-up data

## Who

An outside company that did not build the product. [Aryan: ask at least two for an offer. Ask for the names and the experience of the testers, and for a report that customers may read]

## What to test

| Part | Questions | Where to start reading |
| --- | --- | --- |
| Window and engine | Can a web page, another program or another user of the computer talk to the engine? Can the window open anything but its own pages? | [E03.1](../../decisions/E03.1.md) |
| Files from outside | Can a document, a model, an export or a workspace run code, write outside its folder or use up the memory? | [E20.5](../../decisions/E20.5.md) |
| Text from outside | Can a document or a web page make a model do something that the user did not ask for? | [AGENTS.md](../../../AGENTS.md) |
| Encryption | What does somebody read who has the computer, the folder or a backup? | [E20.2](../../decisions/E20.2.md) |
| Outgoing data | Can anything leave without a permission? | [E20.4](../../decisions/E20.4.md) |
| Activity log | Can somebody change it without being noticed? | [E20.3](../../decisions/E20.3.md) |
| Updates and packs | Does the app take a changed or an older file? | [E20.5](../../decisions/E20.5.md) |
| Gateway | Can a caller use a model, a key or a budget of somebody else? | `gateway/` |
| Team server (R2) | Can a user see another project, or do more than the role allows? | [#191](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/191) |

The testers get the source code and our own lists of what each protection does not cover. That saves time for what we do not know.

## Afterwards

| Found | Closed within (proposed) |
| --- | --- |
| Critical | 7 days. No release before |
| High | 30 days |
| Medium | 90 days |
| Low | Decided one by one, in writing |

- Each finding becomes an issue that only the company can read, until it is closed. [GitHub security advisories](https://docs.github.com/code-security/security-advisories) are made for this.
- The testers try again what we closed.
- The report goes into the [list of controls](../controls.md) as a proof by hand for DEV-8, with its date. It counts for 365 days.
