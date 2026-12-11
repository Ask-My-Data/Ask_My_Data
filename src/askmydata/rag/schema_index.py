"""Writes the passages of a source's schema and their vectors to `rag.schema_items`.

Only the indexing account (`RAG_PGUSER`) can write the `rag` schema; the read-only account of the
connectors cannot read it. Rules and reasons: `docs/rag.md`.
"""

import asyncio

import psycopg

from askmydata.connectors.base import Connector
from askmydata.rag.embeddings import EMBEDDING_DIMENSIONS, Embedder
from askmydata.rag.schema_items import schema_items

SEARCH_TEXT = "to_tsvector('simple', translate({}, '._', '  '))"

CREATE_TABLE = f"""
CREATE TABLE IF NOT EXISTS rag.schema_items (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source text NOT NULL,
    kind text NOT NULL,
    table_name text NOT NULL,
    column_name text,
    declared_in text,
    content text NOT NULL,
    embedding vector({EMBEDDING_DIMENSIONS}) NOT NULL,
    search tsvector GENERATED ALWAYS AS ({SEARCH_TEXT.format("content")}) STORED
)"""

INSERT = """
INSERT INTO rag.schema_items
    (source, kind, table_name, column_name, declared_in, content, embedding)
VALUES (%s, %s, %s, %s, %s, %s, %s::vector)"""


async def index_schema(connector: Connector, source: str, embedder: Embedder, conninfo: str) -> int:
    """Replace the passages of `source` with those of the connector's schema; return their count.

    The rows are replaced in one transaction: a search sees the old index or the new one.
    """
    items = schema_items(await connector.schema(), source, connector.capabilities.dialect)
    vectors = await asyncio.to_thread(embedder.embed_passages, [item.text for item in items])
    rows = [
        (
            item.source,
            item.kind,
            item.table,
            item.column,
            item.declared_in,
            item.text,
            str(vector),
        )
        for item, vector in zip(items, vectors, strict=True)
    ]
    async with (
        await psycopg.AsyncConnection.connect(conninfo) as connection,
        connection.transaction(),
        connection.cursor() as cursor,
    ):
        await cursor.execute(CREATE_TABLE)
        await cursor.execute("LOCK TABLE rag.schema_items IN EXCLUSIVE MODE")
        await cursor.execute("DELETE FROM rag.schema_items WHERE source = %s", [source])
        await cursor.executemany(INSERT, rows)
    return len(items)


async def remove_source(source: str, conninfo: str) -> None:
    """Delete every passage of `source` from the index."""
    async with await psycopg.AsyncConnection.connect(conninfo) as connection:
        await connection.execute("DELETE FROM rag.schema_items WHERE source = %s", [source])
