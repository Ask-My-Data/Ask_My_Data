"""Writes the chunks of the business documentation and their vectors to `rag.business_chunks`.

The table mirrors `business-docs/`: indexing replaces every row, so a removed document is no
longer found. Only the indexing account (`RAG_PGUSER`) can write it. Rules: `docs/rag.md`.
"""

import asyncio
import logging
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

import psycopg
from pydantic import NonNegativeInt

from askmydata.errors import AskMyDataError
from askmydata.harness.models import Record
from askmydata.rag.business_chunks import business_chunks
from askmydata.rag.business_docs import BUSINESS_DOCS_DIR, FileIssue, read_business_docs
from askmydata.rag.embeddings import EMBEDDING_DIMENSIONS, Embedder
from askmydata.rag.hybrid_search import SEARCH_TEXT

logger = logging.getLogger(__name__)

LOCK_TIMEOUT = "30s"
"""How long indexing waits for a session that holds the table, before it fails."""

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


Passage = tuple[str, str, str, str]
"""`(document, location, term, text)` of an indexed chunk."""


class BusinessDocsMissingError(AskMyDataError):
    """`business-docs/` is not a folder of the project: the index is left as it is."""

    code = "business_docs_missing"
    user_message = "The business documentation folder was not found."


class BusinessIndexReport(Record):
    """What was indexed, the documents added, changed or removed since the last indexing, and the
    files that could not be read or were changed when read."""

    chunks: NonNegativeInt
    added: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    errors: tuple[FileIssue, ...] = ()
    warnings: tuple[FileIssue, ...] = ()


def document_changes(
    before: Iterable[Passage], after: Iterable[Passage]
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """The documents added, changed and removed between two indexings, each sorted.

    A document is changed when its passages differ, whatever their order.
    """
    old, new = _by_document(before), _by_document(after)
    added = sorted(new.keys() - old.keys())
    removed = sorted(old.keys() - new.keys())
    changed = sorted(path for path in new.keys() & old.keys() if new[path] != old[path])
    return tuple(added), tuple(changed), tuple(removed)


def _by_document(passages: Iterable[Passage]) -> dict[str, Counter[Passage]]:
    documents: dict[str, Counter[Passage]] = {}
    for passage in passages:
        documents.setdefault(passage[0], Counter())[passage] += 1
    return documents


async def index_business_docs(
    project_root: Path, embedder: Embedder, conninfo: str
) -> BusinessIndexReport:
    """Replace the indexed chunks with those of `business-docs/`; every problem is logged.

    The rows are replaced in one transaction: a search sees the old index or the new one. A
    document that cannot be read any more loses its rows: it is reported in `errors` and `removed`.
    Raises `BusinessDocsMissingError`, and leaves the index as it is, when `business-docs/` is
    not a folder.
    """
    report = read_business_docs(project_root)
    if any(issue.path == BUSINESS_DOCS_DIR for issue in report.errors):
        raise BusinessDocsMissingError(f"{str(project_root / BUSINESS_DOCS_DIR)!r} is not a folder")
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
    after = [(chunk.document, chunk.location, chunk.term, chunk.text) for chunk in chunks]
    async with (
        await psycopg.AsyncConnection.connect(conninfo) as connection,
        connection.transaction(),
        connection.cursor() as cursor,
    ):
        await cursor.execute(CREATE_TABLE)
        await cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
        await cursor.execute("LOCK TABLE rag.business_chunks IN EXCLUSIVE MODE")
        await cursor.execute("SELECT document, location, term, content FROM rag.business_chunks")
        before = await cursor.fetchall()
        await cursor.execute("DELETE FROM rag.business_chunks")
        await cursor.executemany(INSERT, rows)
    added, changed, removed = document_changes(before, after)
    return BusinessIndexReport(
        chunks=len(chunks),
        added=added,
        changed=changed,
        removed=removed,
        errors=tuple(errors),
        warnings=report.warnings,
    )
