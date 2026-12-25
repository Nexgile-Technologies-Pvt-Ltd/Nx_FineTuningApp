"""The process of a custom script: `python -I -c <box.bootstrap(this module, "start")> <config>`.

It locks itself in first (`box.enter`), and only then reads anything of the script. The worker
writes the configuration, and the script cannot change it.
"""

from __future__ import annotations

import json
import os
import runpy
import sys
import traceback
from pathlib import Path

from nx_trainer.script import api, box

REFUSED = 3
"""The exit code when the walls could not be built. `reports.jsonl` then says why."""


def main(arguments: list[str]) -> int:
    config = json.loads(Path(arguments[0]).read_text(encoding="utf-8"))
    work = Path(config["api"]["work"])
    try:
        box.enter(box.Walls(**config["walls"]), parent=config.get("parent"))
    except box.BoxRefused as refused:
        with (work / api.REPORTS).open("a", encoding="utf-8") as reports:
            reports.write(json.dumps({"kind": "refused", "message": str(refused)}) + "\n")
        return REFUSED
    os.chdir(work)
    script = Path(config["script"])
    sys.path[:0] = [str(script)]
    sys.path.append(config["environment"])
    api.configure(config["api"])
    sys.modules["nx_script"] = api
    entry = script / config["entry"]
    sys.argv = [str(entry)]
    try:
        runpy.run_path(str(entry), run_name="__main__")
    except SystemExit as end:
        if end.code is None or isinstance(end.code, int):
            return end.code or 0
        sys.stderr.write(f"{end.code}\n")
        return 1
    except BaseException:
        traceback.print_exc()
        return 1
    return 0


def start() -> None:
    code = main(sys.argv[1:])
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


if __name__ == "__main__":
    start()
