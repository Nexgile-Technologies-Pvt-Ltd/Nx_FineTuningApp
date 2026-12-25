# DRAFT: List of sub-processors

> **Draft for counsel. Not checked by a lawyer, and not for customers.** Written on 25 December 2026 by dev200 (#198), from the code. The company has to add what it uses outside of this repository.

## Companies that process customer data for us

**None that we know of from the code.** The app sends nothing to us, so nothing of the customer reaches another company through us.

[The company: which services do you use for mail, support tickets, video calls, contracts and invoices? Each one that sees personal data of a customer belongs here, with its place, its purpose and its contract.]

## Companies that the customer chooses

The app connects to these only after a user has allowed the address, for one purpose (NFR-3). The customer has a contract with them, not we. They are no sub-processors of ours. [Counsel: is this right?]

| Purpose | Examples | What is sent |
| --- | --- | --- |
| Read documents | SharePoint, Amazon S3, Azure Blob Storage | The sign-in of the customer. The documents come in |
| Ask a hosted model | The provider that the customer enters | Prompts and texts from documents, after a check of the licence and with a record of the cost |
| Train on a rented GPU | The server that the customer enters | Datasets and weights |

## Where the app loads software and models from

No customer data is sent. As with every download, the operator sees the address of the computer and what it loads.

| Operator | What for |
| --- | --- |
| Hugging Face, or a mirror that the customer enters | Open base models |
| PyPI, GitHub, PyTorch and NVIDIA | Add-on packs |
| [The address for updates is not decided yet, #40] | Updates of the app |

## Companies that we use to build the product

They see our source code and no customer data.

| Company | What for |
| --- | --- |
| GitHub (Microsoft) | Source code, issues and checks |
| Anthropic | AI agents that write code and read issues |
| OSV (Google), PyPI and npm | Known holes and packages: names and versions only |
| Microsoft and Apple | Signing of the installers, once the company has the accounts (#39) |
