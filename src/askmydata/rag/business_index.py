"""Writes the chunks of the business documentation and their vectors to `rag.business_chunks`.

The table mirrors `business-docs/`: indexing replaces every row, so a removed document is no
longer found. Only the indexing account (`RAG_PGUSER`) can write it. Rules: `docs/rag.md`.
"""

import asyncio
import logging
from pathlib import Path

import psycopg
from pydantic import NonNegativeInt

from askmydata.harness.models import Record
from askmydata.rag.business_chunks import business_chunks
from askmydata.rag.business_docs import FileIssue, read_business_docs
from askmydata.rag.embeddings import EMBEDDING_DIMENSIONS, Embedder
from askmydata.rag.hybrid_search import SEARCH_TEXT

logger = logging.getLogger(__name__)

MAX_CHUNKS_PER_DOCUMENT = 1000
"""A document cut into more chunks is not indexed: it would hold the embedder for hours."""

CREATE_TABLE = f"""
CREATE TABLE IF NOT EXISTS rag.business_chunks (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source text NOT NULL,
    document text NOT NULL,
    location text NOT NULL,
    term text NOT NULL,
    content text NOT NULL,
    embedding vector({EMBEDDING_DIMENSIONS}) NOT NULL,
    search tsvector GENERATED ALWAYS AS (
        {SEARCH_TEXT.format("term || ' ' || location || ' ' || content")}
    ) STORED
)"""

INSERT = """
INSERT INTO rag.business_chunks (source, document, location, term, content, embedding)
VALUES (%s, %s, %s, %s, %s, %s::vector)"""


class BusinessIndexReport(Record):
    """What was indexed, and the files that could not be read or were changed when read."""

    chunks: NonNegativeInt
    errors: tuple[FileIssue, ...] = ()
    warnings: tuple[FileIssue, ...] = ()


async def index_business_docs(
    project_root: Path, embedder: Embedder, conninfo: str
) -> BusinessIndexReport:
    """Replace the indexed chunks with those of `business-docs/`; every problem is logged.

    The rows are replaced in one transaction: a search sees the old index or the new one.
    """
    report = read_business_docs(project_root)
    errors = list(report.errors)
    chunks = []
    for document in report.documents:
        found = business_chunks([document])
        if len(found) > MAX_CHUNKS_PER_DOCUMENT:
            message = f"more than {MAX_CHUNKS_PER_DOCUMENT} chunks"
            errors.append(FileIssue(path=document.path, message=message))
        else:
            chunks += found
    for issue in errors:
        logger.warning("Business document not indexed: %r: %r", issue.path, issue.message)
    for issue in report.warnings:
        logger.warning("Business document changed when read: %r: %r", issue.path, issue.message)
    vectors = await asyncio.to_thread(
        embedder.embed_passages, [f"{chunk.location}\n{chunk.text}" for chunk in chunks]
    )
    rows = [
        (chunk.source, chunk.document, chunk.location, chunk.term, chunk.text, str(vector))
        for chunk, vector in zip(chunks, vectors, strict=True)
    ]
    async with (
        await psycopg.AsyncConnection.connect(conninfo) as connection,
        connection.transaction(),
        connection.cursor() as cursor,
    ):
        await cursor.execute(CREATE_TABLE)
        await cursor.execute("LOCK TABLE rag.business_chunks IN EXCLUSIVE MODE")
        await cursor.execute("DELETE FROM rag.business_chunks")
        await cursor.executemany(INSERT, rows)
    return BusinessIndexReport(chunks=len(chunks), errors=tuple(errors), warnings=report.warnings)
