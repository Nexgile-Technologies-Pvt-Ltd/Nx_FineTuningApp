# DRAFT: Data processing agreement

> **Draft for counsel. Not checked by a lawyer, not agreed with anybody, and not for customers.** Written on 25 December 2026 by dev200 (#198). It lists what the product does today, so that counsel can write the contract. Text in [square brackets] is open.

**Between** [customer], the controller, **and** [company], the processor. It follows the list in [Article 28(3) GDPR](https://eur-lex.europa.eu/eli/reg/2016/679/oj). [Counsel: which other laws, such as India's DPDP Act, and which standard contract clauses?]

## First question for counsel: do we process personal data at all?

| How the customer uses the product | What we see |
| --- | --- |
| The desktop app, on their own computers | Nothing. The app sends us no documents, prompts, weights or usage data (NFR-3). We may not be a processor then |
| The team server, in their own data centre or cloud account (R2, not built yet) | Nothing, unless the customer lets us in |
| Support | What the customer sends. The app makes a diagnostics file that the customer can read before sending it (#42, not built yet) |
| A service that we run ourselves | [Not planned in R1 and R2. Everything below matters most then] |

## 1. What is processed

- **Purpose:** support and maintenance of Nx FineTuningApp [and nothing else]
- **Kind of data:** what a diagnostics file or a support request contains
- **People:** employees of the customer [and people named in their documents, if the customer sends such documents]
- **How long:** as long as the contract runs, then see 8

## 2. Only on instruction

We process the data only as the customer told us in writing, also when data goes to another country. [Counsel: exception for legal duties]

## 3. People

Everybody who sees the data has promised in writing to keep it secret. [The company has to make sure of this]

## 4. Security

The measures are in [the list of controls](../controls.md), with their proofs and gaps. [Counsel: attach a dated copy. Do not promise what the list calls missing]

## 5. Other companies

The list is in [sub-processors.md](sub-processors.md). The customer hears about a new one [30] days before, and may object.

## 6. Help for the customer

We help the customer to answer people who ask about their data, and with checks by authorities. The documents stay with the customer, so the customer can find and delete them without us.

## 7. Incidents

We tell the customer about a breach without undue delay, at the latest after [48] hours. [The company has no plan for incidents yet, see ORG-1 in the list of controls]

## 8. At the end

We delete everything that the customer sent us within [30] days, or give it back, and confirm it in writing.

## 9. Proof

The customer gets what is needed to check this agreement, and may have it audited [once a year, with 30 days notice]. We have no certificate that could replace an audit.
