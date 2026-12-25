"""`security.egress`: one check in front of every outgoing connection.

The order matters. The rule comes before the name lookup, because the lookup itself
already tells a name to the outside. And the addresses that were checked are the ones
that are used, because a second lookup could give another answer.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final

from nx_engine.contracts.desktop import Desktop, ManagedSettings
from nx_engine.contracts.security import (
    Audit,
    AuditCategory,
    Details,
    EgressPermit,
    EgressPurpose,
    EgressRefusal,
    EgressRefusedError,
    EgressRule,
    EgressState,
    SecurityError,
)
from nx_engine.core import registry
from nx_engine.core.errors import NotFoundError
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.core.types import utc_now
from nx_engine.modules.security.egress import guard, network, rules, tracking
from nx_engine.modules.security.egress.addresses import (
    CLOUD_HOST,
    LOOPBACK_HOSTS,
    NOT_ENCRYPTED,
    BadAddressError,
    Target,
    can_be_a_target,
    clean_rule_host,
    is_internal,
    read_url,
)
from nx_engine.modules.security.egress.journal import Journal
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.models import Sessions
from nx_engine.modules.security.residency.regions import (
    CARRY_DATA,
    RegionNotValidError,
    clean_region,
    region_in,
    said,
)

if TYPE_CHECKING:
    import httpx

_log = logging.getLogger(__name__)

_CAN_BE_ALLOWED = frozenset({EgressRefusal.NOT_ALLOWED, EgressRefusal.INTERNAL_ADDRESS})


class KeyServiceNeededError(SecurityError):
    code = "security.key_service_needed"
    status = 409
    title = "This server cannot work offline"


@dataclass(frozen=True, slots=True)
class Route:
    """A permit, and the way to use it."""

    permit: EgressPermit
    proxy: network.Proxy | None


@dataclass(slots=True)
class CheckedConnection:
    """A connection that is not HTTP."""

    permit: EgressPermit
    sent: int = 0
    received: int = 0

    def count(self, *, sent: int = 0, received: int = 0) -> None:
        self.sent += sent
        self.received += received


class EgressService:
    def __init__(
        self,
        *,
        sessions: Sessions,
        audit: Audit,
        look_up: network.LookUp = network.look_up,
    ) -> None:
        self._rules = rules.Rules(sessions)
        self._audit = audit
        self._look_up = look_up
        self.journal = Journal(sessions)
        self.for_this_server: Sequence[EgressRule] = ()
        """What the admin of a team server has allowed in the files of the server."""
        self.regions: Callable[[], Sequence[str]] = tuple
        """Where the organisation keeps its data. Empty: there is no limit."""
        self.needs_encryption = False
        """On a team server, every connection to another computer is encrypted, also inside the network."""

    # -- the check ----------------------------------------------------------- #

    def check(self, url: str, purpose: EgressPurpose) -> EgressPermit:
        return self.route(url, purpose).permit

    def route(self, url: str, purpose: EgressPurpose) -> Route:
        """Like `check`, and it also says whether to go through the company's proxy."""
        host, port = "", 0
        try:
            target = read_url(url)
            host, port = target.host, target.port
            if not isinstance(purpose, EgressPurpose) or purpose is EgressPurpose.NOT_DECLARED:
                raise _No(EgressRefusal.NOT_ALLOWED, "This connection has no purpose.")
            if purpose is EgressPurpose.LOCAL_PROCESS:
                return Route(self._local(target), None)
            return self._outgoing(target, purpose)
        except BadAddressError as error:
            refusal, detail = EgressRefusal.BAD_ADDRESS, str(error)
        except _No as no:
            refusal, detail = no.refusal, no.detail
        except Exception as error:
            # The check itself failed: a database that cannot be read, or a mistake here.
            # The answer is no (NFR-7). The type is enough, the text could hold the URL.
            _log.error("The check of an outgoing connection failed (%s).", type(error).__name__)
            refusal = EgressRefusal.CHECK_FAILED
            detail = "The app could not check this connection, so it did not open it."
        raise self._refused(purpose, host, port, refusal, detail)

    @staticmethod
    def _local(target: Target) -> EgressPermit:
        if target.host not in LOOPBACK_HOSTS:
            raise _No(
                EgressRefusal.NOT_ALLOWED,
                f"{target.host} is not a process of this app on this computer.",
            )
        return EgressPermit(
            purpose=EgressPurpose.LOCAL_PROCESS,
            scheme=target.scheme,
            host=target.host,
            port=target.port,
            addresses=(target.host,),
        )

    def _outgoing(self, target: Target, purpose: EgressPurpose) -> Route:
        host, port = target.host, target.port
        if self.offline:
            raise _No(
                EgressRefusal.OFFLINE_MODE,
                f"The app works offline, so it did not connect to {host}.",
            )
        if not self._organisation_lets(host, port):
            raise _No(
                EgressRefusal.BLOCKED_BY_POLICY,
                f"Your company does not allow the app to connect to {host}.",
            )
        rule = self._managed(purpose, host, port) or self._rules.find(purpose, host, port)
        if rule is None:
            raise _No(
                EgressRefusal.NOT_ALLOWED,
                f"Nobody has allowed the app to connect to {host} (port {port}) for this purpose.",
            )
        self._check_region(host, purpose, rule)
        proxy = self._proxy_for(target)
        addresses = self._find_addresses(host, port, needed=proxy is None)
        if not all(can_be_a_target(address) for address in addresses):
            raise _No(EgressRefusal.BAD_ADDRESS, f"{host} does not lead to one computer.")
        if any(map(is_internal, addresses)) and not rule.internal:
            raise _No(
                EgressRefusal.INTERNAL_ADDRESS,
                f"{host} leads to an address inside your network or on this computer.",
            )
        if target.scheme in NOT_ENCRYPTED and not self._may_be_plain(host, addresses):
            raise _No(
                EgressRefusal.NOT_ENCRYPTED,
                f"The connection to {host} would not be encrypted.",
            )
        permit = EgressPermit(
            purpose=purpose,
            scheme=target.scheme,
            host=host,
            port=port,
            addresses=tuple(addresses),
            rule_id=rule.id,
        )
        return Route(permit, proxy)

    def _may_be_plain(self, host: str, addresses: Sequence[str]) -> bool:
        if (
            self.needs_encryption and host != CLOUD_HOST
        ):  # it has no other way, and answers in the computer
            return bool(addresses) and all(it in LOOPBACK_HOSTS for it in addresses)
        return bool(addresses) and all(map(is_internal, addresses))

    def _check_region(self, host: str, purpose: EgressPurpose, rule: EgressRule) -> None:
        """Before the name lookup, so nothing at all goes to the wrong region (NFR-12)."""
        wanted = self.regions() if purpose in CARRY_DATA and host not in LOOPBACK_HOSTS else ()
        region = region_in(host) or rule.region
        if wanted and region not in wanted:
            where = f"is in {region}" if region else "is at a place that nobody has named"
            raise _No(
                EgressRefusal.OUTSIDE_REGION,
                f"{host} {where}. Your organisation keeps its data in {said(list(wanted))}.",
            )

    @staticmethod
    def _organisation_lets(host: str, port: int) -> bool:
        """The list of the organisation is about other computers, so this one stays free. A rule of the user
        for a forbidden host stays too, and counts again when the organisation takes its list back."""
        return host in LOOPBACK_HOSTS or _organisation().may_connect(host, port)

    def _managed_rules(self) -> Sequence[EgressRule]:
        return [*_rules_of_the_organisation(), *self.for_this_server]

    def _managed(self, purpose: EgressPurpose, host: str, port: int) -> EgressRule | None:
        fitting = (
            it
            for it in self._managed_rules()
            if (it.purpose, it.host, it.port) == (purpose, host, port)
        )
        return next(fitting, None)

    def _find_addresses(self, host: str, port: int, *, needed: bool) -> Sequence[str]:
        try:
            addresses = self._look_up(host, port)
        except OSError:
            addresses = ()
        if not addresses and needed:
            raise _No(EgressRefusal.NAME_NOT_FOUND, f"The network does not know the name {host}.")
        # Behind a proxy the computer often cannot look up outside names. The proxy does
        # it then, and the permission for this name is what counts.
        return addresses

    def _proxy_for(self, target: Target) -> network.Proxy | None:
        if target.scheme not in {"http", "https"}:
            return None
        choice = self.proxy_setting
        if choice == network.NO_PROXY or target.host in {*LOOPBACK_HOSTS, CLOUD_HOST}:
            return None
        if choice == network.SYSTEM_PROXY:
            return network.system_proxy(target.scheme, target.host)
        return network.read_proxy(choice)

    def look_up_proxy(self, proxy: network.Proxy) -> Sequence[str]:
        try:
            return self._look_up(proxy.host, proxy.port)
        except OSError:
            raise network.ProxyError(f"The network does not know the proxy {proxy.host}.") from None

    def _refused(
        self,
        purpose: EgressPurpose,
        host: str,
        port: int,
        refusal: EgressRefusal,
        detail: str,
    ) -> EgressRefusedError:
        known = purpose if isinstance(purpose, EgressPurpose) else EgressPurpose.NOT_DECLARED
        self.journal.refused(known, host, port, refusal)
        possible = known not in {EgressPurpose.LOCAL_PROCESS, EgressPurpose.NOT_DECLARED}
        return EgressRefusedError(
            detail,
            refusal=refusal,
            purpose=known,
            host=host or None,
            port=port or None,
            can_be_allowed=possible and refusal in _CAN_BE_ALLOWED,
            next_step=_NEXT_STEPS.get(refusal),
        )

    # -- connections ----------------------------------------------------------- #

    def client(self, purpose: EgressPurpose, **options: Any) -> httpx.Client:
        from nx_engine.modules.security.egress import http

        return http.client(self, purpose, options)

    def async_client(self, purpose: EgressPurpose, **options: Any) -> httpx.AsyncClient:
        from nx_engine.modules.security.egress import http

        return http.async_client(self, purpose, options)

    def connection(
        self, url: str, purpose: EgressPurpose
    ) -> AbstractContextManager[CheckedConnection]:
        return self._connection(url, purpose)

    @contextmanager
    def _connection(self, url: str, purpose: EgressPurpose) -> Iterator[CheckedConnection]:
        permit = self.check(url, purpose)
        note = self.start(Route(permit, None))
        connection = CheckedConnection(permit)
        state = EgressState.FAILED
        try:
            # The name may be looked up again, but only a checked address can be used.
            with guard.allowed(names=[permit.host], addresses=permit.addresses):
                yield connection
            state = EgressState.DONE
        finally:
            self.end(note, state, connection.sent, connection.received)

    def start(self, route: Route) -> str | None:
        """Note the connection before it opens. If that fails, it does not open."""
        permit = route.permit
        if permit.purpose is EgressPurpose.LOCAL_PROCESS:
            return None  # it does not leave the computer
        try:
            return self.journal.start(
                permit.purpose, permit.host, permit.port, via_proxy=route.proxy is not None
            )
        except Exception as error:
            _log.error("An outgoing connection could not be noted (%s).", type(error).__name__)
            raise self._refused(
                permit.purpose,
                permit.host,
                permit.port,
                EgressRefusal.CHECK_FAILED,
                "The app could not note this connection, so it did not open it.",
            ) from None

    def end(self, note: str | None, state: EgressState, sent: int, received: int) -> None:
        if note is not None:
            self.journal.end(note, state, sent, received)

    # -- what the user allows ---------------------------------------------------- #

    def rules(self) -> Sequence[EgressRule]:
        rules = [*self._managed_rules(), *self._rules.all()]
        return sorted(rules, key=lambda rule: (rule.purpose, rule.host, rule.port))

    def allow(
        self,
        host: str,
        port: int,
        purpose: EgressPurpose,
        *,
        internal: bool = False,
        note: str = "",
    ) -> EgressRule:
        try:
            host = clean_rule_host(host)
            if not 1 <= port <= 65535:
                raise BadAddressError("This port is not valid.")
        except BadAddressError as error:
            raise EgressRefusedError(
                str(error), refusal=EgressRefusal.BAD_ADDRESS, purpose=purpose
            ) from None
        if purpose in {EgressPurpose.LOCAL_PROCESS, EgressPurpose.NOT_DECLARED}:
            raise EgressRefusedError(
                "Addresses cannot be allowed for this purpose.",
                refusal=EgressRefusal.NOT_ALLOWED,
                purpose=purpose,
            )
        if not self._organisation_lets(host, port):
            raise EgressRefusedError(
                f"Your company does not allow the app to connect to {host}.",
                refusal=EgressRefusal.BLOCKED_BY_POLICY, purpose=purpose, host=host, port=port,
                next_step=_NEXT_STEPS[EgressRefusal.BLOCKED_BY_POLICY],
            )  # fmt: skip
        details: Details = {
            "host": host,
            "port": port,
            "purpose": purpose.value,
            "internal": internal,
        }
        self._note("security.address_allowed", f"{host}:{port}", details)
        return self._rules.save(purpose, host, port, internal=internal, note=note.strip()[:200])

    def place(self, rule_id: str, region: str | None) -> EgressRule:
        """An admin says where this computer is."""
        rule = next((it for it in self.rules() if it.id == rule_id), None)
        if rule is None:
            raise NotFoundError(
                "This address is not allowed any more.", next_step="Load the page again."
            )
        region = clean_region(region) if region else None
        if (known := region_in(rule.host)) and region != known:
            raise RegionNotValidError(f"The name of {rule.host} says that it is in {known}.")
        if rule.managed:
            raise RegionNotValidError("This address comes from the settings of your organisation.")
        details: Details = {"host": rule.host, "port": rule.port, "region": region}
        self._note("security.address_placed", f"{rule.host}:{rule.port}", details)
        self._rules.place(rule_id, region)
        return replace(rule, region=region)

    def take_back(self, rule_id: str) -> None:
        managed = {it.id: it for it in self._managed_rules()}
        rule = managed.get(rule_id) or self._rules.get(rule_id)
        if rule is None:
            return
        if rule.managed:
            raise EgressRefusedError(
                f"Your company allowed {rule.host}, so you cannot take it back.",
                refusal=EgressRefusal.BLOCKED_BY_POLICY,
                purpose=rule.purpose,
                next_step=_NEXT_STEPS[EgressRefusal.BLOCKED_BY_POLICY],
            )
        if rule.purpose in (EgressPurpose.EXPORT, EgressPurpose.NOTIFICATION):
            who.not_in_an_emergency()
        details: Details = {"host": rule.host, "port": rule.port, "purpose": rule.purpose.value}
        self._note("security.address_taken_back", f"{rule.host}:{rule.port}", details)
        self._rules.remove(rule_id)

    # -- settings ------------------------------------------------------------------ #

    @property
    def offline(self) -> bool:
        return self._rules.setting(rules.OFFLINE_MODE) == "1"

    def set_offline(self, offline: bool) -> None:
        if offline:
            who.not_in_an_emergency()  # no alert and no entry for the SIEM would get out
            if any(it.purpose is EgressPurpose.KEY_SERVICE for it in self.for_this_server):
                raise KeyServiceNeededError(
                    "This server asks a key service every minute. Offline, it would lock its data after a few "
                    "minutes.",
                    next_step="Take back the addresses that the server should not use any more.",
                )
        self._note("security.offline_mode_changed", "offline_mode", {"offline": offline})
        self._rules.save_setting(rules.OFFLINE_MODE, "1" if offline else None)

    @property
    def proxy_setting(self) -> str:
        """`system`, `none` or the address of a proxy."""
        return self._rules.setting(rules.PROXY) or network.SYSTEM_PROXY

    def set_proxy(self, choice: str) -> None:
        kind = choice
        if choice not in {network.SYSTEM_PROXY, network.NO_PROXY}:
            proxy = network.read_proxy(choice)
            if "@" in choice:
                raise network.ProxyError(
                    "The address of the proxy holds a password.",
                    next_step="Enter the address without a user name and a password.",
                )
            kind = f"{proxy.host}:{proxy.port}"
        self._note("security.proxy_changed", "proxy", {"proxy": kind})
        self._rules.save_setting(
            rules.PROXY, None if choice == network.SYSTEM_PROXY else choice.strip()
        )

    @property
    def certificate_file(self) -> str | None:
        return self._rules.setting(rules.CERTIFICATE_FILE)

    def set_certificate_file(self, path: str | None) -> None:
        network.trusted_certificates(path)  # raises when the file is not usable
        self._note("security.certificate_file_changed", "certificate_file", {"set": bool(path)})
        self._rules.save_setting(rules.CERTIFICATE_FILE, path)

    def worker_environment(self) -> Mapping[str, str]:
        return {**tracking.NO_TRACKING, **tracking.OFFLINE}

    # -- the start of the engine ------------------------------------------------------ #

    def protect_this_process(self) -> None:
        """Stop each connection of this process that did not go through the check, and
        turn off the usage tracking of its libraries."""
        tracking.stop_tracking_here(os.environ)
        network.close_ways_out()
        guard.install(self._undeclared)
        self.journal.after_a_stop()

    def _undeclared(self, host: str, port: int) -> EgressRefusedError:
        _log.error("A library tried to connect to %s, port %d. It was stopped.", host, port)
        purpose, refusal = EgressPurpose.NOT_DECLARED, EgressRefusal.NOT_ALLOWED
        self.journal.refused_later(purpose, host, port, refusal)
        return EgressRefusedError(
            f"A part of the app tried to connect to {host} without asking. It was stopped.",
            refusal=refusal,
            purpose=purpose,
            host=host,
            port=port,
            next_step="Nothing was sent. Please report this as a fault of the app.",
        )

    def _note(self, action: str, object_id: str, details: Details) -> None:
        self._audit.record(
            action, "address", object_id, details, category=AuditCategory.POLICY_CHANGE
        )


