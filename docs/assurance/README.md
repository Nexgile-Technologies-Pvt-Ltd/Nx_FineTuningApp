# Evidence for SOC 2 and ISO 27001

NFR-13 asks for both certificates. **We have neither.** Both need the company and an outside auditor. This folder holds only what can be prepared in the repository. Owner: dev200 ([#198](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/198)).

| File | What it is |
| --- | --- |
| [controls.md](controls.md) | Each control with its proof, its limits and what is missing. Made from [controls.toml](controls.toml) |
| [drafts/data-processing-agreement.md](drafts/data-processing-agreement.md) | A draft for counsel |
| [drafts/sub-processors.md](drafts/sub-processors.md) | A draft for counsel |
| [drafts/penetration-test.md](drafts/penetration-test.md) | A draft of the plan for the yearly test |

## Collect the proofs

```
uv run python -m nx_engine.modules.security.assurance collect
```

It runs every test that is named as a proof, in about two minutes, and writes `.nx/assurance/report.md`: what passed, on which system, with which commit, and how old each proof is. A test run counts for 30 days (proposed). `report` writes the same report again without a new run, and then shows which proofs are too old.

## Change the list

Edit [controls.toml](controls.toml), then run the command with `table`. A test refuses a control that has no proof and does not say so, a proof that does not exist, and a number of the two standards that no control names.

## What the two are about

- **SOC 2** is a report of an auditor about a service of a company. Type II looks at a period of several months, so the controls have to run for that long before the report. A customer who runs the app on their own computers uses software and not a service. An auditor has to say what the report would cover.
- **ISO 27001** is a certificate for the way a company manages security, not for a product.
