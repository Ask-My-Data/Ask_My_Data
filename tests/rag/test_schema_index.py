import asyncio
from collections.abc import Iterator, Sequence
from typing import Any

import psycopg
import pytest

from askmydata.connectors import PostgresConnector
from askmydata.rag import EMBEDDING_DIMENSIONS, index_conninfo, index_schema

pytestmark = pytest.mark.postgres

SOURCE = "test-postgres"


class FakeEmbedder:
    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return [
            [float(n == len(text) % EMBEDDING_DIMENSIONS) for n in range(EMBEDDING_DIMENSIONS)]
            for text in texts
        ]


def index() -> int:
    async def scenario() -> int:
        connector = await PostgresConnector.open()
        try:
            return await index_schema(connector, SOURCE, FakeEmbedder(), index_conninfo())
        finally:
            await connector.aclose()

    return asyncio.run(scenario())


def indexed(sql: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(index_conninfo()) as connection:
        return connection.execute(sql, [SOURCE]).fetchall()


@pytest.fixture(autouse=True)
def remove_test_source() -> Iterator[None]:
    yield
    with psycopg.connect(index_conninfo()) as connection:
        connection.execute("DELETE FROM rag.schema_items WHERE source = %s", [SOURCE])


def test_the_schema_of_a_source_is_indexed_with_its_provenance(dataset_tables: list[str]) -> None:
    count = index()

    rows = indexed(
        "SELECT kind, table_name, column_name, declared_in, vector_dims(embedding)"
        " FROM rag.schema_items WHERE source = %s"
    )
    assert len(rows) == count
    assert sorted(table for kind, table, *_ in rows if kind == "table") == dataset_tables
    assert (
        "join",
        "ecommerce.orders",
        "customer_id",
        "PostgreSQL catalog",
        EMBEDDING_DIMENSIONS,
    ) in rows


def test_indexing_again_replaces_the_passages_of_the_source() -> None:
    first = index()
    second = index()

    assert (
        first == second == indexed("SELECT count(*) FROM rag.schema_items WHERE source = %s")[0][0]
    )


def test_the_read_only_account_cannot_read_the_index() -> None:
    index()

    with psycopg.connect() as connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
        connection.execute("SELECT 1 FROM rag.schema_items")
