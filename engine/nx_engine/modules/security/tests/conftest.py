from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from nx_engine.modules.security.models import Base, Sessions


def sessions_for(path: Path) -> Sessions:
    """What `core.db.session` gives: it commits at the end, and rolls back on an error."""
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)

    @contextmanager
    def sessions() -> Iterator[Session]:
        with Session(engine, expire_on_commit=False) as session, session.begin():
            yield session

    return sessions


@pytest.fixture
def sessions(tmp_path: Path) -> Sessions:
    return sessions_for(tmp_path / "workspace.db")
