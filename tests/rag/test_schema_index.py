from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from askmydata.rag import EMBEDDING_DIMENSIONS, index_conninfo

pytestmark = pytest.mark.postgres


def indexed(sql: str, source: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(index_conninfo()) as connection:
        return connection.execute(sql, [source]).fetchall()


def test_the_schema_of_a_source_is_indexed_with_its_provenance(
    index_postgres: Callable[[], int], source: str, dataset_tables: list[str]
) -> None:
    count = index_postgres()

    rows = indexed(
        "SELECT kind, table_name, column_name, declared_in, vector_dims(embedding)"
        " FROM rag.schema_items WHERE source = %s",
        source,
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


def test_indexing_again_replaces_the_passages_of_the_source(
    index_postgres: Callable[[], int], source: str
) -> None:
    first = index_postgres()
    second = index_postgres()

    assert (
        first
        == second
        == indexed("SELECT count(*) FROM rag.schema_items WHERE source = %s", source)[0][0]
    )


def test_the_read_only_account_cannot_read_the_index(index_postgres: Callable[[], int]) -> None:
    index_postgres()

    with psycopg.connect() as connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
        connection.execute("SELECT 1 FROM rag.schema_items")
