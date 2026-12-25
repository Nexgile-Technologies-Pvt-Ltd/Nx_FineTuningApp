"""What the questions of traces mean, as numbers (TRC-7).

The embedding model runs on the computers of the company, so the texts stay there. The numbers are
kept, so that the same cases give the same themes the next time, and are deleted with their trace.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from itertools import batched

import numpy as np
from sqlalchemy import select

from nx_engine.contracts.llm import CallContext, CancelToken
from nx_engine.contracts.traces import TracesError
from nx_engine.modules.traces.grouping import Vectors
from nx_engine.modules.traces.models import TraceRow, VectorRow
from nx_engine.modules.traces.ports import Ports
from nx_engine.modules.traces.shape import from_row

DIMENSIONS = 256
"""The first ones say the most, see ``docs/decisions/E09.4.md``."""
_LONGEST = 1_000
"""Characters from the start of a question, and as many from its end. A question can come after
a whole document."""
_AT_ONCE = 64
_IDS_AT_ONCE = 500


class ModelChangedError(TracesError):
    code = "traces.embedding_model_changed"
    status = 409
    next_step = "Group the failures again."


class QuestionVectors:
    def __init__(self, ports: Ports) -> None:
        self._ports = ports

    def questions(self, trace_ids: Sequence[str]) -> dict[str, str]:
        """The last text of the user in each of them, without the middle of a long one. A trace
        that is gone, or has only pictures, is not there."""
        found = {}
        for ids in batched(trace_ids, _AT_ONCE):
            query = select(TraceRow.id, TraceRow.messages).where(TraceRow.id.in_(ids))
            with self._ports.read_session() as session:
                rows = session.execute(query).all()
            for trace_id, messages in rows:
                said = [it for it in map(from_row, messages) if it.role == "user"]
                text = said[-1].text.strip() if said else ""
                if len(text) > 2 * _LONGEST:
                    text = f"{text[:_LONGEST]}\n{text[-_LONGEST:]}"
                if text:
                    found[trace_id] = text
        return found

    def make(
        self,
        project_id: str,
        questions: dict[str, str],
        *,
        job_id: str | None,
        cancel: CancelToken,
        done: Callable[[int], None],
        same_as: str | None = None,
    ) -> str:
        """Makes those that are missing, and gives the model that all of them are from. Raises
        ModelChangedError when they have to be the same as earlier ones, and cannot be."""
        models = dict(self._models(list(questions)))
        [(model, _), *others] = Counter(models.values()).most_common() or [("", 0)]
        wanted = [it for it in questions if it not in models]
        if others and not wanted:
            wanted = [it for it in questions if models[it] != model]
        while wanted:
            done(len(questions) - len(wanted))
            for count, ids in enumerate(batched(wanted, _AT_ONCE)):
                result = self._ports.llm().embed(
                    [questions[it] for it in ids],
                    context=CallContext(project_id=project_id, job_id=job_id),
                    cancel=cancel,
                    local_only=True,
                )
                model = f"{result.model_id}@{result.model_version}"
                if same_as is not None and model != same_as:
                    raise ModelChangedError(
                        "The model that compares the questions is another one now."
                    )
                self._keep(project_id, ids, np.array(result.vectors, np.float32), model)
                models |= dict.fromkeys(ids, model)
                done(len(questions) - len(wanted) + count * _AT_ONCE + len(ids))
            # Vectors of two models cannot be compared.
            wanted = [it for it in questions if models[it] != model]
        return model

    def read(self, trace_ids: Sequence[str], model: str) -> dict[str, Vectors]:
        found = {}
        for ids in batched(trace_ids, _IDS_AT_ONCE):
            query = select(VectorRow.trace_id, VectorRow.numbers).where(
                VectorRow.trace_id.in_(ids), VectorRow.model == model
            )
            with self._ports.read_session() as session:
                for trace_id, numbers in session.execute(query):
                    found[trace_id] = np.frombuffer(numbers, "<f2").astype(np.float32)
        return found

    def _models(self, trace_ids: Sequence[str]) -> Iterator[tuple[str, str]]:
        for ids in batched(trace_ids, _IDS_AT_ONCE):
            query = select(VectorRow.trace_id, VectorRow.model).where(VectorRow.trace_id.in_(ids))
            with self._ports.read_session() as session:
                yield from ((trace_id, model) for trace_id, model in session.execute(query))

    def _keep(self, project_id: str, ids: Sequence[str], vectors: Vectors, model: str) -> None:
        first = vectors[:, :DIMENSIONS]
        length = np.maximum(np.linalg.norm(first, axis=1, keepdims=True), 1e-9)
        numbers = (first / length).astype("<f2")
        with self._ports.session() as session:
            # A trace can be deleted while the model works on it.
            query = select(TraceRow.id).where(TraceRow.id.in_(ids)).with_for_update()
            here = set(session.scalars(query))
            for place, trace_id in enumerate(ids):
                if trace_id in here:
                    session.merge(
                        VectorRow(
                            trace_id=trace_id,
                            project_id=project_id,
                            model=model,
                            numbers=numbers[place].tobytes(),
                        )
                    )
