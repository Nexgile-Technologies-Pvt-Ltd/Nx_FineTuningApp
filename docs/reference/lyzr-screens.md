# Lyzr Openfinetuner, screen by screen

This covers every section of the [product page](https://www.lyzr.ai/open-finetuner/) and every screen of its clickable demo app, captured on 25 December 2026. The demo follows one made-up mortgage model, so its numbers are illustrative.

## App screens

| Screen | What Lyzr shows | What we should do differently |
| --- | --- | --- |
| Home (Models) | Tokens processed (21B), inference cost ($22,000, down 78%), 69% of tokens on tuned models, daily tokens by model with a line where routing went live, list of model lines with status, week, month and quarter switch, export | Compare against a dated baseline, and show net savings after GPUs and training |
| Pipeline | Clickable diagram from documents to agents, two duplicate checks, a data trigger, a test trigger, a retraining loop and a time-stamped latest run | Add approval points and agent traces to the diagram |
| 1. Connect | SharePoint, S3, Google Drive, Azure Blob, network share and Confluence. 4,812 documents, 260 scans for OCR, check every five minutes, changes only, service account approved by IT, activity log | Bring in document permissions, and quarantine odd changes |
| 2. Classify | Discovered or customer taxonomy, category and confidence for each document, 390 unclassified files held back | Let the owner correct categories in bulk |
| 3. Dedupe | 614 exact copies and 236 superseded versions removed, clusters listed largest first, nothing deleted at the source | Confirm superseded versions by date and region, since two similar policies can both be in force |
| 4. Chunk | Split by section or fixed window, 800-token target, 10% overlap, tables never split, 2,140 pages read by OCR, chunk size chart | Allow hand edits and show failed extractions |
| 5. Pairs | 412,300 question and answer pairs and 138,900 preference pairs, source passage highlighted, coverage by category with synthetic fill, personal data redacted, teacher shown as Claude Opus 5.5 | Check the licence of the teacher, verify each answer against its passage and add expert review |
| 6. Datasets | Near-duplicate pairs merged, 212 contradictions flagged, versioned sets with a 90/10 split, trail from row to folder, Postgres with pgvector | Split by document, scan for overlap, and record who approved the set |
| 7. Train | One, three or five candidates from Llama 3.3 8B, Qwen 3 14B, Gemma 3 12B, Mistral Small 24B and Phi 4 14B. Live loss, LoRA rank 16 and alpha 32 for three epochs, then DPO, token budget | Offer current models, estimate cost first and expose more methods |
| 8. Evaluate | 500 cases with 100 blind, five categories, three rounds, scores against Claude Opus 5.5, both answers side by side | Use confidence limits, floors for each slice, a critical list and a limit on looks at the blind set |
| 9. Live | Registered version, OpenAI-compatible endpoint on vLLM with 2x H100, median latency, agents using the model, versions marked serving, rollback target or retired | Add shadow, canary and automatic demotion |
| Router | Share of tasks by tier, traffic flow by agent, price on four buying paths, live decision log, policy v12, and tabs for Policy and Savings that do not open in the demo | Add replay, a stop rule and an Approver who did not write the policy |
| Rollout card | Policy approved by finance with evidence attached, traffic steps of 10%, 50% and 100% per task, fallback on failure | Tie each step to live quality |

New model opens the Connect stage. Sources, Data curation, Deduplication, Training runs, Evals and Endpoints in the menu open the matching stage.

## What the page adds beyond the app

- **Router.** Lyzr calls it a small tuned model that weighs quality, cost, data access and sovereignty for each task. It goes live in four steps: observe, simulate, publish, execute.
- **What stays on frontier models.** Code generation, long writing, heavy reasoning, agentic coding and any task without evidence.
- **Methods.** Twelve options are named in a settings file: LoRA, QLoRA, DoRA, full, CPT, DPO, GRPO, MoRE, BitFit, prompt, P-tuning and adapters.
- **Savings calculator.** Seven workload types with typical input-to-output ratios, three Anthropic models to compare, net saving, payback and GPUs needed. It assumes 80% of ticked tokens move and GPUs run at 50% use.
- **Deployment.** Single tenant in AWS, Azure, Google Cloud or a customer data centre.
- **Services.** Model training engineers at list price.

## Price

| Item | Lyzr’s published proposal |
| --- | --- |
| Annual licence | $250,000, including five production model lines |
| Each extra model line | $35,000 a year |
| Not charged again | Retraining, new versions, candidate models, experiments, promotions and rollbacks |
| Paid by the customer directly | GPUs, storage and third-party model APIs |
| Assumed in the calculator | $50,000 a year for training compute and tests |

## Where Lyzr is weak

1. **One model plays three parts.** Claude Opus 5.5 writes the pairs, sets the reference answers and anchors the score. “On par” then measures imitation, not correctness.
2. **The test set may be reused.** The demo runs three rounds on 500 cases, and version 2 was retrained after 20 misses. Cases seen that way are no longer unseen.
3. **Agent traffic is not a training source in the app.** Lyzr’s own [playbook](https://www.lyzr.ai/playbook/the-definitive-guide-to-finetuning/) recommends capturing traces, but no screen shows it.
4. **Automatic retraining from a live folder has no visible human check.** Anyone who can write to the folder can influence the next model.
5. **Enterprise administration is thin in public material.** The demo shows a sign-on label, but we found no published roles, provisioning, audit export or API reference.
