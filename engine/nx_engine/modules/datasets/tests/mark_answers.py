"""Stands in for the Python of the training pack. It marks the answers of one made-up template.

mark_answers.py <file with how often it was asked> -I -c <script> <question> <answer>
"""

import json
import sys
from pathlib import Path

from nx_engine.modules.datasets.tests.small_models import FAMILIES

if __name__ == "__main__":
    log, *_, question, answer = sys.argv[1:]
    with Path(log).open("a", encoding="utf-8") as file:
        file.write("asked\n")
    template = json.loads(Path(question).read_text(encoding="utf-8"))
    known = {family.template: family.marked for family in FAMILIES.values()}
    Path(answer).write_text(json.dumps(known.get(template)), encoding="utf-8")
