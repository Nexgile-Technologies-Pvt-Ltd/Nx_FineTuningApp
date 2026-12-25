"""Cuts a redacted document into chunks. Pure Python, no database and no model.

The same text with the same settings always gives the same chunks. Nothing gets lost:
the chunks together hold the whole text, apart from page headers and footers that
repeat, and from text that a chunk repeats on purpose. That part is counted.
"""
