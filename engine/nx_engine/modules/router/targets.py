"""The models that can answer: tuned versions from `serving`, and models outside of it."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from nx_gateway import settings as gateway
from nx_gateway.decide import price_at
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts import catalogue
from nx_engine.contracts.cost import THIS_COMPUTER
from nx_engine.contracts.pricing import PathKind, PricingError, PurchasePath, TokenPrice
from nx_engine.contracts.router import (
    LOCAL_REGION,
    ModelKind,
    RouterNotFoundError,
    Target,
    TargetNotAllowedError,
    TargetSpec,
)
from nx_engine.contracts.security import (
    EgressPurpose,
    EgressRefusedError,
    SecretNeedsEntryError,
    SecretNotFoundError,
    SecurityError,
)
from nx_engine.contracts.serving import Endpoint, EndpointState, OutsideCopy, Purpose
from nx_engine.core.ids import new_id
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.modules.router.elsewhere import COPY, copies, region_of
from nx_engine.modules.router.models import TargetRow
from nx_engine.modules.router.own_gpus import (
    THIS_COMPUTERS_GPUS,
    OwnGpuPrice,
    OwnGpus,
    is_own_gpu,
)
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.policy_checks import STARTING
from nx_engine.modules.router.profiles import Profiles

log = logging.getLogger(__name__)

LINE = "line:"
"""``line:<ID>`` names the version of this model line that is live now. So a switch or a
rollback in `serving` moves the traffic, and no policy and no agent has to change."""

VERSION = "version:"
"""``version:<ID>`` names one version, live or not. Only a move in steps uses it."""

#: The version loads, so a move waits for it. Any other refusal is a problem.
NOT_RUNNING = "router.not_running"

#: How long an answer about a licence, an address or a key counts (proposed). A change on
#: the screen asks again at once.
CHECKED_SECONDS = 60.0

#: What runs on this computer or in this network has these names.
_THIS_COMPUTER = ("127.0.0.1", "localhost", "::1")

#: Why a model may not be used, and what to know about the terms of one that may.
type Terms = tuple[gateway.Refusal | None, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class Resolved:
    """A model as the gateway gets it, and the key of its service."""

    target: gateway.Target
    secret: SecretStr | None = None


class Targets:
    def __init__(self, parts: Parts) -> None:
        self._parts = parts
        self._checked: dict[tuple[str, str], tuple[float, Any]] = {}
        self.gpus = OwnGpus(parts)
        self.profiles = Profiles(parts)

    def forget_checks(self) -> None:
        self._checked.clear()

    # Models that serving does not run

    def register(self, spec: TargetSpec, target_id: str | None = None) -> Target:
        spec = checked_spec(spec)
        self._check_kind(spec)
        now = self._parts.clock()
        with self._parts.session() as session:
            if target_id is None:
                row = TargetRow(id=new_id(), created_at=now, updated_at=now, **asdict(spec))
                session.add(row)
                action = "router.model_added"
            else:
                row = self._row(session, target_id)
                for name, value in asdict(spec).items():
                    setattr(row, name, value)
                row.updated_at = now
                action = "router.model_changed"
            self._record(session, action, row)
        self.forget_checks()
        return self._outside_target(row)

    def _check_kind(self, spec: TargetSpec) -> None:
        """The licence gate would refuse each request to it, and nobody would see that before the
        first failure of the others."""
        if spec.kind is not ModelKind.OPEN:
            return
        try:
            entry = self._parts.catalogue.get_model(spec.model_id)
        except (catalogue.CatalogueError, ModuleNotAvailableError):
            return  # The gate says what is wrong, and the list of models shows it.
        if entry.kind is catalogue.ModelKind.HOSTED:
            raise TargetNotAllowedError(
                f"“{entry.name}” runs only at its provider, so it is not a general open model.",
                next_step="Choose “Frontier” as the kind of model.",
            )

    def remove(self, target_id: str) -> None:
        with self._parts.session() as session:
            row = self._row(session, target_id)
            row.removed_at = self._parts.clock()
            self._record(session, "router.model_removed", row)

    def set_secret_name(self, target_id: str, name: str | None) -> None:
        with self._parts.session() as session:
            row = self._row(session, target_id)
            row.secret_name = name
            row.updated_at = self._parts.clock()
            self._record(session, "router.model_key_changed", row)
        self.forget_checks()

    def row(self, target_id: str) -> TargetRow | None:
        with self._parts.read_session() as session:
            row = session.get(TargetRow, target_id)
        return row if row is not None and row.removed_at is None else None

    def with_removed(self, target_id: str) -> TargetRow | None:
        """Also a model that nobody can choose any more, for what it did in the past."""
        with self._parts.read_session() as session:
            return session.get(TargetRow, target_id)

    def secret_name(self, target_id: str | None) -> str | None:
        row = self.row(target_id) if target_id is not None else None
        return row.secret_name if row is not None else None

    def rows(self) -> Sequence[TargetRow]:
        with self._parts.read_session() as session:
            return session.scalars(
                select(TargetRow).where(TargetRow.removed_at.is_(None)).order_by(TargetRow.id)
            ).all()

    def _row(self, session: Session, target_id: str) -> TargetRow:
        row = session.get(TargetRow, target_id)
        if row is None or row.removed_at is not None:
            raise RouterNotFoundError(f"There is no model with the ID {target_id}.")
        return row

    def _record(self, session: Session, action: str, row: TargetRow) -> None:
        details = {
            "model_name": row.name,
            "model_kind": row.kind,
            "model_id": row.model_id,
            "host": urlsplit(row.base_url).hostname,
            "region": row.region,
            "price_path": row.price_path,
        }
        self._parts.security.audit.record(action, "model", row.id, details, session=session)

    # All models, for the contract and the screens

    def every(self, line_id: str | None = None) -> list[Target]:
        tuned = [
            self._tuned_target(endpoint)
            for endpoint in self._production_endpoints()
            if line_id in (None, endpoint.line_id)
        ]
        tuned += [
            _as_target(self._copy(name, copy).target, copy.price_path)
            for name, copy in copies(self._parts, line_id).items()
        ]
        if line_id is not None:
            return tuned
        return [self._outside_target(row) for row in self.rows()] + tuned

    def get(self, target_id: str) -> Target:
        for target in self.every():
            if target.id == target_id:
                return target
        raise RouterNotFoundError(f"There is no model with the ID {target_id}.")

    def _production_endpoints(self) -> list[Endpoint]:
        """One for each version. Test chats and evaluations never get traffic."""
        found: dict[str, Endpoint] = {}
        try:
            endpoints = [r.endpoint for r in self._parts.serving.routes()]
            endpoints += self._parts.serving.endpoints()
        except ModuleNotAvailableError:
            return []  # This version of the app starts no model servers.
        for endpoint in endpoints:
            version_id = endpoint.model.version_id
            if version_id is not None and endpoint.purpose is Purpose.PRODUCTION:
                found.setdefault(version_id, endpoint)
        return list(found.values())

    def _tuned_target(self, endpoint: Endpoint) -> Target:
        return _as_target(self._tuned(endpoint).target, price_path=None)

    def _outside_target(self, row: TargetRow) -> Target:
        return _as_target(self._outside(row).target, row.price_path)

    # For the gateway

    def resolve(self, model: str) -> Resolved:
        """The model behind a name in a policy or an agent. It never raises: when a check
        cannot run, the model comes with a refusal."""
        if model.startswith(LINE):
            return self._live_version(model.removeprefix(LINE))
        if model.startswith(VERSION):
            return self.version(model.removeprefix(VERSION))
        if model.startswith(COPY):
            return self._copy_named(model)
        with self._parts.read_session() as session:
            row = session.get(TargetRow, model)
        if row is None or row.removed_at is not None:
            name = row.name if row is not None else model
            return _absent(model, name, "router.model_removed", "This model was removed.")
        return self._outside(row)

    def require(self, model: str) -> None:
        """Raises when there is no such model or model line. It may be stopped."""
        if model.startswith(LINE):
            self._parts.projects.get_line(model.removeprefix(LINE))
        elif model.startswith(COPY):
            if not self.has_copy(model):
                raise RouterNotFoundError("This copy of a version is not there any more.")
        else:
            with self._parts.read_session() as session:
                self._row(session, model)

    def version(self, version_id: str) -> Resolved:
        """One tuned version, live or not."""
        if (endpoint := self.endpoint_of(version_id)) is not None:
            return self._tuned(endpoint)
        name, line_id, _ = self._version_name(version_id)
        return _absent(
            version_id,
            name,
            NOT_RUNNING,
            "This version is not running.",
            kind=ModelKind.TUNED,
            line_id=line_id,
            version_id=version_id,
        )

    def endpoint_of(self, version_id: str) -> Endpoint | None:
        """The model server that answers real users with this version."""
        return next(
            (e for e in self._production_endpoints() if e.model.version_id == version_id), None
        )

    def _live_version(self, line_id: str) -> Resolved:
        reason = "No version of this model line is running."
        try:
            route = self._parts.serving.route(line_id)
        except Exception:
            log.exception("The live version of a model line is not known")
            route, reason = None, "The app could not ask which version of this model line runs."
        if route is not None:
            return self._tuned(route.endpoint)
        return _absent(
            f"{LINE}{line_id}",
            self.line_name(line_id),
            NOT_RUNNING,
            reason,
            kind=ModelKind.TUNED,
            line_id=line_id,
        )

    def _tuned(self, endpoint: Endpoint) -> Resolved:
        version_id = endpoint.model.version_id
        assert version_id is not None
        name, line_id, model_id = self._version_name(version_id)
        line_id = endpoint.line_id or line_id
        secret = f"serving/{endpoint.id}"
        is_here = _region_of(endpoint.base_url) == LOCAL_REGION
        own = self._own_gpu_prices(THIS_COMPUTERS_GPUS, THIS_COMPUTER) if is_here else None
        target = gateway.Target(
            id=version_id,
            name=name,
            kind=gateway.ModelKind.TUNED,
            base_url=endpoint.base_url,
            upstream_model=endpoint.model_name,
            model_id=model_id,
            line_id=line_id,
            version_id=version_id,
            endpoint_id=endpoint.id,
            region=LOCAL_REGION if is_here else None,
            is_free=is_here and own is None,
            paid_by_the_hour=is_here and own is not None,
            prices=own or (),
            refusal=self._no_release(version_id) or _not_ready(endpoint),
            secret=secret,
            context_tokens=endpoint.context_tokens,
            familiar=self.profiles.of(version_id),
        )
        return Resolved(target, SecretStr(endpoint.api_key))

    def has_copy(self, name: str) -> bool:
        return name in copies(self._parts)

    def _copy_named(self, name: str) -> Resolved:
        try:
            copy = copies(self._parts).get(name)
        except Exception:
            log.exception("The copies of versions at other places are not known")
            code, reason = NOT_RUNNING, "The app could not ask whether this copy is there."
        else:
            if copy is not None:
                return self._copy(name, copy)
            code, reason = "router.model_removed", "This copy of a version was removed."
        return _absent(name, "A copy at another place", code, reason, kind=ModelKind.TUNED)

    def _copy(self, name: str, copy: OutsideCopy) -> Resolved:
        """It answers like our own model servers, and `serving` checks and guards it. But it is
        not on this computer."""
        endpoint, version_id = copy.endpoint, copy.endpoint.model.version_id
        assert version_id is not None
        version, line_id, model_id = self._version_name(version_id)
        secret = f"serving/{endpoint.id}"
        target = gateway.Target(
            id=name,
            name=f"{version} at “{copy.place_name}”",
            kind=gateway.ModelKind.TUNED,
            base_url=endpoint.base_url,
            upstream_model=endpoint.model_name,
            model_id=model_id,
            line_id=endpoint.line_id or line_id,
            version_id=version_id,
            endpoint_id=endpoint.id,
            region=region_of(copy),
            paid_by_the_hour=True,
            prices=self._own_gpu_prices(name, copy.price_path) or (),
            refusal=self._no_release(version_id) or _not_ready(endpoint),
            secret=secret,
            context_tokens=endpoint.context_tokens,
            familiar=self.profiles.of(version_id),
        )
        return Resolved(target, SecretStr(endpoint.api_key))

    def _version_name(self, version_id: str) -> tuple[str, str | None, str | None]:
        def look_up() -> tuple[str, str | None, str | None]:
            try:
                version = self._parts.registry.get(version_id)
            except Exception:
                return f"Version {version_id[:8]}", None, None
            name = f"{self.line_name(version.line_id)} {version.name}"
            return name, version.line_id, version.base.model_id

        found: tuple[str, str | None, str | None] = self.ask("name", version_id, look_up)
        return found

    def display_name(self, model: str) -> str:
        """The name of a model line or a model, also of one that was removed."""
        if model.startswith(LINE):
            return self.line_name(model.removeprefix(LINE))
        if model.startswith(COPY):
            return self._copy_named(model).target.name
        with self._parts.read_session() as session:
            row = session.get(TargetRow, model)
        return row.name if row is not None else model

    def line_name(self, line_id: str) -> str:
        try:
            return self._parts.projects.get_line(line_id).name
        except Exception:
            return f"Model line {line_id[:8]}"

    def _no_release(self, version_id: str) -> gateway.Refusal | None:
        """Asked each time, so that a version that loses its release gets no more traffic."""
        try:
            check = self._parts.registry.can_serve(version_id)
        except Exception as error:
            log.warning("The release of a version is not known: %s", type(error).__name__)
            return gateway.Refusal(
                code="router.release_not_known",
                reason="The app could not check whether this version is released.",
            )
        if check.allowed:
            return None
        return gateway.Refusal(
            code="router.not_released",
            reason=" ".join(check.reasons) or "This version is not released.",
        )

    def _outside(self, row: TargetRow) -> Resolved:
        refusal, _ = self._terms(row)
        refusal = refusal or self.ask("address", row.id, lambda: self._address(row))
        secret: SecretStr | None = None
        if row.secret_name is not None:
            found = self.ask("key", row.secret_name, lambda: self._secret(row.secret_name or ""))
            if isinstance(found, gateway.Refusal):
                refusal = refusal or found
            else:
                secret = found
        is_free = False
        if is_own_gpu(row.price_path):
            is_here = row.price_path == THIS_COMPUTER
            plan_id = THIS_COMPUTERS_GPUS if is_here else row.id
            own = self._own_gpu_prices(plan_id, row.price_path or "")
            is_free, prices = is_here and own is None, own or ()
        else:
            prices = self.ask("price", row.id, lambda: self._prices(row))
        target = gateway.Target(
            id=row.id,
            name=row.name,
            kind=gateway.ModelKind(row.kind),
            base_url=row.base_url,
            upstream_model=row.upstream_model,
            model_id=row.model_id,
            region=row.region,
            refusal=refusal,
            prices=prices,
            is_free=is_free,
            paid_by_the_hour=is_own_gpu(row.price_path) and not is_free,
            secret=row.secret_name,
            context_tokens=self.ask("context", row.model_id, lambda: self._context(row.model_id)),
        )
        return Resolved(target, secret)

    # Checks

    def ask(self, kind: str, name: str, check: Callable[[], Any]) -> Any:
        """The answer from up to a minute ago, or a new one."""
        now = time.monotonic()
        known = self._checked.get((kind, name))
        if known is None or known[0] < now:
            known = (now + CHECKED_SECONDS, check())
            self._checked[kind, name] = known
        return known[1]

    def warnings(self, target_id: str) -> tuple[str, ...]:
        """What a person should know about the terms of a model that may be used, for example
        that a newer list changed them and nobody has decided yet (CAT-6)."""
        row = self.row(target_id)
        return () if row is None else self._terms(row)[1]

    def _terms(self, row: TargetRow) -> Terms:
        found: Terms = self.ask("licence", row.id, lambda: self._licence(row))
        return found

    def _licence(self, row: TargetRow) -> Terms:
        """An open model is served, so it needs that right. The answers of a frontier model
        are only passed on. When somebody wants to train on them, that check comes there."""
        purpose = (
            catalogue.Purpose.JUDGE_REPORTING
            if row.kind == ModelKind.FRONTIER
            else catalogue.Purpose.BASE
        )
        try:
            # A model that was here before its terms changed goes on, and a new one does not.
            decision = self._parts.catalogue.licence_check(row.model_id, purpose, route_id=row.id)
        except Exception:
            log.exception("The licence check could not run")
            reason = "The licence of this model could not be checked, so it is not used."
            return gateway.Refusal(code="router.licence_not_checked", reason=reason), ()
        if decision.allowed:
            return None, decision.warnings
        return gateway.Refusal(code="router.licence_refused", reason=decision.reason), ()

    def _context(self, model_id: str) -> int | None:
        """What the catalogue says. A service may allow less, and then it refuses."""
        try:
            return self._parts.catalogue.get_model(model_id).context_length.value
        except Exception as error:
            log.warning("The context length is not known: %s", type(error).__name__)
            return None

    def learn_profiles(self) -> bool:
        """What the training data of each version looks like that answers real users."""
        versions = [e.model.version_id for e in self._production_endpoints()]
        return self.profiles.learn_missing(v for v in versions if v is not None)

    def _address(self, row: TargetRow) -> gateway.Refusal | None:
        try:
            self._parts.security.egress.check(row.base_url, EgressPurpose.MODEL_CALL)
        except EgressRefusedError as error:
            return gateway.Refusal(code="router.address_not_allowed", reason=error.detail)
        except Exception:
            log.exception("The check of an address could not run")
            return gateway.Refusal(
                code="router.address_not_checked",
                reason="The address of this model could not be checked, so it is not used.",
            )
        return None

    def _secret(self, name: str) -> SecretStr | gateway.Refusal:
        try:
            return SecretStr(self._parts.security.secrets.get(name).reveal())
        except (SecretNotFoundError, SecretNeedsEntryError):
            reason = "The key of this service is not on this computer. Enter it again."
        except SecurityError as error:
            reason = error.detail
        return gateway.Refusal(code="router.model_key_missing", reason=reason)

    def _own_gpu_prices(self, plan_id: str, path: str) -> tuple[gateway.Price, ...] | None:
        """None means that nobody entered what these GPUs cost."""

        def look_up() -> tuple[gateway.Price, ...] | None:
            found = [self.gpus.price(plan_id, path, at) for at in self._now_and_tomorrow()]
            known = {own.hourly.id: _own_gpu_rate(own) for own in found if own and own.hourly}
            return None if None in found else tuple(known.values())

        prices: tuple[gateway.Price, ...] | None = self.ask("own_gpu", plan_id, look_up)
        return prices

    def _now_and_tomorrow(self) -> tuple[datetime, datetime]:
        """The gateway gets both, so a price changes at midnight without the engine."""
        now = self._parts.clock().astimezone(UTC)
        return now, datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), UTC)

    def price_then(self, target: gateway.Target, at: datetime) -> gateway.Price | None:
        """The price at some time in the past, or the one of today when nobody knows it. Nobody
        keeps earlier prices of own GPUs."""
        row = self.row(target.id)
        if row is not None and not is_own_gpu(row.price_path):
            found = self._prices(row, (at,))
            if found:
                return found[0]
        return price_at(target, self._parts.clock())

    def _prices(
        self, row: TargetRow, times: Iterable[datetime] | None = None
    ) -> tuple[gateway.Price, ...]:
        """The price of today, and the one of tomorrow if it is another one."""
        if row.price_path is None:
            return ()
        found: dict[str, gateway.Price] = {}
        for at in times or self._now_and_tomorrow():
            try:
                answer = self._parts.pricing.price(row.model_id, row.price_path, at)
            except PricingError:
                return ()
            if answer.price is not None:
                found[answer.price.id] = as_gateway_price(answer.price)
        return tuple(found.values())


def as_gateway_price(price: TokenPrice) -> gateway.Price:
    return gateway.Price(
        id=price.id,
        currency=price.currency,
        starts_on=price.starts_on,
        rates=tuple(
            gateway.Rates(
                over_input_tokens=rate.over_input_tokens,
                input_micros=rate.input_micros,
                output_micros=rate.output_micros,
                cached_input_micros=rate.cached_input_micros,
            )
            for rate in price.rates
        ),
    )


def _own_gpu_rate(own: OwnGpuPrice) -> gateway.Price:
    """The same for each token that goes in or comes out, because both take time."""
    assert own.hourly is not None
    assert own.rate is not None
    micros = own.rate.per_million.micros
    return gateway.Price(
        id=own.hourly.id,
        currency=own.rate.currency,
        starts_on=own.hourly.starts_on,
        rates=(gateway.Rates(input_micros=micros, output_micros=micros),),
    )


def _absent(
    target_id: str,
    name: str,
    code: str,
    reason: str,
    *,
    kind: ModelKind = ModelKind.OPEN,
    line_id: str | None = None,
    version_id: str | None = None,
) -> Resolved:
    return Resolved(
        gateway.Target(
            id=target_id,
            name=name,
            kind=gateway.ModelKind(kind),
            base_url=None,
            line_id=line_id,
            version_id=version_id,
            refusal=gateway.Refusal(code=code, reason=reason),
        )
    )


def _not_ready(endpoint: Endpoint) -> gateway.Refusal | None:
    if endpoint.state is EndpointState.READY:
        return None
    if endpoint.state is EndpointState.STARTING:
        return gateway.Refusal(code=STARTING, reason="The model is starting.")
    return gateway.Refusal(
        code=NOT_RUNNING, reason=endpoint.reason or "The model server is not ready."
    )


def _region_of(base_url: str) -> str | None:
    return LOCAL_REGION if urlsplit(base_url).hostname in _THIS_COMPUTER else None


def _as_target(target: gateway.Target, price_path: str | None) -> Target:
    return Target(
        id=target.id,
        name=target.name,
        kind=ModelKind(target.kind),
        model_id=target.model_id,
        line_id=target.line_id,
        version_id=target.version_id,
        region=target.region,
        price_path=price_path,
        ready=target.refusal is None,
        not_ready_reason=target.refusal.reason if target.refusal else None,
    )


def checked_spec(spec: TargetSpec) -> TargetSpec:
    if spec.kind is ModelKind.TUNED:
        raise TargetNotAllowedError(
            "A tuned version comes from serving, not from this list.",
            next_step="Start the version on the serving screen.",
        )
    if not spec.name.strip() or not spec.upstream_model.strip() or not spec.model_id.strip():
        raise TargetNotAllowedError(
            "A model needs a name, an entry in the catalogue and the name that its service uses.",
            next_step="Fill in the empty fields.",
        )
    try:
        gateway.Target(
            id="new", name=spec.name, kind=gateway.ModelKind(spec.kind), base_url=spec.base_url
        )
    except ValueError:
        raise TargetNotAllowedError(
            "The address of the service is not valid.",
            next_step="Enter it with https:// and up to /v1, without a key in it.",
        ) from None
    if spec.region == LOCAL_REGION and _region_of(spec.base_url) != LOCAL_REGION:
        raise TargetNotAllowedError(
            "Only a model on this computer can have the region “local”.",
            next_step="Enter the region in which this service processes the data.",
        )
    if spec.price_path is not None:
        try:
            path = PurchasePath.parse(spec.price_path)
        except PricingError as error:
            raise TargetNotAllowedError(error.detail, next_step=error.next_step) from None
        if path.kind is PathKind.CLOUD_REGION and spec.region is None:
            raise TargetNotAllowedError(
                "This way of paying names a region, and the model has none.",
                next_step="Enter the region in which this service processes the data.",
            )
    return spec
