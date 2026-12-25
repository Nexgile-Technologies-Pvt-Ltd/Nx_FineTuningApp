# Sample token use

**All tasks, agents, amounts and texts here are made up.** They test the import of token use (`engine/nx_engine/modules/fit/usage/`). Nothing in here comes from a customer or a provider.

| File | What it shows |
| --- | --- |
| `sample-days.csv` | One line for each day and task, with spend in USD. Totals: 12 lines, 1,830 requests, 9,150,000 input tokens, 1,098,000 output tokens, 61.50 USD |
| `sample-german.csv` | Semicolons, decimal commas, days first, Windows encoding, and a line with the total at the end. Totals without that line: 4 lines, 410 requests, 1,234,567 input tokens, 98,765 output tokens, 1,276.40 EUR |
| `sample-requests.jsonl` | One request on each line, with nested values, prompts, a time zone and no spend. Totals: 6 requests, 21,000 input tokens (6,000 of them cached), 2,100 output tokens. One more line is broken |
