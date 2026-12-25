# Competitors

No product we reviewed documents the whole chain: documents and agent traces in, a statistical gate, named approvals, routing that includes the customer’s own tuned model, and governed refresh. The field also shrank in 2026, so buyers will ask any vendor about continuity. Status is as of 25 December 2026.

## Feature comparison

“Yes” means documented on a page we opened. “Part” means a limited or preview version. “Not found” does not prove the feature is missing.

| Product | Live document sync | Agent traces as training data | Gate before release | Approval step | Router includes tuned models | Drift response | Runs in customer cloud |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Lyzr Openfinetuner | Yes | Playbook only | Yes, all cases must pass | Yes, on routing | Yes | Automatic retrain | Yes |
| CoreWeave Model Distillation (private preview) | Not found | Yes | Part, win-rate score | Not found | Yes, weighted | Not found | Not found |
| Mubit (waitlist) | Not found | Yes | Yes, with tolerances | Not found | Yes | Automatic demotion | Yes |
| Distil Labs | Not found | Yes | Part, frozen test set | User approves the test set | Fallback only | Manual retrain | Yes |
| H2O Cascade | Not found | Not found | Not found | Not found | Not found | Not found | Yes, and air-gapped |
| Oumi | Not found | Yes | Not found | User decisions at each stage | Not found | User picks what to fix | Yes |
| Amazon SageMaker AI | Not found | Not found | Human approval | Yes | Not found | Manual chain | AWS account |
| Microsoft Foundry | Not found | Not found | Part, safety check | Not found | Not mentioned | Not found | Azure only |

## Distillation on offer

Managed services stop at written answers. Every on-policy option we found is run from code, so an on-policy run started from a screen is open ground.

