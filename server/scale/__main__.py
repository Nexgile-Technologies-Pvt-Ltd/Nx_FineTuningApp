"""Fills a team server with made-up data and measures its lists, alone and beside heavy work.

    NX_TEST_POSTGRES_URL=postgresql+pg8000://nx:nx@localhost/postgres \\
    AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... \\
    uv run python -m server.scale --storage https://storage.example.com

Full size is 50,000 documents, 5 million pairs and a month with 20 billion tokens (NFR-8). It needs about 40 GB and some
hours. `--part 0.01` makes a hundredth of all three. The storage needs the empty buckets `made-up-files` and
`made-up-documents`. The results go to the screen as Markdown. With `--keep FOLDER` the server and its database stay, and
the next call with this folder only measures again.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

import httpx
import sqlalchemy as sa

from . import fill, lists
from .a_server import Running, Storage, running

DOCUMENTS = 50_000
PAIRS = 5_000_000
TOKENS = 20_000_000_000
TOKENS_OF_A_REQUEST = 2_000
"""1,600 in and 400 out (proposed): 80% and 20%, as in the cost examples of the requirements. Shorter requests mean more
of them, and so more rows."""
MODULES = ("datasets", "distill", "evaluation", "router", "serving", "traces", "training")
"""The ones that are not switched on by themselves yet."""


def main() -> None:
    """Fill, measure, and print."""
    arguments = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    arguments.add_argument("--part", type=float, default=1.0, help="of the full size")
    arguments.add_argument("--storage", required=True, help="the address of an S3 server")
    arguments.add_argument("--log", type=Path, help="keep the log of the server here")
    arguments.add_argument("--keep", type=Path, help="a folder: fill it, or measure again")
    arguments.add_argument(
        "--skip",
        nargs="*",
        choices=("change", "export"),
        default=(),
        help="the long steps: change a row of the large dataset, and export it",
    )
    given = arguments.parse_args()
    storage = Storage(
        given.storage,
        "made-up-files",
        os.environ["AWS_ACCESS_KEY_ID"],
        os.environ["AWS_SECRET_ACCESS_KEY"],
    )
    documents = max(1, round(DOCUMENTS * given.part))
    pairs = max(1, round(PAIRS * given.part))
    requests = max(1, round(TOKENS / TOKENS_OF_A_REQUEST * given.part))
    print(
        f"{documents:,} documents, {pairs:,} pairs and {requests:,} requests, on {os.cpu_count()} processor cores, "
        f"{platform.system()} {platform.machine()}",
        flush=True,
    )
    times = fill.Times()
    if given.keep is None or not (given.keep / "database").exists():
        with times.of("put the documents into the source"):
            fill.put_documents(storage, documents)
            fill.put_documents(storage, fill.SMALL_DOCUMENTS)
    with running(storage, MODULES, keep=given.keep) as server, server.client() as client:
        try:
            _measure(server, client, storage, times, (documents, pairs, requests), given.skip)
        finally:
            if given.log:
                shutil.copy(server.log, given.log)


def _measure(
    server: Running,
    client: httpx.Client,
    storage: Storage,
    times: fill.Times,
    sizes: tuple[int, int, int],
    skip: Sequence[str],
) -> None:
    documents, pairs, requests = sizes
    tables: list[tuple[str, list[lists.Took]]] = []
    small = fill.find(client, SMALL)
    if small is None:
        small = fill.project(client, times, storage, SMALL, fill.SMALL_DOCUMENTS, fill.SMALL_PAIRS)
        before = "The small project, before the large one was there"
        tables.append((before, lists.measure(client, small)))
    large = fill.find(client, LARGE)
    if large is None:
        with _beside(client, small) as beside:
            large = fill.project(client, times, storage, LARGE, documents, pairs)
        tables.append(("The small project, while the large one was read", beside))
    if fill.has_no_requests(server.database):
        with times.of("write the log and the ledger of a month, and add them up"):
            fill.requests(server, client, [large.project, small.project], requests)
        fill.tidy(server.database)
    print(f"\nDatabase: {_size(server.database) / 1e9:,.1f} GB", flush=True)
    now = [("The large project", lists.measure(client, large))]
    now.append(("The small project, beside the large one", lists.measure(client, small)))
    for name, found in now + tables:
        print(f"\n## {name}\n\n{lists.table(found)}", flush=True)
    with times.of("find a text of the last pair, until the end of the dataset"):
        rows = _find(client, large.version, f"question {pairs - 1}")
    if rows != 1:
        raise RuntimeError(f"the text of the last pair was found {rows} times")
    if "change" not in skip:
        with (
            _beside(client, small) as beside,
            times.of("change one row of the large dataset, until its checks are done"),
        ):
            fill.change_a_row(client, large.version)
        print(f"\n## The small project, while the large one was checked\n\n{lists.table(beside)}")
    if "export" not in skip:
        with _beside(client, small) as beside, times.of("export all pairs"):
            fill.done(
                client.post(f"/datasets/versions/{large.version}/exports", json={"format": "rows"})
            )
        print(f"\n## The small project, while the large one was exported\n\n{lists.table(beside)}")
    print(f"\nThe engine needed at most {server.most_memory() / 1e9:.1f} GB of memory.")
    print("\n## Slow questions to the database\n")
    report = fill.done(client.get("/core/storage/slow-queries"))
    for it in report["slow"][:15]:
        whole = ", ".join(f"{t['name']} ({int(t['rows']):,} rows)" for t in it["whole_tables"])
        print(
            f"- {it['times']} times, at most {it['longest_seconds']:.1f} s. Read as a whole: {whole or 'nothing'}. "
            f"`{it['statement'][:200]}`"
        )
    print(f"\nMissing indexes: {report['missing_indexes'] or 'none'}")
    print(f"\n{json.dumps(times.steps, indent=1)}")


def _find(client: httpx.Client, version: str, text: str) -> int:
    """What the screen does: a page of a search in a very large dataset can be empty, and go on."""
    found, cursor = 0, None
    while True:
        page = fill.done(
            client.get(
                f"/datasets/versions/{version}/rows",
                params={"text": text} | ({} if cursor is None else {"cursor": cursor}),
            )
        )
        found += len(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            return found


SMALL, LARGE = "Sample: small", "Sample: large"


@contextmanager
def _beside(client: httpx.Client, place: fill.Filled) -> Iterator[list[lists.Took]]:
    """Open the lists of a project again and again while something heavy runs."""
    found: list[lists.Took] = []
    rounds: list[list[lists.Took]] = []
    stop = threading.Event()

    def look() -> None:
        while not stop.is_set():
            rounds.append(lists.measure(client, place, times=1))
            stop.wait(5)

    thread = threading.Thread(target=look)
    thread.start()
    try:
        yield found
    finally:
        stop.set()
        thread.join()
        found += lists.together(rounds)


def _size(database: str) -> int:
    engine = sa.create_engine(database)
    with engine.connect() as connection:
        size = int(connection.scalar(sa.text("SELECT pg_database_size(current_database())")) or 0)
    engine.dispose()
    return size


if __name__ == "__main__":
    began = time.monotonic()
    main()
    print(f"\nAll of it took {(time.monotonic() - began) / 60:,.0f} minutes.")
