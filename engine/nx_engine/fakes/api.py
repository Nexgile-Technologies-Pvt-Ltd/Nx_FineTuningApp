"""Stand-in for `api`. It keeps made-up keys in memory, and no script can call it."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from nx_engine.contracts.api import (
    DEFAULT_PORT,
    Access,
    AccessState,
    ApiKey,
    KeyKind,
    KeyNotFoundError,
    NewApiKey,
    check_new_key,
)
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now


class FakeApi:
    """Says that it is on, and listens nowhere."""

    def __init__(self) -> None:
        self._on, self._port = False, DEFAULT_PORT
        self._keys: dict[str, ApiKey] = {}

    def access(self) -> Access:
        return Access(
            on=self._on,
            state=AccessState.RUNNING if self._on else AccessState.OFF,
            port=self._port,
            address=f"http://127.0.0.1:{self._port}",
            reason="This is a stand-in, so no script gets an answer.",
        )

    def change_access(self, *, on: bool, port: int) -> Access:
        self._on, self._port = on, port
        return self.access()

    def list_keys(self) -> Sequence[ApiKey]:
        return sorted(self._keys.values(), key=lambda key: key.id, reverse=True)

    def make_key(self, name: str, ends_at: datetime, kind: KeyKind = KeyKind.SCRIPT) -> NewApiKey:
        now = utc_now()
        name = check_new_key(name, ends_at, now)
        info = ApiKey(
            id=new_id(), name=name, kind=kind, ending="MADE", created_at=now, ends_at=ends_at
        )
        self._keys[info.id] = info
        return NewApiKey(key=f"sample-key-{len(self._keys)}-MADE", info=info)

    def take_back_key(self, key_id: str) -> ApiKey:
        key = self._keys.get(key_id)
        if key is None:
            raise KeyNotFoundError
        if key.taken_back_at is None:
            key = self._keys[key_id] = key.model_copy(update={"taken_back_at": utc_now()})
        return key
