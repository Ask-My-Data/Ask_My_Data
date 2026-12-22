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


class WordsEmbedder:
    """Stands for e5 in tests: texts sharing words get close vectors."""

    def __init__(self) -> None:
        self.queries: list[str] = []

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def embed_query(self, question: str) -> list[float]:
        self.queries.append(question)
        return self._vector(question)

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * EMBEDDING_DIMENSIONS
        for word in re.findall(r"[a-z0-9]+", text.lower()):
            vector[zlib.crc32(word.encode()) % EMBEDDING_DIMENSIONS] += 1.0
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / norm for value in vector]


@pytest.fixture
def embedder() -> WordsEmbedder:
    return WordsEmbedder()


@pytest.fixture
def queries(embedder: WordsEmbedder) -> list[str]:
    """The questions the test embedder was asked to embed."""
    return embedder.queries


@pytest.fixture
def source() -> str:
    return TEST_SOURCE


@pytest.fixture
def index_postgres(embedder: Embedder) -> Iterator[Callable[[], int]]:
    """Indexes the Compose PostgreSQL as `TEST_SOURCE`, removed after the test."""

    def index() -> int:
        async def scenario() -> int:
            connector = await PostgresConnector.open()
            try:
                return await index_schema(connector, TEST_SOURCE, embedder, index_conninfo())
            finally:
                await connector.aclose()

        return asyncio.run(scenario())

    yield index
    asyncio.run(remove_source(TEST_SOURCE, index_conninfo()))


async def _no_wait(seconds: float) -> None:
    """Retry delays are not waited for in tests; tests of the delays pass their own `sleep`."""


@pytest.fixture(autouse=True)
def no_retry_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("askmydata.harness.retry.wait", _no_wait)
