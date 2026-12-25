"""Work out, save and compare the estimates of a model line."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime

from sqlalchemy import select

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute
from nx_engine.contracts.datasets import Datasets, DatasetsError, VersionState
from nx_engine.contracts.fit import FitError
from nx_engine.contracts.pricing import PriceRecord, Pricing
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Actor, Audit
from nx_engine.core import db

from ..models import EstimateRow, UsageImportRow
from ..usage.service import UsageImportState, UsageService
from .calculate import Calculator
from .inputs import FitEstimateInputs
from .proposal import Proposal, propose
from .result import FitEstimate, FitEstimateResult, FitPrice


class EstimateService:
    def __init__(
        self,
        *,
        pricing: Pricing,
        projects: Projects,
        datasets: Datasets,
        compute: Compute,
        catalogue: Catalogue,
        audit: Audit,
        usage: UsageService,
        now: Callable[[], datetime],
        new_id: Callable[[], str],
    ) -> None:
        self._pricing = pricing
        self._projects = projects
        self._datasets = datasets
        self._audit = audit
        self._usage = usage
        self._now = now
        self._new_id = new_id
        self.calculator = Calculator(pricing, compute, catalogue, datasets)

    def propose(self, line_id: str, task: str | None = None) -> Proposal:
        """The first values, from the imported token use, the price book and the dataset."""
        line = self._projects.get_line(line_id)
        with db.read_session() as session:
            return propose(
                session,
                line,
                task,
                lambda model, day: self._usage.price_of(line.project_id, model, day),
                self._pricing,
                self._datasets,
                self._now(),
            )

    def preview(self, line_id: str, inputs: FitEstimateInputs) -> FitEstimate:
        """Work it out and save nothing."""
        line = self._projects.get_line(line_id)
        now = self._now()
        return FitEstimate(
            id=None,
            line_id=line_id,
            project_id=line.project_id,
            created_at=now,
            inputs=inputs,
            result=self.calculator(inputs, now),
            changed_since=[],
        )

    def save(self, line_id: str, inputs: FitEstimateInputs) -> FitEstimate:
        """Work it out and keep it. From now on it decides whether a run may start."""
        self._projects.require_writable(line_id)
        estimate = self.work_out(line_id, inputs)
        self.keep(estimate)
        return self.get(estimate.id or "")

    def work_out(self, line_id: str, inputs: FitEstimateInputs) -> FitEstimate:
        """An estimate that is ready to be kept, and that nobody has seen yet."""
        return self.preview(line_id, inputs).model_copy(update={"id": self._new_id()})

    def keep(self, estimate: FitEstimate, actor: Actor | None = None) -> None:
        inputs, result = estimate.inputs, estimate.result
        with db.session() as session:
            session.add(
                EstimateRow(
                    id=estimate.id,
                    project_id=estimate.project_id,
                    line_id=estimate.line_id,
                    created_at=estimate.created_at,
                    outcome=result.outcome,
                    inputs=inputs.model_dump(mode="json"),
                    result=result.model_dump(mode="json"),
                )
            )
            self._audit.record(
                "fit.estimate_saved",
                "fit_estimate",
                estimate.id or "",
                {
                    "line_id": estimate.line_id,
                    "outcome": result.outcome.value,
                    "volume": inputs.volume,
                    "replaces": inputs.replaces.model if inputs.replaces else None,
                },
                project_id=estimate.project_id,
                actor=actor,
                session=session,
            )

    def get(self, estimate_id: str) -> FitEstimate:
        with db.read_session() as session:
            row = session.get(EstimateRow, estimate_id)
        if row is None:
            raise FitError(
                "estimate_not_found",
                "This estimate does not exist.",
                "Open the fit check of the model line and choose an estimate there.",
                status=404,
            )
        return self._read(row)

    def latest(self, line_id: str) -> FitEstimate | None:
        found, _ = self.page(line_id, None, 1)
        return found[0] if found else None

    def page(
        self, line_id: str, before: str | None, limit: int
    ) -> tuple[Sequence[FitEstimate], str | None]:
        """The estimates of a line, the newest first, and where the next part begins."""
        query = select(EstimateRow).where(EstimateRow.line_id == line_id)
        if before is not None:
            query = query.where(EstimateRow.id < before)
        with db.read_session() as session:
            rows = session.scalars(query.order_by(EstimateRow.id.desc()).limit(limit + 1)).all()
        more = rows[limit - 1].id if len(rows) > limit else None
        return [self._read(row) for row in rows[:limit]], more

    def _read(self, row: EstimateRow) -> FitEstimate:
        inputs = FitEstimateInputs.model_validate(row.inputs)
        result = FitEstimateResult.model_validate(row.result)
        return FitEstimate(
            id=row.id,
            line_id=row.line_id,
            project_id=row.project_id,
            created_at=row.created_at,
            inputs=inputs,
            result=result,
            changed_since=self._changed_since(row, inputs, result),
        )

    # out of date

    def _changed_since(
        self, row: EstimateRow, inputs: FitEstimateInputs, result: FitEstimateResult
    ) -> list[str]:
        """What is different today. The saved numbers stay as they are."""
        changes = [
            *self._changed_data(row, inputs, result),
            *self._changed_prices(inputs, result),
        ]
        if inputs.task is not None:
            newer = (
                select(UsageImportRow.file_name)
                .where(
                    UsageImportRow.project_id == row.project_id,
                    UsageImportRow.state == UsageImportState.DONE,
                    UsageImportRow.finished_at > row.created_at,
                )
                .order_by(UsageImportRow.finished_at.desc())
                .limit(1)
            )
            with db.read_session() as session:
                name = session.scalar(newer)
            if name is not None:
                changes.append(f"Newer token use was imported from {name}.")
        return changes

    def _changed_data(
        self, row: EstimateRow, inputs: FitEstimateInputs, result: FitEstimateResult
    ) -> list[str]:
        if inputs.dataset_version_id is None:
            return []
        try:
            used = self._datasets.get_version(inputs.dataset_version_id)
        except DatasetsError:
            return ["The dataset of this estimate was deleted."]
        rows = result.dataset_rows or 0
        if used.row_count != rows:
            return [f"The dataset had {rows:,} rows, and it has {used.row_count:,} now."]
        newer = [
            version
            for version in self._datasets.list_versions(line_id=row.line_id)
            if version.dataset_id == used.dataset_id
            and version.number > used.number
            and (version.state is VersionState.FROZEN or version.row_count > rows)
        ]
        if not newer:
            return []
        latest = max(newer, key=lambda version: version.number)
        return [
            f"The dataset {latest.dataset_name} has a newer version {latest.number} with "
            f"{latest.row_count:,} rows. This estimate used {rows:,}."
        ]

    def _changed_prices(self, inputs: FitEstimateInputs, result: FitEstimateResult) -> list[str]:
        now = self._now()
        changes = []
        chosen = inputs.serving
        if inputs.replaces is not None:
            token = self._pricing.price(inputs.replaces.model, inputs.replaces.path, now)
            changes += _other_price(result.replaced_price, token.price)
        if chosen.own_hourly is None and chosen.gpu is not None and chosen.path is not None:
            gpu = self._pricing.gpu_price(chosen.gpu, chosen.path, now, result.currency)
            changes += _other_price(result.gpu_price, gpu.price)
        return changes


def _other_price(used: FitPrice | None, today: PriceRecord | None) -> list[str]:
    if used is None:
        return ["A price that was missing is in the price book now."] if today else []
    what = used.text.split(",")[0]
    if today is None:
        return [f"The price of {what} no longer counts."]
    return [] if used.price_id == today.id else [f"The price of {what} changed."]
