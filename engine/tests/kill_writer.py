"""Opens a workspace and saves 1,000 pairs of rows, one block each. `test_kill.py` stops it at a random moment."""

import sys
from pathlib import Path

import sqlalchemy as sa
from nx_engine.core import workspace
from nx_engine.core.modules import all_modules

INSERT = sa.text(
    "INSERT INTO hello_greetings (id, name, message, created_at) "
    "VALUES (:id, 'x', :text, '2026-01-01 00:00:00')"
)


def main(folder: Path) -> None:
    hello = [module for module in all_modules() if module.name == "hello"]
    opened = workspace.open_workspace(folder, hello)
    with opened.database.read_session() as session:
        pairs = (session.scalar(sa.text("SELECT count(*) FROM hello_greetings")) or 0) // 2
    print(pairs, flush=True)
    for number in range(pairs, pairs + 1000):
        with opened.database.session() as session:
            # After a crash there have to be both or none.
            session.execute(INSERT, {"id": f"{number:08d}-a", "text": "x" * (number * 37 % 3000)})
            session.execute(INSERT, {"id": f"{number:08d}-b", "text": ""})
        print(number + 1, flush=True)
    opened.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
