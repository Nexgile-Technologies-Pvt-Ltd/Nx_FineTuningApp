"""The form of each version: how many bits its weights have, and which server reads them (SRV-8).

With fewer bits a model answers some questions differently, and so does the same model in another
kind of file. So a version keeps the form in which it was loaded first. Its tests then measure
what its users get, on every computer and for as long as it lives. Another form is a build: a
version of its own, which has to pass its own tests (`builds.py`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select

from nx_engine.contracts.projects import Build, MeasuredSpeed
from nx_engine.contracts.registry import Version
from nx_engine.contracts.serving import Endpoint, Engine, Purpose
from nx_engine.modules.serving.conversion import Precision, Sessions
from nx_engine.modules.serving.models import FormRow

BITS = {Precision.FULL: 16, Precision.Q8: 8, Precision.Q4: 4}
_GGUF = {
    Precision.FULL: "GGUF",
    Precision.Q8: "GGUF Q8_0",
    Precision.Q4: "GGUF Q4_K_M",
}

BUILD_SERVER, BUILD_BITS = "build_server", "build_bits"
"""In the settings of a version that is a build. They say its form, also in another workspace."""


@dataclass(frozen=True, slots=True)
class Form:
    engine: Engine
    precision: Precision

    @property
    def bits(self) -> int:
        return BITS[self.precision]

    @property
    def method(self) -> str:
        """How the weights were made, as people who know the tools call it."""
        return _GGUF[self.precision] if self.engine is Engine.LLAMA_CPP else "Safetensors"

    @property
    def text(self) -> str:
        return f"weights with {self.bits} bits ({self.method})"

    @property
    def key(self) -> str:
        return f"{self.engine.value}-{self.bits}"


FORMS = (
    Form(Engine.VLLM, Precision.FULL),
    *(Form(Engine.LLAMA_CPP, precision) for precision in Precision),
)
"""The most exact first. vLLM reads weights with 16 bits only, see docs/decisions/E15.11.md."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Placed:
    """A version on a server that answers."""

    endpoint: Endpoint
    form: Form
    is_trial: bool
    """Loaded for a moment, to look at it."""
    is_other_form: bool
    """A trial in a form that this version does not have. It may become a build."""
    devices: tuple[str, ...]
    """In words. The one of the first server is first."""
    memory_bytes: int
    """For this version alone, although others can share its server."""
    made: Mapping[str, str]
    """The tool that made its files, and their SHA-256. Empty for the files as they were."""

    @property
    def files(self) -> str | None:
        """The SHA-256 of each file that the app has made for it."""
        return " ".join(made for name, made in self.made.items() if name != "tool") or None


def stated(settings: Mapping[str, object]) -> Form | None:
    """What a build says about itself."""
    wanted = (settings.get(BUILD_SERVER), settings.get(BUILD_BITS))
    return next((form for form in FORMS if (form.engine.value, form.bits) == wanted), None)


@dataclass(frozen=True, slots=True, kw_only=True)
class Known:
    """What is known about one version."""

    version_id: str
    line_id: str
    original_id: str
    form: Form
    tested_on: str | None
    tested_with: str | None
    memory_bytes: int | None
    speed: MeasuredSpeed | None


class Forms:
    def __init__(
        self, session: Sessions, read_session: Sessions, clock: Callable[[], datetime]
    ) -> None:
        self._session = session
        self._read_session = read_session
        self._clock = clock

    def of(self, version: Version) -> Form | None:
        """None for a version that was never loaded. Its first load decides."""
        known = self.known(version.id)
        return known.form if known else stated(version.settings)

    def known(self, version_id: str) -> Known | None:
        with self._read_session() as session:
            row = session.get(FormRow, version_id)
            return _known(row) if row else None

    def answers(self, placed: Placed) -> None:
        """A version gives answers now. The first time, this is its form from then on."""
        endpoint = placed.endpoint
        version_id, device = endpoint.model.version_id, placed.devices[0]
        if version_id is None or endpoint.line_id is None:
            return
        with self._session() as session:
            row = session.get(FormRow, version_id)
            if row is None:
                if placed.is_other_form:
                    return
                row = self._row(version_id, endpoint.line_id, placed.form)
                row.memory_bytes = placed.memory_bytes
                session.add(row)
            if placed.is_trial:
                return
            # A test uses the server of the chat when that runs already. Otherwise it starts one.
            if endpoint.purpose is Purpose.EVALUATION or (
                endpoint.purpose is Purpose.TEST_CHAT and row.tested_on is None
            ):
                row.tested_on, row.tested_with = device, placed.files

    def add_build(
        self,
        version: Version,
        original_id: str,
        form: Form,
        *,
        memory_bytes: int | None,
        speed: MeasuredSpeed | None,
    ) -> None:
        with self._session() as session:
            row = session.get(FormRow, version.id) or self._row(version.id, version.line_id, form)
            row.original_version_id = original_id
            row.memory_bytes = memory_bytes
            _keep_speed(row, speed)
            session.add(row)

    def measured(self, version_id: str, speed: MeasuredSpeed) -> None:
        with self._session() as session:
            if row := session.get(FormRow, version_id):
                _keep_speed(row, speed)

    def family(self, original_id: str) -> Sequence[Known]:
        """The builds of a version."""
        with self._read_session() as session:
            rows = session.scalars(
                select(FormRow).where(FormRow.original_version_id == original_id)
            )
            return [_known(row) for row in rows if row.version_id != original_id]

    def builds(self, line_id: str) -> Sequence[Build]:
        """For `projects`: every version with a build, and those builds."""
        with self._read_session() as session:
            rows = session.scalars(select(FormRow).where(FormRow.line_id == line_id)).all()
            found = {row.version_id: _known(row) for row in rows}
        made = [it for it in found.values() if it.original_id != it.version_id]
        originals = dict.fromkeys(it.original_id for it in made)
        # An original that never ran here has no row. Its weights have 16 bits, as trained.
        first = [_build(found[key]) if key in found else _as_trained(key) for key in originals]
        return [*first, *(_build(it) for it in made)]

    def _row(self, version_id: str, line_id: str, form: Form) -> FormRow:
        return FormRow(
            version_id=version_id,
            line_id=line_id,
            original_version_id=version_id,
            engine=form.engine.value,
            precision=form.precision.value,
            created_at=self._clock(),
        )


def _keep_speed(row: FormRow, speed: MeasuredSpeed | None) -> None:
    if speed is not None:
        row.tokens_per_second = speed.tokens_per_second
        row.speed_device = speed.device
        row.speed_at = speed.measured_at


def _known(row: FormRow) -> Known:
    speed = None
    if row.tokens_per_second is not None and row.speed_device and row.speed_at:
        speed = MeasuredSpeed(
            tokens_per_second=row.tokens_per_second,
            device=row.speed_device,
            measured_at=row.speed_at,
        )
    return Known(
        version_id=row.version_id,
        line_id=row.line_id,
        original_id=row.original_version_id,
        form=Form(Engine(row.engine), Precision(row.precision)),
        tested_on=row.tested_on,
        tested_with=row.tested_with,
        memory_bytes=row.memory_bytes,
        speed=speed,
    )


def _build(known: Known) -> Build:
    return Build(
        version_id=known.version_id,
        original_version_id=known.original_id,
        bits=known.form.bits,
        method=known.form.method,
        memory_bytes=known.memory_bytes,
        speed=known.speed,
    )


def _as_trained(version_id: str) -> Build:
    return Build(version_id=version_id, original_version_id=version_id, bits=16)
