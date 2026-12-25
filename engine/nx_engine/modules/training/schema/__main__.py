"""Writes the JSON Schema of the run file again: python -m nx_engine.modules.training.schema"""

import json
from pathlib import Path

from nx_engine.contracts.training import run_file_schema

if __name__ == "__main__":
    target = Path(__file__).with_name("nx.run.v1.schema.json")
    target.write_text(
        json.dumps(run_file_schema(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
