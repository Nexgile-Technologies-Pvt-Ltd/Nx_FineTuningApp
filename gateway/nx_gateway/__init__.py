"""The router process: an OpenAI-compatible endpoint in front of every model.

It has no database and knows nothing of the engine's code. The engine sends it
settings, and it hands back one entry for each request.
"""

__version__ = "0.1.0"
