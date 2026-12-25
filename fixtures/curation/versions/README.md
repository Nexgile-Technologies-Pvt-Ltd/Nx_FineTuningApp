# Documents in several versions

**Made-up sample data.** No company, rule or price in these files is real.

- `documents.jsonl`: one document in each line.
- `expected.json`: what the app should say about each one on 25 December 2026. `null` means that the
  document is no version of another one.

| Documents | What was planted | What the app should do |
| --- | --- | --- |
| `travel-1` to `-3` | A chain with a version that starts in 2027 | The second one stays until that day |
| `travel-draft` | A draft with a higher number | Leave it alone, because a draft replaces nothing |
| `expenses-…` | Two areas next to each other | Both stay, each with its area |
| `leave-…` | The new one covers a part of the old area | Both stay |
| `safety-…` | The new one covers more than the old area | Suggest to retire the old one |
| `prices-…` | Only a year in the name | Ask for the date |
| `discount-…` | 03/04/2026 | Ask, because it is in March or in April |
| `onboarding-…` | Two days of effect in one text | Ask |
| `access-…` | The later date has the lower number | Ask |
| `warranty-…` | Only one of them names a country | Ask |
| `reise-…`, `conges-…`, `gastos-…` | The same in German, French and Spanish | Suggest to retire the old one |
| `minutes-…`, `press-…` | Nearly the same text, and nothing about a version | Nothing |