| Product | What the student learns from | How it runs | Main limit |
| --- | --- | --- | --- |
| [Amazon SageMaker AI](https://docs.aws.amazon.com/sagemaker/latest/dg/customizing-models-distillation.html) | Written answers | Managed | Token scores and on-policy are “not currently supported” |
| [Amazon Bedrock](https://docs.aws.amazon.com/bedrock/latest/userguide/prequisites-model-distillation.html) | Written answers | Managed | Nova to Nova or Llama to Llama. Claude is not available |
| [Google Gemini Distillation Service](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/tuning/distillation) | Written answers and reasoning | Early access, allowlist only | One teacher, one student, text only |
| [CoreWeave](https://docs.coreweave.com/model-distillation/studio/relabeling.md) | Production answers rewritten by a stronger model | Private preview | Four student models |
| [Fireworks](https://docs.fireworks.ai/fine-tuning/training-api/cookbook/distillation.md) | Token scores, on-policy | Python | Teacher and student need a matching tokenizer |
| [Tinker](https://tinker-docs.thinkingmachines.ai/cookbook/recipes/distillation/) | Written answers or token scores, on-policy | Python | LoRA only |
| [TRL](https://huggingface.co/docs/trl/distillation_trainer), [NeMo RL](https://docs.nvidia.com/nemo/rl/latest/about/algorithms/mopd.html) and [verl](https://verl.readthedocs.io/en/latest/_sources/algo/opd.md.txt) | Token scores, on-policy | Open-source code | You run the GPUs and the teacher |

## Direct rivals

| Product | Status | Worth borrowing |
| --- | --- | --- |
| [CoreWeave Model Distillation](https://docs.coreweave.com/model-distillation/overview.md) (from OpenPipe) | Private preview | Trace filters, splits that keep a conversation together, relabelling with the original kept, a zero-weight route kept ready for rollback |
| [Mubit](https://docs.mubit.ai/train/exam.md) | New in 2026, waitlist | Gate that blocks by default, shadow and canary states, automatic demotion, a block on runs that would lose money |
| [Distil Labs](https://www.distillabs.ai/docs/build/autoresearch/) | Active | Improvement loop with a frozen test set, noise measured by repeated runs, price shown before launch |
| [H2O Cascade](https://h2o.ai/platform/llm-studio/) (was Enterprise LLM Studio) | Active | Air-gapped install, model allow-list, usage records that survive deletion, control by coding agents |
| [Oumi](https://oumi.ai/) | Active | A guided flow that states what the system does and what the user decides, and failure themes |
| [Kiln AI](https://github.com/Kiln-AI/Kiln) | Active, free app | Simple review for non-technical experts, judge aligned to the user’s ratings |
| [Adaptive ML](https://www.datadoghq.com/ja/blog/datadog-acquires-adaptive-ml/?lang_pref=ja) | Bought by Datadog, June 2026 | Five grader types, clear default roles including annotator |
| [Datawizz](https://docs.datawizz.ai/llms.txt) | Site now redirects to another product | Structured feedback signals with score, weight and correction |
| [NVIDIA Data Flywheel](https://github.com/NVIDIA-AI-Blueprints/data-flywheel) | Deprecated, April 2026 | Reference design only |
| [TensorZero](https://github.com/tensorzero/tensorzero) | Archived, June 2026 | Reference design only |
| [Predibase](https://www.rubrik.com/products/predibase) | Bought by Rubrik, separate sale not confirmed | Serving many adapters on one GPU |

Two more start-ups launched in summer 2026. [Orchestra](https://www.ycombinator.com/launches/SPb-understudy-the-self-optimizing-inference-cloud) turns captured traffic and expert corrections into specialist models. [Experiential Labs](https://www.ycombinator.com/companies/experiential-labs) moves what a model learned to newer base models, and offers a contract guarantee of at least 50% lower cost.

We could not confirm the status of Lamini. Arcee AI and Inference.net now lead with their own models and inference, not tuning.

## Clouds, labs and data platforms

| Vendor | Position in December 2026 | Worth borrowing |
| --- | --- | --- |
| [OpenAI](https://developers.openai.com/api/docs/deprecations) | Self-serve tuning closed on 15 December, Evals closed on 30 November | Its job format, which others still accept |
| [Amazon SageMaker AI](https://docs.aws.amazon.com/sagemaker/latest/dg/customizing-models.html) | Active, and the widest function set | Approval before deployment, automatic lineage, multi-turn agent training, synthetic data from documents |
| [Amazon Bedrock](https://docs.aws.amazon.com/bedrock/latest/userguide/reinforcement-fine-tuning.html) | Active | Training from stored production logs |
| [Google Cloud](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/tuning/open-model-tuning) | Active, with 24 open models | Weights delivered to the customer’s bucket, an endpoint for each checkpoint |
| [Microsoft Foundry](https://learn.microsoft.com/en-gb/azure/foundry/fine-tuning/overview) | Active | Graders tested before training, residency tiers, separate rights to train and to deploy |
| [Mistral Forge](https://mistral.ai/products/forge) | Sales-led, and the self-serve API is deprecated | Regression suites and rollback, from marketing pages only |
| [Databricks](https://docs.databricks.com/aws/en/large-language-models/foundation-model-training/) | Managed tuning ended, replaced by run-your-own-code GPUs | One catalogue for data and models |
| [Snowflake](https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-finetuning) | Old service ends in Q1 2027, new one in preview | A separate right to start training |
| [Cohere](https://docs.cohere.com/docs/deprecations) | Self-serve tuning retired in September 2025 | Expert-led service model |
| [Red Hat OpenShift AI](https://docs.redhat.com/en/documentation/red_hat_openshift_ai_self-managed/3.4/html/customize_models_for_gen_ai_and_agentic_ai_applications/train-the-model-by-using-your-prepared-data_custom-models) | Active | Training on-premises, and a method that limits forgetting |
| [Dataiku](https://doc.dataiku.com/dss/latest/generative-ai/model-fine-tuning.html) | Active | No-code recipe that also works offline |

IBM’s documentation is inconsistent. [One page](https://au-syd.dai.cloud.ibm.com/docs/content/wsj/analyze-data/fm-tuning-methods.html?context=wx) says watsonx.ai tuning would be removed on 10 September 2026, and [another](https://www.ibm.com/docs/SSYOK8/wsj/analyze-data/fm-tuning-methods.html) shows no notice.

## Specialist training platforms

Prices are per 1M training tokens unless stated, from vendor pages.

| Vendor | Self-serve managed tuning | Example price | Worth borrowing |
| --- | --- | --- | --- |
| [Together AI](https://docs.together.ai/docs/fine-tuning/overview.md) | Open | Llama 3.1 8B LoRA $0.34, DPO $0.84 | Token preview, price before launch, best checkpoint kept, weights at any step |
| [Nebius Token Factory](https://docs.tokenfactory.nebius.com/post-training/overview.md) | Open | Not confirmed | Licence shown for each model |
| [Crusoe](https://docs.crusoe.ai/serverless-fine-tuning/how-it-works.md) | Open, LoRA only | Not confirmed | Clean console flow, customer key per project |
| [Fireworks AI](https://docs.fireworks.ai/fine-tuning/managed-finetuning-intro.md) | Closed to new jobs, code-only API remains | Qwen 3.6 35B $2.14 | Many adapters on one base model |
| [Baseten](https://docs.baseten.co/training.md) | Code-first | Qwen4 35B $0.65 | Exportable audit logs, workloads in the customer’s cloud |
| [Tinker](https://tinker-docs.thinkingmachines.ai/tinker/models/models_and_pricing/index.md) (Thinking Machines) | Code-first | Qwen4 35B $0.65 | A simple training loop that others now copy |
| [Prime Intellect](https://docs.primeintellect.ai/hosted-training/what-is-lab.md) | Settings file | Shown only in its command line | Reusable environments, live view of agent attempts |
| [Anyscale](https://docs.anyscale.com/llm/fine-tuning.md) | Templates | Not confirmed | Broadest method list, compute in the customer’s cloud |
| [Modal](https://modal.com/pricing.md) | Code-first | H100 at $4.29 an hour | Billing by the second |

Hugging Face says [AutoTrain](https://huggingface.co/docs/autotrain/index) is no longer maintained.

## Open-source studios

| Project | Licence | Relevance |
| --- | --- | --- |
| [NVIDIA NeMo Helix](https://github.com/NVIDIA-NeMo/nemo-platform) | Apache-2.0, still pre-1.0 | Closest open-source rival: Kubernetes, screens, API, LoRA to GRPO, tests and guardrails |
| [Unsloth Studio](https://unsloth.ai/docs/new/studio.md) | AGPL-3.0, beta | Strong single-user design, with datasets built from documents |
| [Transformer Lab](https://github.com/transformerlab/transformerlab-app) | AGPL-3.0 | Team job queue and experiment tracking |
| [LLaMA-Factory](https://github.com/hiyouga/LLaMA-Factory) | Apache-2.0 | Wide model and method coverage, slower releases in 2026 |
| [H2O LLM Studio](https://github.com/h2oai/h2o-llmstudio) | Apache-2.0 | No-code screens and experiment comparison |

## Data and evaluation tools

| Tool | Worth borrowing |
| --- | --- |
| [NeMo Curator](https://docs.nvidia.com/nemo/curator/v26.07/curate-text/process-data/deduplication.md) | Three-tier duplicate removal with a preview mode |
| [NeMo Data Designer](https://docs.nvidia.com/nemo/datadesigner/concepts/columns) | Judges and validators inside the generation flow |
| [Unstructured](https://docs.unstructured.io/ui/sources/sharepoint) | Captures SharePoint permissions, but warns not to enforce access with them |
| [Labelbox](https://docs.labelbox.com/docs/consensus) | Live agreement score between reviewers |
| [LangSmith](https://docs.langchain.com/langsmith/annotation-queues) | Expert queues with rubrics, pairwise mode and locking |
| [Braintrust](https://docs.braintrust.dev/evaluate/run-in-ci.md) | Test gate that blocks a code merge |
| [Promptfoo](https://github.com/promptfoo/promptfoo) | Red-team tests, now owned by OpenAI, MIT licence |

## Routers and gateways

Independent tests show routing saves money but costs some accuracy. On [RouterArena](https://arxiv.org/html/2510.00202v3), GPT-5’s own router scored 74.0% at $14.02 per 1,000 queries. A low-cost router, MIRT-BERT, scored 66.9% at $0.15. No router led on every measure.

| Product | Method | Limit for our use |
| --- | --- | --- |
| [Microsoft Foundry model router](https://learn.microsoft.com/en-us/azure/foundry/openai/concepts/model-router) | Trained router over 45 models, with balanced, cost and quality modes | Does not mention customers’ tuned models |
| [Bedrock prompt routing](https://docs.aws.amazon.com/bedrock/latest/userguide/prompt-routing.html) | Predicts quality for exactly two models in one family | Cannot use the customer’s own results |
| [Databricks gateway](https://docs.databricks.com/aws/en/ai-gateway/configure-endpoints) | Percentage split and fallback, with logs in the customer’s tables | Smart routing covers only subagents since November |
| [vLLM Semantic Router](https://vllm.ai/blog/2026-06-05-v0.3-vllm-sr-themis-release) | Signals and rules, with shadow, activate, revert and replay | Self-hosted, with no business approval step |
| [Not Diamond](https://docs.notdiamond.ai/docs/router-training-quickstart) | Trains a router on the customer’s own scores, from 15 samples | Picks a model only. Fallback not found in its docs index |
| [LiteLLM](https://docs.litellm.ai/blog/security-update-march-2026) | Open-source gateway with keys, budgets and fallback | Poisoned releases in March 2026, so security teams will ask |

Ownership is moving here too. [Stripe agreed to buy OpenRouter](https://stripe.com/newsroom/news/stripe-agrees-to-acquire-openrouter) in August 2026, and [Palo Alto Networks announced a deal for Portkey](https://thenewstack.io/palo-alto-portkey-ai-gateway/) in the spring.

## Where we can win

1. Documents and agent traces in one model line.
2. A gate with confidence limits that can answer “not enough cases”.
3. Separation of duties and a signed evidence pack on every promotion.
4. A licence check on teachers, judges and base models.
5. Document permissions carried through to who may call the model.
6. Handling base-model retirement: tune again, test again and swap.
7. A guaranteed exit, after a year in which many vendors closed products.
8. A verdict that says “do not fine-tune”, with the test results and costs behind it.
9. On-policy distillation from a screen, with licence and tokenizer checks before launch.
10. Charts that state a finding and open the rows behind it, from bits per weight to net savings.
