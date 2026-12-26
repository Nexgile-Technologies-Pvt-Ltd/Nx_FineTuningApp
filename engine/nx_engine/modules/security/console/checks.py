"""How each part of the app is. Every check is quick, changes nothing, and names no document, no
project and no person, because admins do not see content."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from datetime import timedelta
from typing import TYPE_CHECKING, Final

import sqlalchemy as sa

from nx_engine.contracts.router import GatewayState, Router
from nx_engine.contracts.security import SecretStoreState
from nx_engine.contracts.serving import EndpointState, Serving
from nx_engine.core import db, disks, host, jobs, registry
from nx_engine.core.modules import all_modules
from nx_engine.core.types import MAX_PAGE_SIZE, PageRequest, utc_now
from nx_engine.modules.security.console.capacity import Gpus, count
from nx_engine.modules.security.console.watch import Answer, Check, PartState
from nx_engine.modules.security.emergency.service import OFTEN, OFTEN_WITHIN
from nx_engine.modules.security.encryption import server_key
from nx_engine.modules.security.identity.provider import WARN_BEFORE
from nx_engine.modules.security.key_service.keeper import KeyState
from nx_engine.modules.security.residency.regions import CARRY_DATA, said

if TYPE_CHECKING:
    from nx_engine.modules.security.service import SecurityService

WORKS, CARE, BROKEN, OFF = PartState.WORKS, PartState.CARE, PartState.BROKEN, PartState.OFF
_LATELY: Final = timedelta(days=1)


def all_checks(security: Callable[[], SecurityService], gpus: Gpus) -> Sequence[Check]:
    """In the order of the screen: what everything else needs comes first."""
    found = [
        Check("database", "Database", _database),
        Check("storage", "Stored files", _storage),
        Check("activity_log", "Activity log", lambda: _activity_log(security())),
        Check("encryption", "Encryption", lambda: _encryption(security())),
        Check("secrets", "Passwords and keys", lambda: _secrets(security())),
        Check("connections", "Outgoing connections", lambda: _connections(security())),
        Check("log_export", "Log export and alerts", lambda: _log_export(security())),
        Check("jobs", "Background jobs", _jobs),
        Check("gpu", "GPU", gpus.ask),
        Check("gateway", "Gateway for agents", _gateway),
        Check("model_servers", "Model servers", _model_servers),
        Check("modules", "Modules", _modules),
    ]
    if host.current().mode == "server":
        found.insert(3, Check("sign_in", "Login service", lambda: _sign_in(security())))
        found.insert(4, Check("emergency", "Emergency access", lambda: _emergency(security())))
    if host.current().is_server:
        at = 1 + next(n for n, it in enumerate(found) if it.id == "encryption")
        found.insert(at, Check("key_service", "Key service", lambda: _key_service(security())))
        found.insert(at + 1, Check("regions", "Region of the data", lambda: _regions(security())))
    return found


def _database() -> Answer:
    if problem := host.current().not_ready():
        return Answer(BROKEN, problem.detail, problem.next_step)
    with db.read_session() as session:
        session.execute(sa.text("SELECT 1"))
    if (size := db.current().wal_bytes()) >= db.WAL_WARNING:
        return Answer(
            CARE,
            f"It answers. Its log of new changes has grown to {disks.size_text(size)}.",
            "Restart the engine if this does not end within an hour.",
        )
    return Answer(WORKS, "It answers.")


def _storage() -> Answer:
    if problem := host.current().not_ready():
        return Answer(BROKEN, problem.detail, problem.next_step)
    free = disks.free_bytes(host.workspace().folder)
    if free < disks.NEEDED_FREE:
        return Answer(
            CARE,
            f"Only {disks.size_text(free)} are free on the disk of this computer.",
            f"Free at least {disks.size_text(disks.NEEDED_FREE - free)}.",
        )
    return Answer(WORKS, f"{disks.size_text(free)} are free on the disk of this computer.")


def _activity_log(security: SecurityService) -> Answer:
    if missed := security.audit.missed_reads:
        return Answer(
            BROKEN,
            f"It could not note {missed} times that somebody read data. Changes are refused until "
            "it works again.",
            "Free some space on the disk, or repair the database.",
        )
    head = security.audit.head()
    return Answer(WORKS, f"It has {count(head.number if head else 0, 'entry', 'entries')}.")


def _encryption(security: SecurityService) -> Answer:
    if host.current().is_server:
        return _encryption_of_a_server(security)
    if security.is_encrypted:
        return Answer(WORKS, "The database and the stored files are encrypted.")
    return Answer(BROKEN, "This workspace is not encrypted.", "Restart the app.")


def _encryption_of_a_server(security: SecurityService) -> Answer:
    """The app cannot see whether the provider encrypts, so it says what it does itself."""
    provider = "Switch on the encryption of the database at your provider."
    if security.encrypts_stored_files:
        return Answer(WORKS, "The stored files and the secrets are encrypted.", provider)
    if security.is_encrypted:
        return Answer(
            CARE,
            "The secrets are encrypted. The stored files are not, because this server had files before "
            "it had a key.",
            "Switch on the encryption of the storage at your provider.",
        )
    return Answer(
        CARE,
        "This server has no key, so it encrypts nothing. Parts that need encryption do not work.",
        f"Make a key with `{server_key.MAKE_ONE}`, add it as `{server_key.NAME}` to the secret of this "
        "server, and start the server again.",
    )


def _key_service(security: SecurityService) -> Answer:
    if security.key_keeper is None:
        return Answer(OFF, "The key of this server lies in its own secret, not with a key service.")
    report = security.key_keeper.report()
    if report.state is KeyState.WORKS:
        care = CARE if report.not_changed else WORKS
        return Answer(care, report.not_changed or "It gives this server its key.", report.next_step)
    state = BROKEN if report.state is KeyState.LOCKED else CARE
    return Answer(state, report.problem or "It does not answer.", report.next_step)


def _regions(security: SecurityService) -> Answer:
    if problem := security.residency.problem:
        return Answer(BROKEN, problem.detail, problem.next_step)
    if not (regions := security.residency.regions):
        return Answer(OFF, "No region is chosen, so data may go to every address that you allowed.")
    keeps = f"Data stays in {said(list(regions))}."
    refused = sum(
        it.purpose in CARRY_DATA and it.region not in regions for it in security.egress.rules()
    )
    if refused:
        addresses = count(refused, "allowed address is", "allowed addresses are")
        return Answer(
            CARE,
            f"{keeps} {addresses} refused, because they are somewhere else or nobody has said where.",
            "Open “Keys and regions”.",
        )
    return Answer(WORKS, keeps)


def _secrets(security: SecurityService) -> Answer:
    status = security.secrets.status()
    if status.state is SecretStoreState.READY:
        return Answer(WORKS, f"{status.name} is ready.")
    state = CARE if status.state is SecretStoreState.LOCKED else BROKEN
    return Answer(state, status.reason or f"{status.name} is not ready.", status.next_step)


def _sign_in(security: SecurityService) -> Answer:
    providers = security.identity.providers
    known = providers.all()
    if not known:
        return Answer(CARE, "No login service is set up.", "Set one up under “Sign-in”.")
    ends = [it.ends_at for provider in known for it in providers.certificates(provider)]
    if ends and min(ends) - utc_now() < WARN_BEFORE:
        return Answer(
            CARE,
            f"A certificate of a login service ends on {min(ends):%d %B %Y}.",
            "Add the new certificate under “Sign-in”. Two at the same time are fine.",
        )
    return Answer(WORKS, f"{count(len(known), 'login service is', 'login services are')} set up.")


def _emergency(security: SecurityService) -> Answer:
    emergency = security.identity.emergency
    uses, codes = emergency.uses(), emergency.codes()
    if any(it.ended_at is None for it in uses):
        return Answer(CARE, "Somebody uses it now.", "Look under “Emergency access” who and why.")
    if unread := sum(it.checked_at is None for it in uses):
        return Answer(
            CARE,
            count(unread, "report waits", "reports wait") + " for an admin.",
            "Read them under “Emergency access”.",
        )
    if (lately := emergency.times_lately()) >= OFTEN:
        return Answer(
            CARE,
            f"It was used {lately} times in {OFTEN_WITHIN.days} days.",
            "Perhaps somebody needs a role. Look under “Emergency access”.",
        )
    if ready := sum(it.used_at is None for it in codes):
        return Answer(WORKS, count(ready, "code is", "codes are") + " ready.")
    return Answer(OFF, "There is no code for it.", "Make one under “Emergency access”.")


def _log_export(security: SecurityService) -> Answer:
    export = security.log_export
    targets = [it for it in export.all() if it.is_on]
    if failing := next((it for it in targets if it.failing_since), None):
        waiting = export.waiting(failing)
        says = f"“{failing.name}” gets no entries. {count(waiting.entries, 'entry waits', 'entries wait')}"
        if waiting.size_mb >= export.limit_mb:
            return Answer(
                BROKEN,
                f"{says}, more than your limit. The clean-up of old entries does not wait any more.",
                "Repair the connection to the SIEM, or raise the limit.",
            )
        return Answer(BROKEN, f"{says}.", failing.next_step)
    if missed := security.alerts.not_arrived():
        return Answer(
            CARE,
            count(missed, "alert", "alerts") + " of the last day did not go out.",
            "Check the address for alerts under “Log export”.",
        )
    if not targets:
        return Answer(OFF, "The activity log goes to no SIEM.")
    return Answer(WORKS, f"{count(len(targets), 'SIEM gets', 'SIEMs get')} the activity log.")


def _connections(security: SecurityService) -> Answer:
    if security.egress.offline:
        return Answer(OFF, "The app works offline. It connects to no address.")
    allowed = count(len(security.egress.rules()), "address is", "addresses are")
    return Answer(WORKS, f"{allowed} allowed.")


def _jobs() -> Answer:
    try:
        runner = jobs.runner()
    except (
        AssertionError
    ):  # The app is closing: the jobs have ended already, and this part has not.
        return Answer(OFF, "The app is closing.")
    if waiting := runner.not_saved():
        return Answer(
            BROKEN,
            count(len(waiting), "finished job is", "finished jobs are") + " not saved yet.",
            "Leave the app open and free some space. It keeps trying.",
        )
    states = Counter(job.state for job in _newest_jobs())
    says = f"{states[jobs.JobState.RUNNING]} running, {states[jobs.JobState.QUEUED]} waiting"
    if failed := states[jobs.JobState.FAILED]:
        return Answer(
            CARE,
            f"{says}, {failed} failed in the last day.",
            "Open the list of jobs. Each says why it failed.",
        )
    return Answer(WORKS, f"{says}, none failed in the last day.")


def _newest_jobs() -> list[jobs.Job]:
    after = utc_now() - _LATELY
    page = jobs.find(PageRequest(limit=MAX_PAGE_SIZE))
    return [job for job in page.items if job.state in jobs.ACTIVE or job.changed_at >= after]


def _gateway() -> Answer:
    status = registry.get(Router).status()
    match status.state:
        case GatewayState.STOPPED:
            return Answer(OFF, status.reason, status.next_step)
        case GatewayState.FAILED | GatewayState.PORT_TAKEN:
            return Answer(
                BROKEN, status.reason, status.next_step or "Look at the gateway under “Router”."
            )
    if status.lost_entries or status.log_problem:
        return Answer(
            CARE,
            status.log_problem or f"{status.lost_entries} entries of its log are lost.",
            "Look at the log of the gateway under “Router”.",
        )
    if status.paused_models:
        return Answer(
            CARE,
            count(len(status.paused_models), "model", "models")
            + " failed several times and gets no requests now.",
            "Look at the models of the gateway under “Router”.",
        )
    return Answer(WORKS, status.reason)


def _model_servers() -> Answer:
    states = Counter(it.state for it in registry.get(Serving).endpoints())
    if failed := states[EndpointState.FAILED]:
        return Answer(
            BROKEN,
            count(failed, "model server has", "model servers have") + " stopped with an error.",
            "Open the list of model servers. Each says why.",
        )
    ready = states[EndpointState.READY]
    if not ready:
        return Answer(OFF, "No model server is running.")
    return Answer(WORKS, f"{count(ready, 'model server is', 'model servers are')} ready.")


def _modules() -> Answer:
    active = registry.current()
    fakes = set(active.fakes_used)
    # Also those that nobody has asked yet, so the answer does not depend on who came first.
    fakes.update(
        need
        for module in all_modules()
        if active.source(module.name) == "real"
        for need in module.depends_on
        if active.source(need) == "fake"
    )
    if fakes:
        return Answer(
            CARE,
            f"These answer with made-up data: {', '.join(sorted(fakes))}.",
            "Do not decide anything with their numbers. They are not finished in this version.",
        )
    return Answer(WORKS, "All modules answer with real data.")
