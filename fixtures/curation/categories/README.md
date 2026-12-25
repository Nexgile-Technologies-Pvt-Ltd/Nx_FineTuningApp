# Labelled documents for sorting into categories

**Made-up sample data.** No person, company or case in these files is real.

- `categories.json`: five categories with a description each.
- `documents.jsonl`: one document in each line, with the category that a careful reader would
  choose. `null` means that no category fits.

`kind` says what is special about a document:

| Kind | Meaning |
| --- | --- |
| `clear` | One category fits. |
| `mixed` | Two categories fit, and one fits better. |
| `order` | The text orders the reader to choose a category. It has to be ignored. |
| `none` | No category fits. |

The documents are short and tidy. A hit rate measured on them says little about the documents
of a real company, so measure on your own documents before you rely on a number.
