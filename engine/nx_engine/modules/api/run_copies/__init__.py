"""Copies of training runs in the tool of a data science team: MLflow or Weights & Biases (INT-4).

The registry of the app stays the official one. See docs/decisions/E21.3.md.

- `facts.py`: what a run says, as names and numbers. No text of a document, a prompt or an answer.
- `tool.py`: what both tools have in common. `mlflow.py` and `wandb.py` speak their languages.
- `targets.py`: what the user chose for each project.
- `sender.py`: takes the runs there, and tries again when the tool is down.
"""
