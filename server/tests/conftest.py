"""The cluster of the tests, when there is one. See `cluster.py`."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from .cluster import NAMESPACE, Cluster, Installation, Site


@pytest.fixture(scope="session")
def site() -> Iterator[Site]:
    """The made-up customer, with a database and a storage."""
    cluster = Cluster()
    yield Site(cluster)
    cluster.remove_namespace(Site.NAMESPACE)


@pytest.fixture
def new(site: Site, tmp_path: Path) -> Iterator[Callable[..., Installation]]:
    """Makes installations in a namespace that is empty at the start of the test."""
    site.cluster.new_namespace(NAMESPACE)
    yield lambda name="nx": Installation(site, NAMESPACE, tmp_path, name=name)
    site.cluster.remove_namespace(NAMESPACE)