def _organisation() -> ManagedSettings:
    """What an administrator has set on this computer (DSK-17)."""
    try:
        return registry.get(Desktop).managed
    except ModuleNotAvailableError:  # an engine without the part that reads it, such as a tool
        return ManagedSettings()


def _rules_of_the_organisation() -> Sequence[EgressRule]:
    """The connections that the organisation wants. They are in no table, so they end with its settings."""
    return [
        EgressRule(
            id=f"organisation:{it.purpose}:{it.host}:{it.port}", purpose=it.purpose, host=it.host,
            port=it.port, internal=True, managed=True, note="Set by your organisation", added_at=_STARTED,
        )
        for it in _organisation().connections
    ]  # fmt: skip


_STARTED: Final = utc_now()


class _No(Exception):
    def __init__(self, refusal: EgressRefusal, detail: str) -> None:
        super().__init__(detail)
        self.refusal = refusal
        self.detail = detail


_NEXT_STEPS: Mapping[EgressRefusal, str] = {
    EgressRefusal.INTERNAL_ADDRESS: (
        "If this is a computer of your company that you trust, allow it as an internal address."
    ),
    EgressRefusal.BLOCKED_BY_POLICY: "Ask the person who manages this app in your company.",
    EgressRefusal.NOT_ENCRYPTED: "Use an address that starts with https.",
    EgressRefusal.OUTSIDE_REGION: (
        "Use one in the region. If it is there, an admin says so under Security, “Keys and regions”."
    ),
    EgressRefusal.BAD_ADDRESS: "Check the address for a typing mistake.",
    EgressRefusal.NAME_NOT_FOUND: "Check the name and your connection to the network.",
    EgressRefusal.OFFLINE_MODE: (
        "Open Security, then “Outgoing connections”, and turn offline mode off."
    ),
    EgressRefusal.CHECK_FAILED: "Restart the app. If it happens again, open the activity log.",
}
