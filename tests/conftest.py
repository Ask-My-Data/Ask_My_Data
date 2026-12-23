import asyncio
import math
import os
import re
import socket
import zlib
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import NoReturn

import pytest

from askmydata.connectors import PostgresConnector
from askmydata.rag import (
    EMBEDDING_DIMENSIONS,
    Embedder,
    index_conninfo,
    index_schema,
    remove_source,
)

TEST_SOURCE = "__test__"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Tests marked `postgres` need the Compose PostgreSQL, reached through the `PG*` variables.

    Without `PGHOST` they are skipped, or fail the run when `REQUIRE_POSTGRES` is set (CI).
    """
    needs_postgres = [item for item in items if "postgres" in item.keywords]
    if not needs_postgres or os.environ.get("PGHOST"):
        return
    if os.environ.get("REQUIRE_POSTGRES"):
        raise pytest.UsageError("PGHOST is not set: the PostgreSQL tests cannot run")
    skip = pytest.mark.skip(reason="needs the Compose PostgreSQL: uv run --env-file .env pytest")
    for item in needs_postgres:
        item.add_marker(skip)


@pytest.fixture(scope="session")
def dataset_tables() -> list[str]:
    """Qualified names of `data/*/schema.sql`: every source must expose exactly these."""
    schemas = "".join(path.read_text() for path in Path("data").glob("*/schema.sql"))
    return sorted(re.findall(r"CREATE TABLE (\w+\.\w+)", schemas))


def _no_network(*args: object, **kwargs: object) -> NoReturn:
    raise AssertionError("this test must not use the network")


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any attempt to open a connection fails the test. Acceptance tests use it on every test."""
    monkeypatch.setattr(socket.socket, "connect", _no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", _no_network)
    monkeypatch.setattr(socket, "create_connection", _no_network)
    monkeypatch.setattr(socket, "getaddrinfo", _no_network)


async def _no_wait(seconds: float) -> None:
    """Retry delays are not waited for in tests; tests of the delays pass their own `sleep`."""


@pytest.fixture(autouse=True)
def no_retry_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("askmydata.harness.retry.wait", _no_wait)
