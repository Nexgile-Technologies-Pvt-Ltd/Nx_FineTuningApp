# Files in the usual formats

All of it is made up for tests: no customer wrote these questions, and no rule in them is real.
The formats are described in `docs/decisions/E11.9.md`. `test_import_files.py` in the datasets module reads each file.

| File | What it shows |
| --- | --- |
| `openai-chat.jsonl` | system messages, calls of tools, an answer with the weight 0 |
| `openai-preference.jsonl` | a better and a worse answer, as OpenAI writes them |
| `trl-preference.jsonl` | the same for TRL, also with the question inside the answers |
| `trl-prompt-completion.jsonl` | a prompt with a completion |
| `alpaca.json` | instruction, input, output and earlier turns |
| `sharegpt.json` | a conversation with a call of a tool |
| `chat.parquet` | messages in a Parquet file |
| `table-german-cp1252.csv` | a table with German names, semicolons and an old Windows encoding |
| `mixed-utf16.jsonl` | three formats in one file, UTF-16, and three records that cannot be used |
