# Documents for tests

Everything in this folder is made up. "Sample Mutual", its claims, people and amounts do not exist.

- `documents/`: 50 files in the types that the app reads. The PDF files, scans and Office files were made by `make_documents.py`.
- `expected.json`: what a reader sees in each file, such as the texts in reading order, the cells of the tables, and how the text of each page has to be found.
- `content.py`: the texts.

`17-orders-for-an-ai.pdf` contains orders for an AI model. They are there to test that the app stores them as plain text.

The result of reading these files is in [docs/decisions/E08.5.md](../../docs/decisions/E08.5.md).
