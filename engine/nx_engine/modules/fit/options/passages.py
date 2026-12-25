"""A small search over the curated chunks, for the retrieval test (FIT-8).

It ranks by shared words (BM25), which SQLite can do by itself. Nothing is downloaded, and no text
leaves this computer for the search. The index stays in memory, because a file beside the workspace
would not be encrypted (docs/decisions/E20.2.md). It is made again when the chunks change.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from collections.abc import Iterator, Sequence

from nx_engine.contracts.curation import MAX_PAGE_SIZE, Chunk, ChunkFilter, Curation

#: How many passages go to the model with each question (proposed).
PASSAGES = 5

_WORD = re.compile(r"\w+")
# Scripts that do not put spaces between words. Pairs of characters stand in for words there.
_NO_SPACES = re.compile(r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff]+")
_MOST_WORDS = 200


def words_of(text: str) -> list[str]:
    """The words to search for. Every script gets some, also those without spaces."""
    found: list[str] = []
    for word in _WORD.findall(text.casefold()):
        at = 0
        for run in _NO_SPACES.finditer(word):
            found += [word[at : run.start()]] if run.start() > at else []
            letters = run.group()
            found += [letters[n : n + 2] for n in range(max(1, len(letters) - 1))]
            at = run.end()
        found += [word[at:]] if at < len(word) else []
    return found


class PassageSearch:
    """Finds passages in the newest chunks of one project. It follows ``PassageProvider``."""

    def __init__(self, project_id: str, curation: Curation) -> None:
        self._project_id = project_id
        self._curation = curation
        self._lock = threading.Lock()
        self._index: sqlite3.Connection | None = None
        self._indexed: str | None = None
        """The set of chunks in the index."""

    def passages(self, question: str) -> Sequence[str]:
        """The best passages. The question may come from a blind case, so it is never logged."""
        first = self._first()
        wanted = list(dict.fromkeys(words_of(question)))[:_MOST_WORDS]
        if first is None or not wanted:
            return ()
        query = " OR ".join(f'"{word}"' for word in wanted)
        # copies of one document hold the same passage, so look at more than are needed
        sql = (
            "SELECT chunk_id FROM words JOIN chunks ON chunks.rowid = words.rowid "
            "WHERE words MATCH ? ORDER BY bm25(words), words.rowid LIMIT ?"
        )
        with self._lock:
            found = self._made(first.chunk_set_id).execute(sql, (query, PASSAGES * 4)).fetchall()
        texts = dict.fromkeys(self._curation.get_chunk(chunk_id).text for (chunk_id,) in found)
        return tuple(texts)[:PASSAGES]

    def is_empty(self) -> bool:
        return self._first() is None

    def longest_tokens(self) -> int:
        """The most tokens that the passages of one question can have, from a sample of chunks."""
        page = self._curation.list_chunks(ChunkFilter(self._project_id, limit=MAX_PAGE_SIZE))
        return max((chunk.token_count for chunk in page.items), default=0) * PASSAGES

    def _first(self) -> Chunk | None:
        page = self._curation.list_chunks(ChunkFilter(self._project_id, limit=1))
        return page.items[0] if page.items else None

    def _made(self, chunk_set_id: str) -> sqlite3.Connection:
        if self._index is not None and self._indexed == chunk_set_id:
            return self._index
        if self._index is not None:
            self._index.close()
            self._index = None
        # used by one thread at a time, but not always by the same one
        index = sqlite3.connect(":memory:", check_same_thread=False)
        index.execute("CREATE TABLE chunks (chunk_id TEXT NOT NULL)")
        index.execute(
            "CREATE VIRTUAL TABLE words USING fts5(body, content='', "
            "tokenize='unicode61 remove_diacritics 0')"
        )
        for chunk in self._chunks(chunk_set_id):
            row = index.execute("INSERT INTO chunks (chunk_id) VALUES (?)", (chunk.id,)).lastrowid
            words = " ".join(words_of(" ".join((*chunk.heading_path, chunk.text))))
            index.execute("INSERT INTO words (rowid, body) VALUES (?, ?)", (row, words))
        index.commit()
        self._index, self._indexed = index, chunk_set_id
        return index

    def _chunks(self, chunk_set_id: str) -> Iterator[Chunk]:
        cursor: str | None = None
        while True:
            page = self._curation.list_chunks(
                ChunkFilter(
                    self._project_id,
                    chunk_set_id=chunk_set_id,
                    cursor=cursor,
                    limit=MAX_PAGE_SIZE,
                )
            )
            yield from page.items
            cursor = page.next_cursor
            if cursor is None:
                return
