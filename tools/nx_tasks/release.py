"""`nx mark-release 1.0.0` remembers which steps of the migrations a release has.

From then on, `engine/tests/test_steps.py` refuses a step that the release cannot live with, so that a team server can
be upgraded without a pause and go back one version (docs/support-policy.md).
"""

from __future__ import annotations

import json

from .shell import ROOT, TaskError, say

FILE = ROOT / "engine/releases.json"


def mark_release(version: str) -> int:
    """Add the newest step of each module to `engine/releases.json`."""
    from nx_engine.core import db
    from nx_engine.core.modules import CORE, all_modules

    releases = json.loads(FILE.read_text(encoding="utf-8"))
    if version in releases:
        raise TaskError(f"{version} is there already. A release never changes.")
    steps = {module.name: sorted(db.newest_steps(module)) for module in (CORE, *all_modules())}
    releases[version] = {name: found for name, found in steps.items() if found}
    text = json.dumps(releases, indent=2, ensure_ascii=False)
    FILE.write_text(f"{text}\n", encoding="utf-8", newline="\n")
    say(f"Wrote {FILE.relative_to(ROOT)}. Push it with the release.")
    return 0
