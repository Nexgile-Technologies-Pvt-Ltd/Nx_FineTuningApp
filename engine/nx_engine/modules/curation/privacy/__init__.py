"""Finds personal data and secrets in text, removes them, and measures what is missed.

Pure Python without a model, a network call or a database. Curation runs it before it
cuts chunks and before any text reaches a model (CUR-5).

No tool finds all personal data. ``measure`` says how much was missed on a sample that
a person marked, and nothing in this package may claim more than that.
"""
