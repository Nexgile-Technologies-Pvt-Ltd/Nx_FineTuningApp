# Documents with planted copies

**Made-up sample data.** No company, rule or case in these files is real.

- `documents.jsonl`: one document in each line.
- `pairs.json`: the pairs that were planted. Every other pair is not a copy.

| Kind | What was planted | What the app should do |
| --- | --- | --- |
| `exact` | The same text with another name or other spaces | Suggest to remove one |
| `near` | A few words changed or one sentence added | Suggest to remove one |
| `number` | One number is different | Show it, mark the number, and suggest nothing |
| `negation` | One "not" is different | Show it, mark the word, and suggest nothing |
| `meaning` | The same content in other words | Show it, and let a person decide |
| `translation` | The same text in German | Not a copy, unless the user wants that |
| `template` | A form with the same frame and another case in it | Not a copy once the user ignores the frame |
