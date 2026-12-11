"""Hybrid search over `rag.schema_items`: vector similarity and keywords, fused by rank.

Rules and reasons: `docs/rag.md`.
"""

import asyncio
from collections.abc import Iterable
from typing import Literal

import psycopg
from psycopg.rows import dict_row
from pydantic import PositiveInt

from askmydata.harness.models import Record
from askmydata.rag.embeddings import Embedder
from askmydata.rag.schema_index import SEARCH_TEXT
from askmydata.rag.schema_items import SchemaItem

RRF_K = 60
CANDIDATES = 50
DEFAULT_LIMIT = 5
MAX_QUESTION_LENGTH = 1000
MAX_QUESTION_WORDS = 64

SEARCH = f"""
WITH question AS (
    SELECT to_tsquery('simple', string_agg(quote_literal(lexeme), ' | ')) AS query
    FROM (
        SELECT lexeme FROM unnest(tsvector_to_array({SEARCH_TEXT.format("%(question)s")})) AS lexeme
        LIMIT %(words)s
    ) AS words
),
vector_ranking AS (
    SELECT id, row_number() OVER (ORDER BY embedding <=> %(vector)s::vector, id) AS rank
    FROM rag.schema_items
    WHERE source = %(source)s AND %(vector)s::vector IS NOT NULL
    ORDER BY rank LIMIT %(candidates)s
),
keyword_ranking AS (
    SELECT i.id, row_number() OVER (ORDER BY ts_rank_cd(i.search, q.query, 1) DESC, i.id) AS rank
    FROM rag.schema_items AS i, question AS q
    WHERE i.source = %(source)s AND %(keywords)s AND i.search @@ q.query
    ORDER BY rank LIMIT %(candidates)s
)
SELECT i.source, i.kind, i.table_name AS "table", i.column_name AS "column", i.declared_in,
       i.content AS text, v.rank AS vector_rank, k.rank AS keyword_rank
FROM vector_ranking AS v
FULL JOIN keyword_ranking AS k USING (id)
JOIN rag.schema_items AS i USING (id)
ORDER BY id"""  # noqa: S608

Mode = Literal["hybrid", "vector", "keyword"]


class SearchResult(Record):
    """A passage, its fused score and its rank in each search (`None`: not among its candidates)."""

    item: SchemaItem
    score: float
    vector_rank: PositiveInt | None = None
    keyword_rank: PositiveInt | None = None


def fused_score(ranks: Iterable[int | None]) -> float:
    """Reciprocal rank fusion: each search that found the passage adds `1 / (RRF_K + rank)`."""
    return sum(1 / (RRF_K + rank) for rank in ranks if rank is not None)


async def search_schema(
    question: str,
    source: str,
    embedder: Embedder,
    conninfo: str,
    limit: int = DEFAULT_LIMIT,
    mode: Mode = "hybrid",
) -> list[SearchResult]:
    """The `limit` passages of `source` closest to `question`, best first.

    `mode` keeps only one of the two searches, to measure what each brings. Raises
    `ValueError` when the question is longer than `MAX_QUESTION_LENGTH`.
    """
    if len(question) > MAX_QUESTION_LENGTH:
        raise ValueError(f"The question is longer than {MAX_QUESTION_LENGTH} characters")
    question = question.replace("\x00", "")
    vector = None
    if mode != "keyword":
        vector = str(await asyncio.to_thread(embedder.embed_query, question))
    params = {
        "question": question,
        "words": MAX_QUESTION_WORDS,
        "vector": vector,
        "keywords": mode != "vector",
        "source": source,
        "candidates": CANDIDATES,
    }
    async with await psycopg.AsyncConnection.connect(conninfo, row_factory=dict_row) as connection:
        cursor = await connection.execute(SEARCH, params)
        rows = await cursor.fetchall()
    results = []
    for row in rows:
        ranks = row.pop("vector_rank"), row.pop("keyword_rank")
        results.append(
            SearchResult(
                item=SchemaItem.model_validate(row),
                score=fused_score(ranks),
                vector_rank=ranks[0],
                keyword_rank=ranks[1],
            )
        )
    return sorted(results, key=lambda result: -result.score)[:limit]
