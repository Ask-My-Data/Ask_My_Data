import asyncio
import csv
import sys
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

from askmydata.connectors import Column, CsvConnector, ForeignKey, Schema, Table
from askmydata.rag import (
    EMBEDDING_MODEL,
    EMBEDDING_MODEL_REVISION,
    E5Embedder,
    SchemaItem,
    index_conninfo,
    schema_items,
)

DATA = Path("data")
SCHEMA = Schema(
    tables=(
        Table(
            name="shop.customers",
            columns=(
                Column(name="id", data_type="integer", nullable=False),
                Column(name="city", data_type="text"),
            ),
            primary_key=("id",),
        ),
        Table(
            name="shop.orders",
            columns=(
                Column(name="id", data_type="integer", nullable=False),
                Column(name="customer_id", data_type="integer"),
            ),
            primary_key=("id",),
            foreign_keys=(
                ForeignKey(
                    column="customer_id", references_table="shop.customers", references_column="id"
                ),
            ),
        ),
        Table(name="shop.notes", columns=(Column(name="text", data_type="text", nullable=False),)),
    )
)


def by_kind(items: list[SchemaItem], kind: str) -> list[SchemaItem]:
    return [item for item in items if item.kind == kind]


def test_every_table_column_and_join_has_a_passage_with_its_provenance() -> None:
    items = schema_items(SCHEMA, "demo", "postgres")

    assert [(i.table, i.column) for i in by_kind(items, "table")] == [
        ("shop.customers", None),
        ("shop.orders", None),
        ("shop.notes", None),
    ]
    assert len(by_kind(items, "column")) == 5
    assert [(i.table, i.column) for i in by_kind(items, "join")] == [("shop.orders", "customer_id")]
    assert {item.source for item in items} == {"demo"}


def test_a_join_passage_names_both_tables() -> None:
    (join,) = by_kind(schema_items(SCHEMA, "demo", "postgres"), "join")

    assert (
        join.text
        == "Join shop.orders with shop.customers: shop.orders.customer_id = shop.customers.id."
    )


def test_passages_describe_types_keys_and_required_columns() -> None:
    items = {(i.kind, i.table, i.column): i.text for i in schema_items(SCHEMA, "demo", "postgres")}

    assert items[("table", "shop.orders", None)] == (
        "Table shop.orders, columns: id, customer_id. Primary key: id."
        " customer_id references shop.customers.id."
    )
    assert items[("column", "shop.customers", "id")] == (
        "Column id of table shop.customers: type integer, required, part of the primary key."
    )
    assert items[("column", "shop.customers", "city")] == (
        "Column city of table shop.customers: type text, can be empty."
    )


@pytest.mark.parametrize(
    ("dialect", "declared_in"),
    [("postgres", "PostgreSQL catalog"), ("duckdb", "shop/schema.sql")],
)
def test_keys_say_where_they_are_declared(dialect: str, declared_in: str) -> None:
    items = schema_items(SCHEMA, "demo", dialect)

    stating_keys = [i for i in items if i.declared_in is not None]
    assert {i.declared_in for i in stating_keys} == {declared_in}
    assert {(i.kind, i.table, i.column) for i in stating_keys} == {
        ("table", "shop.customers", None),
        ("table", "shop.orders", None),
        ("column", "shop.customers", "id"),
        ("column", "shop.orders", "id"),
        ("join", "shop.orders", "customer_id"),
        ("column", "shop.notes", "text"),
    }


def test_no_table_data_reaches_the_passages() -> None:
    async def schema() -> Schema:
        connector = await CsvConnector.open(DATA)
        try:
            return await connector.schema()
        finally:
            await connector.aclose()

    with (DATA / "ecommerce" / "customers.csv").open() as file:
        names = {row["last_name"] for row in csv.DictReader(file)}
    texts = " ".join(item.text for item in schema_items(asyncio.run(schema()), "csv", "duckdb"))

    assert names
    assert not any(name in texts for name in names)


def test_the_e5_embedder_prefixes_passages_and_normalizes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, object]] = []

    class Model:
        def __init__(self, name: str, revision: str, device: str) -> None:
            calls.append((name, (revision, device)))

        def encode(self, texts: Sequence[str], normalize_embeddings: bool) -> list[list[float]]:
            calls.append(("encode", (list(texts), normalize_embeddings)))
            return [[0.5, 0.25] for _ in texts]

    monkeypatch.setitem(
        sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=Model)
    )

    embedder = E5Embedder()
    vectors = embedder.embed_passages(["Table shop.orders"])
    query = embedder.embed_query("Combien de commandes ?")

    assert vectors == [[0.5, 0.25]]
    assert query == [0.5, 0.25]
    assert calls == [
        (EMBEDDING_MODEL, (EMBEDDING_MODEL_REVISION, "cpu")),
        ("encode", (["passage: Table shop.orders"], True)),
        ("encode", (["query: Combien de commandes ?"], True)),
    ]


def test_the_indexing_account_comes_from_its_own_variables() -> None:
    conninfo = index_conninfo({"RAG_PGUSER": "indexer", "RAG_PGPASSWORD": "a password"})

    assert psycopg.conninfo.conninfo_to_dict(conninfo) == {
        "user": "indexer",
        "password": "a password",
    }
