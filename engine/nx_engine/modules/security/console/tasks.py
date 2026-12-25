"""The actions of the console that can take minutes. They run as jobs, and write their result into
the activity log."""

from __future__ import annotations

from typing import Any, Final

from nx_engine.contracts.security import AuditCategory, AuditResult, SecurityError
from nx_engine.core import db, host, jobs
from nx_engine.core import workspace as files
from nx_engine.core.bridge import in_engine

CHECK_LOG: Final = "security.check_activity_log"
TEST_BACKUP: Final = "security.test_backup"

LOG_CHECKED: Final = "security.console_log_check"
BACKUP_TESTED: Final = "security.console_backup_test"


class NoBackupError(SecurityError):
    code = "security.no_backup"
    status = 409
    title = "There is no copy to test"
    next_step = "The app makes one each day. Leave it open, and try again tomorrow."


@jobs.handler(CHECK_LOG, title="Check the whole activity log")
def check_log(job: jobs.Running, payload: dict[str, Any]) -> Any:
    return check_the_log()


@jobs.handler(TEST_BACKUP, title="Test the latest copy of the database")
def test_backup(job: jobs.Running, payload: dict[str, Any]) -> Any:
    return test_the_backup()


@in_engine
def check_the_log() -> dict[str, Any]:
    from nx_engine.modules.security.service import for_workspace

    audit = for_workspace().audit
    check = audit.verify()
    result = {
        "good": check.intact,
        "checked": check.checked,
        "first_damaged": check.first_damaged,
    }
    _record(LOG_CHECKED, "activity_log", "activity_log", result)
    return result


@in_engine
def test_the_backup() -> dict[str, Any]:
    """Open the newest copy with the key of today, and read all of it."""
    from nx_engine.modules.security.service import keeper

    found = files.list_backups(host.workspace())
    if not found:
        raise NoBackupError("The app has not made a copy of this database yet.")
    newest, unlocked = found[0], keeper().unlocked
    try:
        files.check(newest.file, unlocked or db.PLAIN, thorough=True)
        good = True
    except db.WorkspaceDamagedError:
        good = False
    result = {"good": good, "made_at": newest.made_at.isoformat(), "size_bytes": newest.size}
    _record(BACKUP_TESTED, "backup", newest.file.name, result)
    return result


def _record(action: str, object_type: str, object_id: str, result: dict[str, Any]) -> None:
    from nx_engine.modules.security.service import for_workspace

    for_workspace().audit.record(
        action,
        object_type,
        object_id,
        result,
        category=AuditCategory.SECURITY,
        result=AuditResult.SUCCEEDED if result["good"] else AuditResult.FAILED,
    )
