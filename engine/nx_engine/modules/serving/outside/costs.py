"""What the copies at other places cost, for the ledger.

An endpoint of Amazon SageMaker and a model server in a cluster cost money for every hour, whether
somebody asks them or not, and also while this app is closed. Amazon Bedrock counts in windows of
five minutes that begin with a question.
https://docs.aws.amazon.com/bedrock/latest/userguide/import-model-calculate-cost.html
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta

from nx_engine.contracts.cost import (
    MAX_GPU_TIME,
    CostSource,
    GpuLineUse,
    GpuTime,
    SourceKind,
)
from nx_engine.modules.serving.models import OutsideRow

log = logging.getLogger(__name__)

WINDOW = timedelta(minutes=5)

type Write = Callable[[GpuTime], object]


def hours(row: OutsideRow, until: datetime, write: Write) -> datetime | None:
    """Everything since the last time. Returns until when the ledger has it now."""
    since = row.counted_until
    while since is not None and (seconds := int((until - since).total_seconds())) > 0:
        seconds = min(seconds, MAX_GPU_TIME)
        write(piece(row, since, seconds))
        since += timedelta(seconds=seconds)
    return since


def piece(row: OutsideRow, since: datetime, seconds: int) -> GpuTime:
    return GpuTime(
        key=f"outside:{row.id}:{since:%Y%m%dT%H%M%S}",
        started_at=since,
        seconds=seconds,
        busy_seconds=None,
        gpu=row.gpu,
        gpu_count=row.units,
        path=row.price_path,
        lines=(GpuLineUse(row.line_id, 0),),
        source=CostSource(SourceKind.JOB, row.id),
    )


class Windows:
    """The windows of Amazon Bedrock. A new one begins with the first question after the last."""

    def __init__(self, clock: Callable[[], datetime], write: Write) -> None:
        self._clock = clock
        self._write = write
        self._until: dict[str, datetime] = {}
        self._lock = threading.Lock()

    def asked(self, row: OutsideRow) -> None:
        now = self._clock()
        with self._lock:
            if now < self._until.get(row.id, now):
                return
            self._until[row.id] = now + WINDOW
        try:
            self._write(piece(row, now, int(WINDOW.total_seconds())))
        except Exception:
            log.exception("The cost of a question at another place is not in the ledger.")
