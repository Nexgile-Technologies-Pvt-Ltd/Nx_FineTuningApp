"""Guardrails: what goes into a live model and what comes out of it is checked (SRV-7).

rules.py      what a user can set
words.py      finds the words of a list
patterns.py   finds a pattern
ready.py      finds personal data and secrets, without a pattern to write
check.py      all rules of one model line, ready to use
asking.py     asks a small model
questions.py  a request before it goes to the model
answers.py    an answer, whole or in pieces, on its way to the caller
saved.py      the settings, and what the rules did, in the database
keeper.py     puts it together: the guardrails of all lines, and the small models they need
"""
