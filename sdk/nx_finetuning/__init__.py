"""Python package for Nx FineTuningApp: https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp

    from nx_finetuning import Client

    nx = Client(say=print)
    for project in nx.projects.list():
        print(project["name"])

The key comes from the variable `NX_API_KEY` or from the secret store (`nxft login`), and the address
from `NX_API_URL`. The guide is `docs/api/sdk.md`.
"""

from ._http import NotReached, NxError, Refused, VersionMismatch
from ._version import __version__
from .client import Client, DecisionNeeded, DidNotSucceed
from .keys import KeyMissing

__all__ = [
    "Client",
    "DecisionNeeded",
    "DidNotSucceed",
    "KeyMissing",
    "NotReached",
    "NxError",
    "Refused",
    "VersionMismatch",
    "__version__",
]
