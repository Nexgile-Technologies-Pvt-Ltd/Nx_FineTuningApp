"""The real ``traces`` module: the contract for others, and the calls of its screens."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from nx_engine.contracts.traces import (
    DEFAULT_LIMIT,
    AgentTrace,
    CaptureRule,
    CaseSide,
    Delivery,
    TraceCounts,
    TraceFilter,
    TraceGrade,
    TracePage,
)
from nx_engine.modules.traces.better import Better
from nx_engine.modules.traces.capture import AgentCapture, Capture, CaptureChoice
from nx_engine.modules.traces.cases import Cases
from nx_engine.modules.traces.digests import Digests
from nx_engine.modules.traces.doubts import Doubts
from nx_engine.modules.traces.failures import Failures
from nx_engine.modules.traces.feedback import Feedback
from nx_engine.modules.traces.filters import Views
from nx_engine.modules.traces.following import Following
from nx_engine.modules.traces.forgetting import Forgetting
from nx_engine.modules.traces.imports.work import Imports
from nx_engine.modules.traces.models import TraceRow
from nx_engine.modules.traces.names import Names
from nx_engine.modules.traces.ports import JOB_FOLLOW_UP, JOB_GROUP, JOB_REWRITE, Ports
from nx_engine.modules.traces.project import TraceKeeper, TracesOfAProject
from nx_engine.modules.traces.reading import Reading
from nx_engine.modules.traces.rewriting import Rewriting
from nx_engine.modules.traces.samples import Samples
from nx_engine.modules.traces.taking import Taker
from nx_engine.modules.traces.themes import Themes
from nx_engine.modules.traces.theming import Theming
from nx_engine.modules.traces.to_dataset import ToDataset
from nx_engine.modules.traces.vectors import QuestionVectors
from nx_engine.modules.traces.work import Followed


class TracesService:
    def __init__(self, ports: Ports) -> None:
        self._security = ports.security
        digests = Digests(ports.security)
        self.capture = Capture(ports)
        self.forgetting = Forgetting(ports)
        self.reading = Reading(ports)
        self.cases = Cases(ports)
        self.samples = Samples(ports, self.cases)
        self.views = Views(ports)
        self.better = Better(ports)
        self.to_dataset = ToDataset(ports, self.cases)
        self.rewriting = Rewriting(ports, self.reading, self.better)
        self.feedback = Feedback(ports, digests, self.better)
        self.failures = Failures(ports, self.reading)
        self.doubts = Doubts(ports, self.failures)
        vectors = QuestionVectors(ports)
        self.theming = Theming(ports, self.failures, vectors)
        self.themes = Themes(ports, self.failures, vectors)
        self.following = Following(ports, self.failures, vectors, self.theming)
        self.names = Names(ports, self.capture)
        self._taker = Taker(ports, self.capture, digests, self.forgetting)
        self.imports = Imports(ports, self.capture, digests)
        self.of_a_project = TracesOfAProject(self.reading, self.forgetting, self.imports)
        self.keeper = TraceKeeper(self.forgetting)

    # The contract

    def capture_rules(self) -> Mapping[str, CaptureRule]:
        return self.capture.rules()

    def take(self, delivery: Delivery) -> None:
        self._taker.take(delivery)

    def why_none(self, project_id: str) -> str | None:
        return self.capture.why_none(project_id)

    def list_traces(
        self,
        where: TraceFilter | None = None,
        *,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> TracePage:
        return self.reading.page(where, cursor=cursor, limit=limit)

    def get_trace(self, trace_id: str) -> AgentTrace:
        return self.reading.one(trace_id)

    def counts(self, where: TraceFilter | None = None) -> TraceCounts:
        return self.reading.counts(where)

    def use_for(self, trace_ids: Sequence[str], side: CaseSide, *, used_by: str) -> None:
        self.cases.use_for(trace_ids, side, used_by=used_by)

    def sides_like(
        self, project_id: str, conversations: Sequence[Sequence[str]]
    ) -> Mapping[int, frozenset[CaseSide]]:
        return self.cases.sides_like(project_id, conversations)

    def note_grade(self, trace_id: str, grade: TraceGrade) -> None:
        self.doubts.note_grade(trace_id, grade)

    # The screens

    @property
    def works(self) -> Mapping[str, Followed]:
        """What each kind of job follows."""
        return {
            JOB_REWRITE: self.rewriting,
            JOB_GROUP: self.theming,
            JOB_FOLLOW_UP: self.following,
        }

    def agents(self, project_id: str | None = None) -> Sequence[AgentCapture]:
        return self.capture.agents(project_id)

    def change_capture(self, agent_id: str, choice: CaptureChoice) -> None:
        self.capture.change(agent_id, choice)

    def open_trace(
        self, trace_id: str
    ) -> tuple[AgentTrace, TraceRow, list[tuple[str, datetime, str]]]:
        """A person reads it, so the activity log says so. With the conversation around it."""
        row = self.reading.row(trace_id)
        self._security.audit.record_read("trace", trace_id, project_id=row.project_id)
        trace = self.reading.with_side(row)
        return trace, row, self.reading.conversation(row.conversation_id)

    def delete_trace(self, trace_id: str) -> None:
        self.forgetting.delete_one(trace_id)


def create() -> TracesService:
    """The registry calls it once, when another part asks for the contract."""
    from nx_engine.modules.traces.wiring import connect

    return connect()


def start() -> None:
    from nx_engine.modules.traces.wiring import begin

    begin()


def stop() -> None:
    from nx_engine.modules.traces.wiring import disconnect

    disconnect()


# The jobs of a module have to be known as soon as its service is imported.
from nx_engine.modules.traces import tasks  # noqa: E402, F401
