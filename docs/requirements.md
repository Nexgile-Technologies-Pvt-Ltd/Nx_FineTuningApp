# Nx FineTuningApp functional requirements

25 December 2026 · Aryan · [Living version](https://claude.ai/artifact/QMu5KRoCDwE1k5KcYPLgEA)

Nx FineTuningApp should turn a company’s documents and agent traffic into small open models by fine-tuning or distillation, say when neither is worth doing, prove each model on evidence, and route work to it. The buyer is a Fortune 500 enterprise, so it runs on the customer’s own machines. It starts as a desktop app for Windows, macOS and Linux, and a shared team server follows.

## Product summary

[Lyzr Openfinetuner](https://www.lyzr.ai/open-finetuner/) is the reference product. It covers nine stages from connected folder to live endpoint, plus a built-in model router. Matching it is the starting point. Eight things have to be better for this buyer:

1. **Two data paths.** Documents teach the facts and agent traffic teaches the behaviour, in one model line. Lyzr’s app shows documents only.
2. **Promotion on statistics.** Lyzr’s demo promotes a model that scores 500 of 500. A model that is truly 99.5% accurate passes that test only 8% of the time, so the bar rewards retries.
3. **A teacher licence check.** Lyzr’s demo uses Claude Opus 5.5 to write training pairs. Anthropic, OpenAI, Google and xAI all restrict training on their outputs.
4. **Separation of duties.** The person who trains a model must not be able to approve it. This arrives in R2, with login and roles.
5. **An exit.** Weights, datasets, tests and settings export in open formats at any time.
6. **An honest “no”.** The app tests cheaper options first, and says “do not fine-tune” when one of them wins.
7. **Distillation from the first release.** An approved larger model can teach a small one from prompts alone.
8. **Charts that give answers.** Each chart states its finding and opens the rows behind it, from GPU memory to net savings.

**The timing helps.** [OpenAI closed self-serve fine-tuning](https://developers.openai.com/api/docs/deprecations) on 15 December 2026. [Fireworks](https://docs.fireworks.ai/fine-tuning/managed-finetuning-intro.md), [Cohere](https://docs.cohere.com/docs/deprecations), [Mistral](https://docs.mistral.ai/resources/deprecated) and [Databricks](https://docs.databricks.com/aws/en/large-language-models/foundation-model-training/) have closed, retired or deprecated managed versions too.

**Demand is real but narrow.** [Menlo Ventures](https://menlovc.com/wp-content/uploads/2026/11/menlo_ventures_enterprise_ai_report-2026-110326.pdf) puts post-training at 10% of AI builders in 2026, up from 6%. [a16z](https://a16z.com/leaders-gainers-and-unexpected-winners-in-the-enterprise-ai-arms-race/) found large enterprises moving away from fine-tuning. The app therefore has to tell customers when not to fine-tune, and module 2 makes that a formal verdict.

## How a model line works

![Model line lifecycle: eight steps from Connect to Monitor. A model earns traffic by passing the gate, and monitoring sends it back.](images/model-line-lifecycle.png)

A candidate that fails the gate goes back to its data. A live model returns to the start when documents change, quality drifts or a scheduled test fails.

In R1 there is one user, who approves with a recorded reason. From R2 a second person approves.

## Users and roles

**R1 has one user, no login and no roles.** The person at the computer can do everything. The app hides the blind test set from its screens and logs every time someone opens it (EVL-2), because there is no second person to keep it from.

Login and the roles below arrive in R2 with the team server.

Four roles cover the work. One person can hold more than one, but the system never lets anyone approve their own work (REG-5).

| Role | What they do | What they cannot do |
| --- | --- | --- |
| Admin | Installs the platform, connects identity, and sets budgets, quotas and allowed models | Read training content by default |
| Builder | Connects sources, prepares data, runs the fit check, trains or distils, and compares candidates | Read the blind test set, or release a model |
| Approver | Owns the tests and the promotion policy, and approves datasets, models and routing changes | Approve anything they built |
| Viewer | Reads dashboards, logs and evidence packs, and answers review tasks sent to them | Change anything else |

Nobody else needs a role of their own. Subject experts and auditors join as Viewers, and finance or risk joins as an Approver. Agents are not users: they call the endpoint with a scoped key (RTR-10). A customer that must split duties further can add custom roles in R2 (ADM-8).

## Core objects

| Object | Meaning |
| --- | --- |
| Project | A business unit’s space with its own members, data, keys, GPU quota and budget |
| Model line | One domain capability, such as claims triage, with all its data, versions, tests, policy and endpoint. Lyzr calls this a lineage |
| Source | A connected folder, bucket, site or trace stream |
| Chunk | A passage cut from a document, with a pointer back to it |
| Training pair | A question and answer, or a prompt with a chosen and a rejected answer |
| Dataset version | A frozen set of pairs with its split, reviewers and allowed audience |
| Test set | Cases that decide promotion, including a blind part builders cannot read |
| Candidate | One base model trained on one dataset version |
| Model version | A registered candidate with a status, from candidate to live to retired |
| Routing policy | Versioned rules or a router model that decide which model serves each task |
| Evidence pack | The signed record behind an approval: scores, cost change, risks and approvers |
| Fit verdict | The dated answer on whether to tune, distil or do neither, with the tests and costs behind it |
| Teacher and student | The larger approved model that supplies answers or token scores, and the smaller model that learns from them |
| Concept map | An optional list of key terms, synonyms and links, drafted by the app and confirmed by a person (R2) |

## Functional requirements

There are 222 requirements in 19 modules: 129 in R1, 84 in R2 and 9 in R3. R1 is a desktop app for one user, R2 adds the team server for enterprises, and R3 is expansion. “Seen in” names the products that document the function. “Gap” means none of the products reviewed documents it in the pages we read.

### 1. Projects and home

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| WS-1 | Create projects per business unit, each with its own members, data, keys, GPU quota and budget | R1 | Enterprise need |
| WS-2 | Create a model line for one domain capability and keep its data, runs, versions, tests, policy and endpoint together | R1 | Lyzr |
| WS-3 | Show tokens processed, inference cost, share on tuned models and savings against a named baseline, by week, month or quarter, with export | R1 | Lyzr |
| WS-4 | Show each model line as a stage tracker and as a clickable pipeline diagram | R1 | Lyzr |
| WS-5 | Keep a time-stamped run log that names what triggered each run | R1 | Lyzr |
| WS-6 | Guide users through a new model line, stating at each stage what the system does and what the user decides | R2 | Oumi, Distil Labs |
| WS-7 | Notify owners by email, Slack, Teams and webhook about approvals, failures, drift and budgets | R2 | Enterprise need |

### 2. Use-case fit and business case

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| FIT-1 | Score a task on volume, narrowness, stability of facts and output shape, then return one dated verdict from the table below | R1 | Gap |
| FIT-2 | Warn when a task relies on fast-changing facts or per-user permissions, and point to retrieval instead | R1 | Lyzr playbook |
| FIT-3 | Import token use by workload and rank tasks by spend and input-to-output ratio | R1 | Lyzr |
| FIT-4 | Calculate blended price per 1M tokens as input share × input rate + output share × output rate, with editable rates | R1 | Lyzr |
| FIT-5 | Estimate training cost, serving cost, GPUs needed and payback before any run starts | R1 | Lyzr, Distil Labs |
| FIT-6 | Block or escalate a training run whose projected saving is not positive | R1 | Mubit |
| FIT-7 | Freeze a dated cost baseline so later savings can be audited | R2 | Gap |
| FIT-8 | Test the cheaper options first on the same test set: the current prompt, an improved prompt, retrieval and at least one smaller stock model | R1 | Gap |
| FIT-9 | Say “do not fine-tune” in plain words, naming the rule that failed, the number behind it and the next best step | R1 | Gap |
| FIT-10 | Return “not yet” when examples, test cases, an owner or stable rules are missing, and list what would change the answer | R1 | Gap |
| FIT-11 | Chart the break-even volume against every model that passes the test, including the cheapest hosted one and not only the frontier model | R1 | Gap |
| FIT-12 | Let a named approver override a “no” with a reason and an expiry date, and keep both on the record | R1 | Gap |
| FIT-13 | Warn when most training rows teach facts the base model does not know, and point to retrieval | R2 | Research only |
| FIT-14 | Re-run the verdict when prices, volumes or base models change, and recommend retiring a tuned model that no longer pays | R2 | Gap |
| FIT-15 | Compare each verdict with the measured result after a set period, and report how often it was right | R2 | Gap |

#### The seven verdicts

Five of the seven answers are a form of “no”. A “no” is a saved result with evidence, not an error message.

| Verdict | The app gives it when | What it recommends next |
| --- | --- | --- |
| Improve the prompt | A better prompt passes the test set | Ship the prompt and keep the test set |
| Use retrieval | Answers rest on changing facts, need a citation, or depend on who is asking | Connect the source. Tune later only for tone or format |
| Use a smaller stock model | A cheaper untuned model already passes | Route the task to it |
| No payback | Volume is below break-even against the cheapest model that passes | Re-check when price or volume changes |
| Not yet | There are fewer than 100 usable examples ([Unsloth’s bare minimum](https://unsloth.ai/docs/get-started/fine-tuning-llms-guide/datasets-guide.md)), no agreed test set, no owner, or rules that still change | Show what is missing and save the task |
| Distil | A larger approved model passes, a small one does not, and volume or speed calls for a small one | Start a distillation run (module 17) |
| Fine-tune | The task is narrow, stable and frequent, good examples exist, and no cheaper option passes | Start a training run (module 8) |

#### Do not tune to teach facts

![Retrieval beat fine-tuning by 19 to 31 points on new facts](images/retrieval-vs-tuning.png)

*Retrieval beat fine-tuning by 19 to 31 points on new facts. Ovadia et al., table 2 · 910 questions · fine-tuned bar is the paper's better, paraphrased version*

In [this study](https://arxiv.org/html/2312.05934v3), each untuned model with retrieval beat its own fine-tuned versions. A [second study](https://aclanthology.org/2024.emnlp-main.444.pdf) trained a model to convergence on facts it did not already know, and its accuracy fell to 25.8%, against 43.2% when it trained on partly known facts. Both used older models, so FIT-8 repeats the comparison on the customer’s own task.

#### Do not tune when a cheap model already passes

![Owned GPUs pay back at 0.9B tokens a month against Opus, 35B against Haiku](images/break-even-volume.png)

*Owned GPUs pay back at 0.9B tokens a month against Opus, 35B against Haiku. Our arithmetic from list prices read on 25 December 2026 · 80% input, 20% output tokens · 730 hours a month*

The saving depends on what the tuned model replaces, so the app must price the cheapest model that passes. Prices are from [Anthropic](https://platform.claude.com/docs/en/about-claude/pricing?hsLang=en), [Fireworks](https://fireworks.ai/pricing) and [Modal](https://modal.com/pricing.md). The sum leaves out training, staff and prompt caching, and each of these pushes break-even higher. It also assumes two GPUs can carry the load, which FIT-5 has to check. Privacy, speed and control can still justify tuning below break-even, and FIT-12 records that choice.

### 3. Sources and ingestion

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| SRC-1 | Connect SharePoint, Amazon S3 and Azure Blob, and accept direct uploads | R1 | Lyzr |
| SRC-2 | Connect Google Drive, Google Cloud Storage, SMB file shares and Confluence | R2 | Lyzr (all but Cloud Storage) |
| SRC-3 | Use least-privilege service accounts, with credentials held in the customer’s vault | R2 | Enterprise need |
| SRC-4 | Preview scope before the first sync: document count, size, file types and scanned files | R1 | Lyzr |
| SRC-5 | Sync only changes on a set schedule, covering new, changed, moved and deleted files | R1 | Lyzr, Unstructured |
| SRC-6 | Capture each document’s access permissions, and re-sync when only the permissions change | R2 | Unstructured (opt-in) |
| SRC-7 | Never change or delete a file at the source | R1 | Lyzr |
| SRC-8 | Read PDF, Office, HTML and image files with OCR, keep tables whole, extract form fields and record page positions | R1 | Lyzr, Docling |
| SRC-9 | Queue failed or low-confidence extractions for a person to check | R1 | Gap |
| SRC-10 | Quarantine unusual change volumes and files from unapproved authors before they reach training | R2 | Gap |
| SRC-11 | Let admins swap the parsing engine, with one option that works fully offline | R2 | Gap |

### 4. Curation

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| CUR-1 | Classify every document into a discovered or customer-supplied taxonomy, with a confidence score | R1 | Lyzr |
| CUR-2 | Hold unclassified and low-confidence documents out of training until someone assigns them | R1 | Lyzr |
| CUR-3 | Remove duplicate documents in three tiers: exact hash, fuzzy match and embeddings | R1 | Lyzr, NeMo Curator |
| CUR-4 | Preview duplicates before removal, with adjustable thresholds and undo | R1 | NeMo Curator |
| CUR-5 | Detect and redact personal data and secrets with custom rules, and report measured recall on a customer sample | R1 | Lyzr (redaction); Gap (recall) |
| CUR-6 | Split text by section heading or fixed window, with set size and overlap, and show the size distribution | R1 | Lyzr |
| CUR-7 | Retire superseded versions using effective date, jurisdiction and owner confirmation, not similarity alone | R2 | Gap |
| CUR-8 | Let users preview and edit chunks by hand | R2 | Easy Dataset |
| CUR-9 | Draft a concept map from the documents: key terms, synonyms and how they relate, each linked to its source passage | R2 | Research only |
| CUR-10 | Keep the map as a draft until a person confirms it, with the least certain links shown first | R2 | Gap |
| CUR-11 | Use the confirmed map to find topics with too few training pairs or test cases, and answers that conflict | R2 | Research only |
| CUR-12 | Import a glossary or ontology the customer already has, as CSV, RDF or OWL, instead of drafting one | R2 | Microsoft Fabric IQ (RDF, OWL) |
| CUR-13 | Compare a run with the map against one without it, and leave the map off when the test score does not improve | R2 | Gap |

#### A light concept map, not a full ontology layer

Mapping terms and links does help to write better training data. In [one study](https://arxiv.org/html/2409.07431v2), an 8B model trained on text generated from linked terms in the documents rose from 39.5% to 56.2% on questions about the documents. Retrieval with the untuned model still scored higher, at 60.4%. In [another](https://arxiv.org/html/2505.20416v1), map-guided question pairs beat the next best method by 1.1 to 4.7 points.

A fully automatic ontology is not reliable enough to trust. In [one enterprise study](https://arxiv.org/html/2602.01276v1), even loose matching against the reference ontology gave F1 scores of only 0.12 for finance, 0.43 for logistics and 0.72 for data, where 1.0 is perfect. So a person confirms the map, and it stays off unless it raises the test score. R1 does not need it, because CUR-1 already sorts documents into categories.

### 5. Training pairs and datasets

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| DAT-1 | Generate question and answer pairs from each chunk, with every pair citing its chunk | R1 | Lyzr |
| DAT-2 | Generate preference pairs, and check that the two answers differ in substance and not only in length or format | R1 | Lyzr (pairs); Gap (check) |
| DAT-3 | Verify that the cited chunk supports the answer, and reject pairs that fail | R1 | Gap |
| DAT-4 | Fill thin categories with synthetic pairs up to a quota, and mark every synthetic row | R1 | Lyzr |
| DAT-5 | Add “not in the documents” and refusal examples | R1 | Gap |
| DAT-6 | Merge near-identical pairs, send contradictory answers to the source owner and apply the decision to every affected pair | R1 | Lyzr (flags only) |
| DAT-7 | Let the user review samples against a rubric, and accept, edit or reject each one with a reason | R1 | LangSmith, Labelbox |
| DAT-8 | Split training and test rows by source document or duplicate cluster, never by row | R1 | CoreWeave (by trace group) |
| DAT-9 | Scan for overlap between training and test data on every dataset change | R1 | Gap |
| DAT-10 | Store immutable dataset versions with a diff and a row → chunk → document → folder trail | R1 | Lyzr |
| DAT-11 | Record the teacher model, provider, terms version, prompt version and approver on every generated pair | R1 | Gap |
| DAT-12 | Work out each dataset’s allowed audience from source permissions, and block wider exposure without a recorded override | R2 | Gap |
| DAT-13 | Import and export JSONL, Parquet, chat, Alpaca, ShareGPT and preference formats, including files saved from OpenAI | R1 | Datawizz, Together AI |
| DAT-14 | Measure reviewer agreement by category, and require a minimum before release | R2 | Labelbox (score only) |
| DAT-15 | Preview tokens, truncation and which tokens count toward the loss | R2 | Together AI |
| DAT-16 | Route samples to several subject experts, with a set reviewer count, blind review and adjudication | R2 | LangSmith, Labelbox |

### 6. Agent traces and feedback

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| TRC-1 | Capture traffic through an OpenAI-compatible proxy, or import it from tools such as Langfuse, Braintrust and OpenTelemetry | R2 | CoreWeave, Mubit |
| TRC-2 | Filter and sample traces by agent, model, version, time and outcome | R2 | CoreWeave |
| TRC-3 | Redact personal data before storage, and honour consent and retention flags | R2 | Mubit |
| TRC-4 | Rewrite weak answers with an approved teacher or an expert, keeping the original beside the new one | R2 | CoreWeave, Distil Labs |
| TRC-5 | Accept feedback by API: score, corrected answer and who gave it | R2 | Datawizz |
| TRC-6 | Assign each production case once, to training or to testing | R2 | Gap |
| TRC-7 | Group failures into themes and let the owner choose which to fix | R3 | Oumi |

### 7. Model catalogue and licence gate

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| CAT-1 | Offer a curated catalogue of open base models with size, context length, GPU need, licence, publisher and country of origin | R1 | Nebius (licence); Gap (origin) |
| CAT-2 | Let admins allow or block models by licence, publisher, origin or business unit | R1 | Fireworks, H2O (allow-lists) |
| CAT-3 | Import a customer-approved base model from Hugging Face or a private mirror, in safetensors format only | R1 | Together AI |
| CAT-4 | Default to a permissively licensed open teacher, and lock frontier teachers until legal approval is attached | R1 | Gap |
| CAT-5 | Treat a judge that shapes training data as a teacher, and a judge that only reports scores separately | R1 | Gap |
| CAT-6 | Alert when a licence, provider term or base-model retirement date changes, and list affected model lines | R2 | Gap |
| CAT-7 | Re-test live model lines against new base models on request or on a schedule | R2 | Experiential Labs (part) |

Suggested launch catalogue, all under Apache-2.0, MIT or OpenMDW-1.1: [Qwen3.8-27B](https://huggingface.co/Qwen/Qwen3.8-27B), [Gemma 4 12B](https://huggingface.co/google/gemma-4-12B), [Granite 4.2 8B](https://huggingface.co/ibm-granite/granite-4.2-8b), [Ministral 3 14B](https://huggingface.co/mistralai/Ministral-3-14B-Instruct-2512), [gpt-oss-20b](https://huggingface.co/openai/gpt-oss-20b), [Phi-4 14B](https://huggingface.co/microsoft/phi-4) and [Nemotron 3.5 Lightning](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-BF16). Block [Mistral Medium 3.5](https://huggingface.co/mistralai/Mistral-Medium-3.5-128B/blob/main/LICENSE) by default: its licence gives no rights to companies with more than $20 million in monthly revenue.

### 8. Training

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| TRN-1 | Train one to five candidate base models in parallel on the same dataset, three by default | R1 | Lyzr |
| TRN-2 | Run supervised LoRA or QLoRA tuning, then preference tuning (DPO) from that adapter | R1 | Lyzr |
| TRN-3 | Recommend a method from the shape of the data, set safe defaults, and let experts edit rank, alpha, epochs, learning rate, batch, scheduler, seed and beta | R1 | Together AI, Axolotl guide |
| TRN-4 | Estimate GPU memory, disk, time and cost before launch, and block jobs that will not fit | R1 | Together AI, Distil Labs (price) |
| TRN-5 | Show live training and validation loss, preference margin, GPU use, time left and events for each candidate | R1 | Lyzr, Crusoe |
| TRN-6 | Save checkpoints, and pause, resume, cancel or fork a run | R1 | Foundry, Prime Intellect |
| TRN-7 | Stop early when validation loss stops improving, and keep the best checkpoint | R1 | Together AI |
| TRN-8 | Define every run in a versioned file that the screen and the API both produce | R1 | Lyzr |
| TRN-9 | Record seed, code version, container digest, dataset version, GPU hours and estimated compute for each run | R1 | H2O (partly) |
| TRN-10 | Queue jobs with quotas, priorities and pre-emption across business units | R2 | Kueue |
| TRN-11 | Support full fine-tuning, DoRA, KTO, ORPO and continued pretraining | R2 | Lyzr (part), Anyscale |
| TRN-12 | Search settings automatically inside a budget cap | R2 | H2O, Distil Labs |
| TRN-13 | Offer reinforcement tuning with a no-code grader builder, and test graders before training starts | R3 | Foundry (grader tests) |
| TRN-14 | Train tool-using agents over several turns against simulated tools | R3 | SageMaker, Distil Labs |
| TRN-15 | Launch a distillation run from the same screen as a tuning run, as set out in module 17 | R1 | SageMaker, Google |
| TRN-16 | Accept custom training scripts on the same governed GPUs | R3 | Foundry, Baseten |
| TRN-17 | Load base weights in 16, 8 or 4 bits, show the memory saved, and record the precision on the run | R1 | LLaMA-Factory |

### 9. Evaluation and promotion

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| EVL-1 | Keep versioned test sets with slices by category | R1 | Lyzr |
| EVL-2 | Keep a blind set that builders cannot read, log every run against it and limit the number of looks | R1 | Lyzr (blind set only) |
| EVL-3 | Support exact, numeric, pattern, schema, citation, code, LLM-judge and human graders | R1 | Foundry, CoreWeave |
| EVL-4 | Score each candidate against the source truth, the frontier reference and the live version, as three separate results | R1 | Lyzr (reference only) |
| EVL-5 | Calibrate every LLM judge against human labels, show agreement and false passes, and re-check when the judge changes | R1 | LangSmith, MLflow (match) |
| EVL-6 | Report confidence intervals and paired comparisons, and return “not enough cases” when the sample cannot support the claim | R1 | Gap |
| EVL-7 | Apply a promotion policy: allowed margin against the reference, a floor per slice, zero failures on a critical list, no regression against live, and latency and cost limits | R1 | Mubit (part) |
| EVL-8 | Refuse to serve in production any version that has not passed | R1 | Mubit |
| EVL-9 | Show candidate and reference answers side by side with the source passage and the reason for the result | R1 | Lyzr |
| EVL-10 | Run a safety suite before and after tuning: harmful output, prompt injection and bias | R1 | Mubit, Promptfoo |
| EVL-11 | Test for leaked training data and planted triggers | R2 | Gap |
| EVL-12 | Check that general skills have not dropped | R2 | Mubit |
| EVL-13 | Run evaluations from CI and the API with a blocking result | R2 | Braintrust |
| EVL-14 | Accept customer-built graders, and export cases, scores and reasons | R2 | Adaptive ML |

### 10. Registry, approvals and evidence

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| REG-1 | Register every version with its base, method, datasets, scores, owner and status | R1 | Lyzr, MLflow |
| REG-2 | Track status as candidate, shadow, canary, live, rollback target or retired | R1 | Mubit, Lyzr |
| REG-3 | Trace a version back to its rows, documents, teacher, settings, tests and approvers, and trace any document forward to every version it touched | R1 | Gap (forward trace) |
| REG-4 | Offer approval gates on new sources, teacher choice, dataset release, promotion, routing changes and automatic refresh | R1 | SageMaker, Lyzr (one gate each) |
| REG-5 | Enforce separation of duties, so nobody approves their own work | R2 | Foundry (separate train and deploy rights) |
| REG-6 | Produce a signed evidence pack for every promotion | R1 | Lyzr (evidence on routing) |
| REG-7 | Allow an override only with a reason, a named approver and an expiry date | R1 | Gap |
| REG-8 | Sign adapters, and verify the signature before loading | R1 | Gap |
| REG-9 | Export weights, adapters, datasets, tests and settings in open formats at any time | R1 | Together AI, Tinker (weights) |
| REG-10 | Generate a model card, a dataset card and a model-inventory export | R2 | Enterprise need |

### 11. Serving and endpoints

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| SRV-1 | Give each agent one stable OpenAI-compatible endpoint that does not change when the model does | R1 | Lyzr, CoreWeave |
| SRV-2 | Serve merged weights, or one base model with several adapters | R1 | Fireworks, Together AI |
| SRV-3 | Load adapters only through the platform’s own controller, with the engine’s admin endpoints closed | R1 | vLLM warning |
| SRV-4 | Switch versions without downtime, and roll back in one action | R1 | Lyzr |
| SRV-5 | Show p50 and p95 latency, throughput, errors, GPU use and the agents calling each model | R1 | Lyzr (part) |
| SRV-6 | Scale on queue depth and latency, and stop idle non-production endpoints | R2 | llm-d |
| SRV-7 | Apply input and output guardrails, including on streamed answers | R2 | Databricks |
| SRV-8 | Re-run the promotion policy on a quantised build before it serves | R2 | Lyzr playbook |
| SRV-9 | Deploy a tuned model to Amazon Bedrock, SageMaker or a customer’s own Kubernetes cluster | R3 | SageMaker |

### 12. Model router

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| RTR-1 | Route each task to a tuned, general open-weight or frontier model under one policy | R1 | Lyzr |
| RTR-2 | Apply rules by agent, task, data class, region and user group, and check hard limits such as residency before cost | R1 | vLLM Semantic Router |
| RTR-3 | Send a task’s traffic only to versions that passed that task’s tests, and leave everything else where it is | R1 | Lyzr |
| RTR-4 | Version every policy with a diff, author, reason and one-click revert | R1 | vLLM Semantic Router, Lyzr |
| RTR-5 | Require one Approver who did not write the policy, with cost change and test evidence attached, and let a customer ask for a second | R2 | Lyzr (finance) |
| RTR-6 | Move traffic in steps per task, such as 10%, 50% and 100% | R1 | Lyzr |
| RTR-7 | Fall back in a set order with retries, timeouts and a circuit breaker | R1 | Foundry, Databricks |
| RTR-8 | Price every path per 1M tokens: direct contract, marketplace, in-region cloud and own GPUs, with effective dates | R1 | Lyzr |
| RTR-9 | Log every decision with the policy version, candidates, evidence, prices, reason and chosen model | R1 | Lyzr, Foundry |
| RTR-10 | Issue scoped keys with expiry, rate limits and a budget for each agent | R1 | LiteLLM, Databricks |
| RTR-11 | Replay a draft policy on past traffic and show the change in cost, quality and latency by task | R2 | Lyzr |
| RTR-12 | Run a route in shadow, scoring answers that users never see | R2 | vLLM Semantic Router, Mubit |
| RTR-13 | Hold or roll back a rollout when quality, errors, latency or cost passes a limit | R2 | Mubit, Together AI |
| RTR-14 | Escalate to the frontier model on low confidence, a failed check or unfamiliar input | R2 | Lyzr blog, Mubit |
| RTR-15 | Train a router model on the customer’s own test results for agents with mixed work | R2 | Lyzr, Not Diamond |
| RTR-16 | Keep a conversation on one model to protect the prompt cache and tool loops | R2 | Foundry, vLLM Semantic Router |
| RTR-17 | Detect prompts built to force the expensive model, and alert on spikes in frontier share | R2 | Research only |
| RTR-18 | Work behind the customer’s existing gateway, such as LiteLLM, Portkey, Kong or Databricks | R2 | Lyzr (part) |

### 13. Monitoring and refresh

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| MON-1 | Run the test set on live versions on a schedule, and show the next check | R1 | Lyzr |
| MON-2 | Alert when an evaluation job itself fails | R1 | Arize |
| MON-3 | Score a sample of live traffic against the reference, and alert on drift | R2 | Mubit |
| MON-4 | Rebuild only the affected data when documents change, and train a new candidate | R2 | Lyzr |
| MON-5 | Retrain when tests fail, and hold the result for human approval by default | R2 | Lyzr (automatic) |
| MON-6 | Demote automatically to the last good version or the frontier model | R2 | Mubit |
| MON-7 | Propose new test cases when source rules change, for expert sign-off | R2 | Gap |
| MON-8 | Keep a sample of earlier training data in refresh runs to limit forgetting | R2 | Lyzr playbook |
| MON-9 | Handle removals: find every pair, dataset and version touched by a withdrawn document or person, then retrain or record the accepted risk | R2 | Mubit (unlearning) |

### 14. Cost and value

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| FIN-1 | Track cost by job, model line, agent, business unit and cost centre | R1 | H2O, Lyzr |
| FIN-2 | Set budgets with alerts and hard caps on training and inference | R1 | Databricks |
| FIN-3 | Report net savings after training, idle GPUs, retries and lost prompt cache | R2 | Gap |
| FIN-4 | Export chargeback data to the customer’s finance system | R2 | Enterprise need |
| FIN-5 | Count billable model lines, and show which retrains and experiments are not billed | R2 | Lyzr |

### 15. Identity, administration and audit

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| ADM-1 | Sign users in through SAML or OIDC, with multi-factor authentication from the customer’s identity provider | R2 | Together AI, H2O |
| ADM-2 | Ship the four roles above, scoped to a project, with no role setup needed | R2 | Adaptive ML (six roles) |
| ADM-3 | Issue scoped service accounts and API keys that expire | R2 | Hugging Face |
| ADM-4 | Write an immutable audit log of data reads, generation calls, jobs, tests, approvals, deployments and policy changes | R1 | Baseten, Fireworks (part) |
| ADM-5 | Encrypt documents, datasets, checkpoints and weights with customer-managed keys | R2 | Crusoe, SageMaker (part) |
| ADM-6 | Give admins a console for health, GPU capacity, licence, version and backups | R2 | Enterprise need |
| ADM-7 | Provision and remove users through SCIM | R2 | Baseten, Fireworks |
| ADM-8 | Let admins split the four roles into custom ones by business unit, data class and region, only where a customer needs it | R2 | Adaptive ML (custom roles) |
| ADM-9 | Stream audit events to the customer’s SIEM | R2 | Baseten |
| ADM-10 | Set retention by artefact type, with legal hold and certified deletion | R2 | Enterprise need |
| ADM-11 | Provide break-glass access that alerts and expires | R2 | Enterprise need |

### 16. API and integrations

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| INT-1 | Expose every screen action through a documented REST API | R1 | Together AI, Distil Labs |
| INT-2 | Install through Helm on a customer’s Kubernetes cluster | R2 | H2O, Adaptive ML |
| INT-3 | Provide a Python SDK, a command line tool and webhooks | R2 | Together AI, SageMaker |
| INT-4 | Send runs and metrics to MLflow or Weights & Biases | R2 | Nebius, Anyscale |
| INT-5 | Route approvals through ServiceNow or Jira | R2 | Enterprise need |
| INT-6 | Accept OpenAI-style fine-tuning job calls, so existing scripts move over with small changes | R3 | Bedrock, Nebius |
| INT-7 | Offer an MCP server so coding agents can drive the platform under the same permissions | R3 | H2O |

### 17. Distillation

Distillation trains a small student model to copy a larger teacher. It fits when the teacher already passes the test but costs too much or answers too slowly. There are two kinds. In written-answer distillation, the student trains on answers the teacher wrote. In on-policy distillation, the student answers first and the teacher scores each token.

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| DST-1 | Create a run from a teacher, a student, prompts and a budget, with no labelled answers needed | R1 | Google |
| DST-2 | Test the teacher and the untuned student first, and stop when the teacher does not beat the student by a set margin | R1 | Google (notebook) |
| DST-3 | Apply the licence gate to teacher answers, token scores and judges before any are generated | R1 | Gap |
| DST-4 | Distil from written answers: the teacher answers, weak answers are filtered out, and the student trains on the rest | R1 | SageMaker, Bedrock, CoreWeave (part) |
| DST-5 | Check teacher answers for source support, refusals, length and repeats, and show how many were rejected and why | R1 | Gap |
| DST-6 | Mix in expert-approved rows, tagged apart from teacher rows | R1 | Bedrock |
| DST-7 | Compare the student with the teacher, the untuned student and an ordinary fine-tune, and report how much of the gap closed | R1 | Gap |
| DST-8 | Show the teacher’s own cost: tokens, GPU hours and hosting | R1 | Gap |
| DST-9 | Offer on-policy distillation from the screen as well as the API | R2 | Fireworks, Tinker (code only) |
| DST-10 | Block an on-policy run when teacher and student do not share a tokenizer, and offer written answers instead | R2 | Gap |
| DST-11 | Use the customer’s own larger tuned model as the teacher | R2 | Fireworks (code only) |
| DST-12 | Re-test general skills after distilling, and win back lost ones by distilling from the original base model | R2 | Tinker (code only) |
| DST-13 | Use several teachers in one run, each for its own category | R3 | NeMo RL, Tinker (code only) |

Written-answer distillation comes first because it works with any teacher and tokenizer. On-policy distillation needs a teacher that exposes token scores and stays available [for the whole run](https://docs.aws.amazon.com/sagemaker/latest/dg/customizing-models-distillation.html). A mismatched tokenizer can [train on the wrong tokens without an error](https://huggingface.co/docs/trl/async_distillation_trainer), which is why DST-10 blocks it.

![On-policy distillation scored higher on a tenth of the GPU time](images/on-policy-distillation.png)

*On-policy distillation scored higher on a tenth of the GPU time. Qwen3 technical report figures, as reproduced by Thinking Machines*

[This result](https://www.thinkingmachines.ai/blog/on-policy-distillation/) is on maths, not enterprise documents. It is a reason to build on-policy distillation in R2, not a saving to promise customers.

![The smallest student gained most from distillation on all three tasks](images/distillation-by-student-size.png)

*The smallest student gained most from distillation on all three tasks. Knowledge distillation in post-training, table 2 · gains calculated from the reported scores*

In [this 2026 study](https://arxiv.org/pdf/2606.22942), the 8B student did slightly worse than ordinary fine-tuning on science questions. So “do not distil” has to be a possible answer too, and DST-2 and DST-7 give it.

### 18. Charts and analytics

The charts run from bits to business: weight precision and GPU memory, then tokens and data, then training, then quality, then money. The rivals we read chart mainly the training layer. NVIDIA NeMo Helix, for example, plots loss, learning rate and gradient norm, but [does not chart histograms or tables](https://docs.nvidia.com/nemo-helix/v0.11/documentation/customizer-reference/tutorials/metrics).

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| VIS-1 | Give every chart a headline that states the finding and says whether anyone needs to act | R1 | Gap |
| VIS-2 | Open the rows behind any mark, and show the dataset version, time range and sample size | R1 | Gap |
| VIS-3 | Break GPU memory into weights, adapters, gradients, optimiser, activations and cache against the card’s limit, as an estimate before launch and measured during the run | R1 | Gap |
| VIS-4 | Compare 16-bit, 8-bit and 4-bit builds on memory, speed and score for each slice | R2 | Gap |
| VIS-5 | Plot token lengths with the cut-off line, and count the rows that will be cut | R1 | Gap |
| VIS-6 | Show a funnel from documents to chunks, pairs and approved rows, with the reason for each loss | R1 | Lyzr (counts only) |
| VIS-7 | Plot training and validation loss with the best checkpoint marked, plus gradient norm, learning rate and preference margin | R1 | NeMo Helix, Crusoe (part) |
| VIS-8 | Plot GPU use, tokens per second and spend against the estimate while a run is live | R1 | Unsloth Studio (GPU use) |
| VIS-9 | Plot the score for each slice with its confidence interval and the gate line | R1 | Gap |
| VIS-10 | Show which cases a candidate fixed, broke or left unchanged against the live version | R1 | Braintrust (part) |
| VIS-11 | Plot quality against cost and latency for every candidate and reference, and mark the best trade-offs | R1 | Gap |
| VIS-12 | Plot how closely the student matches the teacher, by training step and by category | R2 | Gap |
| VIS-13 | Plot live quality, drift, traffic share and net savings over time, with every version change marked | R2 | Lyzr (traffic only) |
| VIS-14 | Show which layers an adapter changed most, for expert review | R3 | Gap |
| VIS-15 | Export any chart as an image or CSV, and attach it to the evidence pack | R1 | Gap |
| VIS-16 | Offer every chart as a table, and never rely on colour alone | R1 | Enterprise need |

VIS-7 and VIS-8 set the detail for TRN-5, and VIS-9 does the same for EVL-6.

#### What one run should look like

![Mock-up of the run screen: six questions, each answered by one chart](images/run-screen-mockup.png)

*Mock-up of the run screen: six questions, each answered by one chart. Mock-up with sample numbers · one candidate, one screen*

The red strip is the point of VIS-1. It gives the decision and names who acts, and the six charts show why.

#### Bits and bytes: why precision gets its own charts

Memory for the weights alone is the number of parameters times the bits per weight, divided by eight. Fewer bits mean a smaller and cheaper GPU. The open-source [bitsandbytes](https://github.com/bitsandbytes-foundation/bitsandbytes) library loads the weights in 8 or 4 bits, and training then [updates only the small added layers](https://huggingface.co/docs/transformers/v5.14.0/quantization/bitsandbytes.md).

![Loading weights in 4 bits puts a 70B fine-tune on one 80 GB GPU](images/bits-and-gpu-memory.png)

*Loading weights in 4 bits puts a 70B fine-tune on one 80 GB GPU. Unsloth requirements page · minimums, so real runs with long inputs need more*

The figures come from [Unsloth](https://unsloth.ai/docs/get-started/fine-tuning-for-beginners/unsloth-requirements.md). At 16 bits the same 70B job needs 164 GB, which is three H100 cards.

![Four-bit weights cost 0.5 to 1.1 points, so a smaller build needs its own test](images/bits-and-score.png)

*Four-bit weights cost 0.5 to 1.1 points, so a smaller build needs its own test. “Give Me BF16 or Give Me Death”, Open LLM Leaderboard V2 averages · changes calculated*

[This study](https://arxiv.org/html/2411.02355v3) tested models built for serving, on public benchmarks. A customer’s task may lose more or less, so SRV-8 re-runs the gate on every smaller build and VIS-4 shows the trade.

### 19. Desktop app

Nx FineTuningApp is a desktop app for Windows, macOS and Linux. It keeps its own work in a local SQLite database, so one person can go from documents to a tested model on one computer. R1 is this app alone, for one user and without login. R2 adds a team server that the customer runs, for login, roles, a second approver and shared live models. The same engine powers both.

| ID | The system shall | Release | Seen in |
| --- | --- | --- | --- |
| DSK-1 | Run on Windows 11 (x64), macOS (Apple Silicon) and x64 Linux (Ubuntu LTS and Red Hat family) from one codebase, with the same screens | R1 | Kiln, Unsloth Desktop |
| DSK-2 | Install with no other software, no administrator rights and no network, because the installer carries the app, its engine and the local database | R1 | Enterprise need |
| DSK-3 | Keep each local workspace in a SQLite database with its files beside it, and recover cleanly after a crash, a full disk or a failed upgrade | R1 | Enterprise need |
| DSK-4 | Work offline for every step whose model, data and compute are on the computer, and say which steps need a connection | R1 | Kiln, Unsloth Desktop |
| DSK-5 | Check the computer’s GPU, memory, disk and drivers, and say which models and methods it can run before anything is downloaded | R1 | Unsloth Desktop (part) |
| DSK-6 | Train on a local NVIDIA GPU on Windows and Linux, with the training software added on request from a verified package | R1 | Unsloth Desktop |
| DSK-7 | Train LoRA adapters on Apple Silicon, and name the methods that need a GPU server instead | R1 | MLX LoRA Studio |
| DSK-8 | Send a run to a Linux GPU server over SSH, with the same run file and the same screens | R1 | Gap |
| DSK-9 | Let the user chat with a trained model on the computer beside its base model, marked as a test and never as an approved release | R1 | Unsloth Studio |
| DSK-10 | Keep jobs running when the window is closed, and pick them up again after sleep, restart or an app update | R1 | Gap |
| DSK-11 | Store passwords and keys in the operating system’s secret store, and refuse to save them when only plain-text storage is available | R1 | MLX LoRA Studio (macOS) |
| DSK-12 | Encrypt the local database and files at rest, with the key held in the operating system’s secret store | R1 | Enterprise need |
| DSK-13 | Ship signed installers and signed updates, and let an admin pin, delay or turn off updates or supply them offline | R1 | Enterprise need |
| DSK-14 | Connect to a team server, sign in through the browser, and publish a local model line to it for approval and release | R2 | Gap |
| DSK-15 | Back up, restore and move a local workspace to another computer | R1 | Enterprise need |
| DSK-16 | Collect a diagnostics file that the user can read before sharing, with no documents, prompts, weights or secrets in it | R1 | Enterprise need |
| DSK-17 | Support silent install and centrally managed settings | R2 | Enterprise need |

The team server uses PostgreSQL instead of SQLite. SQLite allows [one writer at a time and its fast mode does not work over a network drive](https://www.sqlite.org/wal.html), so a shared SQLite file is not safe for a team. Intel Macs are left out because [PyTorch 2.6 and later has no build for them](https://docling-project.github.io/docling/getting_started/installation/).

## Acceptance scenarios for R1

R1 is done when all twelve of these pass on a customer’s own computers.

1. **Folder to dataset.** The user connects a SharePoint folder. The system classifies, deduplicates, chunks and generates pairs, and every pair opens its source passage.
2. **Unplugged.** With the network off, a user goes from an uploaded file to a tested local model, and every step that needs a connection says so.
3. **Locked teacher.** Choosing Claude, GPT, Gemini or Grok as the teacher is refused until legal approval is attached.
4. **Three candidates.** One launch trains three base models. The cost and memory estimate appears first, and a job that will not fit is blocked.
5. **Honest gate.** A candidate that fails one critical case, or has too few cases, is not promoted, and the report says why.
6. **Deliberate release.** A model that failed or skipped its tests cannot be released. Releasing one that passed needs a confirmation with a reason, and a signed evidence pack is stored.
7. **Stepped rollout and rollback.** Traffic moves from 10% to 50% to 100%, falls back to the frontier model on failure, and returns to the previous version in one action.
8. **Clean exit.** The user exports the weights, datasets, tests and settings, and the model serves on a separate vLLM server.
9. **Honest no.** A task that a cheaper stock model already passes gets “do not fine-tune”, with the rule, the number and the next step shown.
10. **Distilled student.** An approved open teacher trains a smaller student from prompts alone, and the report compares both with the untuned student.
11. **Chart to source.** A reviewer clicks a point on the slice chart and reaches the test case, the answer and the source passage.
12. **Three systems.** The same release passes scenario 2 on Windows 11, macOS on Apple Silicon and Ubuntu.

## Non-functional requirements

The numbers marked “proposed” are starting points to confirm with the first customer. They do not come from a source.

| ID | Area | Requirement | Release |
| --- | --- | --- | --- |
| NFR-1 | Deployment | The team server runs as a single tenant on Kubernetes in the customer’s AWS, Azure or Google Cloud account, or on-premises | R2 |
| NFR-2 | Air gap | Offline install with mirrored images and models, local teacher and judge, offline licence and signed updates | R2 |
| NFR-3 | Data boundary | No training data, prompts, weights or telemetry leave the customer’s network. Turn off the usage tracking that ships on in engines such as [Axolotl](https://github.com/axolotl-ai-cloud/axolotl) | R1 |
| NFR-4 | Isolation | Separate storage, keys, adapters and GPU jobs for each project | R2 |
| NFR-5 | Availability | 99.9% a month for endpoints and router (proposed) | R2 |
| NFR-6 | Router speed | Under 100 ms added at p95, measured and shown on its own (proposed) | R1 |
| NFR-7 | Outages | Security checks fail closed. Routing falls back to a pinned model | R1 |
| NFR-8 | Scale | 50,000 documents, 5 million pairs and 20 billion tokens a month for each customer (proposed) | R2 |
| NFR-9 | Recovery | Back up metadata, datasets and registry. Restore within 4 hours, losing at most 1 hour of data (proposed) | R2 |
| NFR-10 | Supply chain | Safetensors only, malware and licence scans, signed releases, and a software and AI bill of materials | R1 |
| NFR-11 | Encryption | TLS in transit and customer-managed keys at rest, with key revocation tested | R2 |
| NFR-12 | Residency | Pin storage, training, serving and logs to a chosen region | R2 |
| NFR-13 | Assurance | SOC 2 Type II and ISO 27001 for the vendor, yearly penetration test, data processing agreement and sub-processor list | R2 |
| NFR-14 | Observability | OpenTelemetry traces, Prometheus metrics, and request logs in the customer’s own store | R2 |
| NFR-15 | Accessibility | WCAG 2.2 AA for every screen | R2 |
| NFR-16 | Upgrades | Rolling upgrades with no endpoint downtime, and long-term supported releases | R2 |

## Rules the product must support

| Rule | Position in December 2026 | What the app does about it |
| --- | --- | --- |
| [Anthropic commercial terms](https://www.anthropic.com/legal/commercial-terms) | Bars using the service to train competing AI models without approval, and bars helping a third party do so. Its [help article](https://support.claude.com/en/articles/12326764-can-i-use-my-outputs-to-train-an-ai-model.md) allows some narrow models but bans outputs as training targets | CAT-4, CAT-5, DAT-11, DST-3 |
| [OpenAI services agreement](https://openai.com/policies/services-agreement/) | Bars competing models, with an exception for internal classifiers and embeddings | CAT-4, CAT-5, DAT-11, DST-3 |
| [Google Cloud terms](https://cloud.google.com/terms/service-terms) | Bars using output to replace a Google model, whether or not the new model competes | CAT-4, CAT-5, DAT-11, DST-3 |
| [xAI terms on Amazon Bedrock](https://aws.amazon.com/legal/bedrock/third-party-models/) | Bars using any output to train, fine-tune or distil a model unless xAI expressly permits it | CAT-4, CAT-5, DAT-11, DST-3 |
| EU AI Act | High-risk duties for stand-alone systems now start on [2 December 2027](https://www.whitecase.com/insight-alert/eu-ai-omnibus-enters-force-amending-ai-act). Ordinary LoRA runs sit far below the [one-third compute line](https://artificialintelligenceact.eu/gpai-guidelines-overview/) that would make the customer a model provider | TRN-9, REG-6, REG-10 |
| US bank model risk | [SR 26-2](https://www.federalreserve.gov/supervisionreg/srletters/sr2602.htm) replaced SR 11-7 on 17 April 2026. Its [attachment](https://www.federalreserve.gov/supervisionreg/srletters/SR2602a1.pdf) puts generative AI out of scope but still expects governance, so do not advertise “SR 11-7 compliant” | REG-3 to REG-7 |
| GDPR | Regulators may order [erasure of the dataset or the model itself](https://edpb.europa.eu/system/files/2024-12/edpb_opinion_202428_ai-models_en.pdf) | REG-3, MON-9, ADM-10 |

This is research, not legal advice. Counsel should confirm each row before launch.

## Release plan

Each release has one exit test. Dates are left out until the team size and first customer are known.

| Release | Outcome | Main contents | Exit test |
| --- | --- | --- | --- |
| R1, desktop app | One person takes one task from documents to a tested model behind a local endpoint | Fit verdict, documents and uploads, LoRA and DPO, distillation from written answers, answer-first charts, statistical gate, release checks, rule-based router, activity log, installers for three systems | All twelve acceptance scenarios pass |
| R2, enterprise release | Several business units run many model lines on their own | Team server, login, roles, second approver, agent traces, on-policy distillation, concept map, replay and shadow, automatic refresh and demotion, router model, SCIM, SIEM, retention, air gap | A failed scheduled test leads to an approved replacement without engineering help |
| R3, expansion | Harder tasks and wider reach | Reinforcement tuning, tool-using agents, several teachers, custom scripts, cloud export, MCP | One agent workflow with tools beats its frontier baseline on cost at equal quality |

R1 leaves out login, roles and the team server. We expect Fortune 500 security teams to ask for all three before a shared rollout, so R2 starts with them. Build R1 in this order:

1. Upload a JSONL file, test the untuned options, give the fit verdict, then train, test and serve one LoRA model.
2. Add projects, the activity log and release checks around that path.
3. Add the document pipeline in front of it.
4. Add distillation, several candidates, the full gate and the router behind it.

## Build or reuse

Reuse proven open-source engines, and build the governed layer above them. No component below has been installed or tested yet.

| Layer | Recommended | Alternative | Licence of the recommended option |
| --- | --- | --- | --- |
| Supervised and preference training | [TRL](https://github.com/huggingface/trl) with PEFT | Axolotl, which [recommends WSL2 or Docker](https://docs.axolotl.ai/docs/installation.html) on Windows | Apache-2.0 |
| Reinforcement training (R3) | [verl](https://github.com/verl-project/verl) | NeMo RL | Apache-2.0 |
| Deduplication and data quality | [NeMo Curator](https://github.com/NVIDIA-NeMo/Curator) | Own pipeline | Apache-2.0 |
| Document parsing | [Docling](https://arxiv.org/html/2501.17887v1) | Unstructured | MIT |
| Jobs and GPU quotas | [Kubeflow Trainer](https://github.com/kubeflow/trainer) with [Kueue](https://github.com/kubernetes-sigs/kueue) | KubeRay | Apache-2.0 |
| Run tracking and registry | [MLflow](https://github.com/mlflow/mlflow) | Own registry on Postgres | Apache-2.0 |
| Inference | [vLLM](https://github.com/vllm-project/vllm) under KServe and [llm-d](https://github.com/llm-d/llm-d) | SGLang | Apache-2.0 |
| Control plane, screens, gate, licence check, approvals, router policy | Build | [NVIDIA NeMo Helix](https://github.com/NVIDIA-NeMo/nemo-platform) | Own code |
| Distillation | [TRL DistillationTrainer](https://huggingface.co/docs/trl/distillation_trainer) | NeMo RL | Apache-2.0 |
| Loading weights in 8 or 4 bits | [bitsandbytes](https://github.com/bitsandbytes-foundation/bitsandbytes) | None assessed | MIT |
| Charts | [Apache ECharts](https://github.com/apache/echarts) | None assessed | Apache-2.0 |
| Desktop shell | Electron | Tauri | MIT |
| Local database | SQLite, encrypted with SQLCipher | None assessed | Public domain; BSD-style |
| Training on Apple Silicon | MLX-LM | None assessed | MIT |
| Running models on the desktop | llama.cpp server, and MLX-LM for adapters trained on a Mac | None assessed | MIT |

Two parts need a prototype first. vLLM warns that [loading adapters at run time](https://docs.vllm.ai/en/v0.35.0/features/lora/) is unsafe outside an isolated, trusted environment. Splitting traffic between two adapters on one base model is not documented in KServe, so it probably needs our own gateway.

Do not embed the screens of Unsloth Studio or Transformer Lab. Both are AGPL-3.0, which can require sharing our own source code.

## Decisions needed before the build

| Decision | Recommendation | Why |
| --- | --- | --- |
| Which model writes training pairs by default? | An open teacher with permissive terms, such as [NVIDIA Nemotron](https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-nemotron-open-model-license) | It avoids the frontier providers’ limits, and it also works offline |
| Build our own control plane or extend NeMo Helix? | Build our own and reuse engines | Helix is still pre-1.0, and the governed layer is what we would sell |
| Who is the first customer, and in which industry? | One regulated business unit with a narrow, high-volume document task | It sets the first connectors, cloud, test cases and rules |
| Which cloud comes first? | The first customer’s cloud | The design stays on Kubernetes, so the others follow |
| Customer-hosted only, or our own hosted version too? | Customer-hosted first | Some 2026 model licences restrict offering tuning as a service to third parties |
| How is it priced? | Per production model line, with retraining included | Lyzr proposes $250,000 a year for five and $35,000 for each extra one, so buyers can compare |
| Which limits trigger a “no”? | Start with 100 usable examples, and break-even against the cheapest model that passes | Both are proposals. The first customer’s own test results should reset them |
| Do we add an ontology layer? | No full layer. Add a light concept map in R2, and keep it only where it raises test scores | The map helps training data, but automatic ontologies still need heavy correction |
| Desktop app, shared server or both? (decided) | Desktop app first, for one user without login or roles. The shared server follows in R2 | Aryan’s decision on 25 December 2026 |

## Main risks

| Risk | Evidence | Control |
| --- | --- | --- |
| Tuning weakens safety even with harmless data | One [2023 study](https://ar5iv.labs.arxiv.org/html/2310.03693) saw harmful output rise from 5.5% to 31.8% on GPT-3.5 Turbo | EVL-10 |
| Models memorise personal data | The best method in a [2026 study](https://arxiv.org/html/2601.17480) cut direct memorisation by only about 40% | CUR-5, EVL-11 |
| Someone poisons a synced folder | About [250 bad documents](https://arxiv.org/html/2510.07192v1) were enough whatever the corpus size, and normal tests looked fine | SRC-10, MON-5 |
| A tuned model ignores document permissions | Weights cannot filter by user, so everyone who can call the model can reach what it learned | SRC-6, DAT-12 |
| The judge is wrong | In a [2026 test](https://arxiv.org/html/2604.23178), a small one-author study, the best setup agreed with people 71% of the time | EVL-4, EVL-5 |
| The gateway is attacked | [LiteLLM](https://docs.litellm.ai/blog/security-update-march-2026) shipped two poisoned releases in March 2026 | NFR-10, ADM-3 |
| A better base model makes ours obsolete | a16z cites the pace of model improvement as a reason enterprises avoid tuning | CAT-7 |
| Falling prices remove the saving | Claude Haiku 5.5 now [lists at $0.10 per 1M input tokens](https://platform.claude.com/docs/en/about-claude/pricing?hsLang=en), so cost alone rarely justifies tuning against it | FIT-11, FIT-14 |
| Tuning makes a model forget general skills | In [one test](https://www.thinkingmachines.ai/blog/on-policy-distillation/), training on company documents cut an instruction score from 85% to 45%. Mixing in general data and then distilling brought it to 83% | EVL-12, DST-12 |
| A student copies the teacher’s length, not its skill | [AWS warns](https://docs.aws.amazon.com/sagemaker/latest/dg/customizing-models-distillation.html) that answers can grow longer without getting more accurate | DST-5, DST-7 |

## Evidence and limits

Research ran on 25 December 2026. Linked pages were read that day, some as stored copies. The [Lyzr screens](reference/lyzr-screens.md) and the [competitors](reference/competitors.md) are in separate files.

- **Lyzr’s app is a guided demo.** Its numbers are illustrative. They show intended behaviour, not proven results.
- **No product was used hands-on.** “Gap” means we found no documentation, not that the function does not exist.
- **The 500 of 500 figures are our own arithmetic.** With 500 straight passes, the true failure rate could still be up to 0.6%. With the 100 blind cases alone, it could be up to 3%.
- **Release choices are our judgement.** No source ranks what Fortune 500 buyers block on. R1 holds 129 requirements, so expect to trim it if 14 developers cannot keep pace.
- **Still to check:** HIPAA duties, ISO 42001, country data laws, contract prices for H2O and Oumi, and the exact wording of high-risk rules for lending and insurance.
- **Six charts use published figures and one is a mock-up.** The break-even chart is our arithmetic on list prices. The run screen uses made-up numbers.
- **Distillation results come from public benchmarks.** None of them test enterprise documents, so the first customer’s own test decides.
