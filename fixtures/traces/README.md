# Sample files with traces

ALL DATA IN THESE FILES ARE MADE UP. The people, the company and the claims do not exist. The addresses end in `example.com`, and the phone number is no real one.

Each file has the form in which one tool writes its traces, by the documentation of that tool. None of them was exported from a running Langfuse, Braintrust or OpenTelemetry collector, because no account was there to do it with.

| File | Form | Source of the form |
|---|---|---|
| `langfuse-observations.jsonl`, `.csv` | Export of observations (`observations_v2`), as JSON Lines and as a table | [Export to blob storage](https://langfuse.com/docs/api-and-data-platform/features/export-to-blob-storage) |
| `langfuse-traces.jsonl` | The older export of `traces/`, without observations | the same page, "Upgrade a legacy export" |
| `langfuse-api.json` | An answer of the API for observations | [OpenAPI description](https://cloud.langfuse.com/generated/api/openapi.yml) |
| `langfuse-trace.json` | One trace with its observations and scores. The page says what is in the file, not how the fields are nested, so this is taken from the answer of the API | [Export a single trace](https://langfuse.com/faq/all/export-single-trace-or-session) |
| `braintrust-logs.jsonl` | Export "Logs (spans)" | [Export to cloud storage](https://www.braintrust.dev/docs/admin/automations/export-to-cloud-storage) |
| `braintrust-api.json` | An answer of the API for logs | [OpenAPI description](https://github.com/braintrustdata/braintrust-openapi), `ProjectLogsEvent` |
| `opentelemetry-spans.jsonl` | OTLP as lines of JSON, conventions 1.37 and 1.41 | [File exporter](https://opentelemetry.io/docs/specs/otel/protocol/file-exporter/), [attributes for models](https://opentelemetry.io/docs/specs/semconv/registry/attributes/gen-ai/) |
| `opentelemetry-older.jsonl` | Older ways: numbered attributes, and messages in events | the same page |
| `opentelemetry-unknown-version.jsonl` | Conventions "1.99.0", which do not exist. The app has to refuse this file and name the version | made up |

In every file, one person did not agree to storing, one request has no answer, and one answer is a call of a tool, where the form has a place for that.

## `failure-themes.jsonl`

321 questions to four agents (an insurance, the staff office of a company, a telephone company and a shop), all written for this file. Each line has the theme that was planted in it, or `null` when the question belongs to none.

`vector` is what the embedding model of the app, [Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) (Apache-2.0), makes of the question: the first 256 of its 1,024 numbers, as whole numbers from -127 to 127, base64. They were made on 25 December 2026 with transformers 5 on a processor, with the last token as the model card says. So the tests need no model.
