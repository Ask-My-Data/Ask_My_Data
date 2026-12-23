"""Hybrid search shared by the schema and the business documentation: vector similarity and
keywords, fused by rank.

Rules and reasons: `docs/rag.md`.
"""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

import psycopg
from psycopg.rows import dict_row

from askmydata.rag.embeddings import Embedder

RRF_K = 60
CANDIDATES = 50
DEFAULT_LIMIT = 5
MAX_QUESTION_LENGTH = 1000
MAX_QUESTION_WORDS = 64

SEARCH_TEXT = "to_tsvector('simple', translate({}, '._', '  '))"

Mode = Literal["hybrid", "vector", "keyword"]

Row = dict[str, Any]


@dataclass(frozen=True)
class Ranked:
    """A row found by the search, its fused score and its rank in each search (`None`: not among
    its candidates)."""

    row: Row
    score: float
    vector_rank: int | None
    keyword_rank: int | None


def hybrid_sql(table: str, columns: str, scope: str) -> str:
    """The search over `table`, selecting `columns` of its rows `i` that match `scope`.

    `table`, `columns` and `scope` are constants of the code, never input.
    """
    return f"""
WITH question AS (
    SELECT to_tsquery('simple', string_agg(quote_literal(lexeme), ' | ')) AS query
    FROM (
        SELECT lexeme FROM unnest(tsvector_to_array({SEARCH_TEXT.format("%(question)s")})) AS lexeme
        LIMIT %(words)s
    ) AS words
),
vector_ranking AS (
    SELECT id, row_number() OVER (ORDER BY embedding <=> %(vector)s::vector, id) AS rank
    FROM {table} AS i
    WHERE {scope} AND %(vector)s::vector IS NOT NULL
    ORDER BY rank LIMIT %(candidates)s
),
keyword_ranking AS (
    SELECT i.id, row_number() OVER (ORDER BY ts_rank_cd(i.search, q.query, 1) DESC, i.id) AS rank
    FROM {table} AS i, question AS q
    WHERE {scope} AND %(keywords)s AND i.search @@ q.query
    ORDER BY rank LIMIT %(candidates)s
)
SELECT {columns}, v.rank AS vector_rank, k.rank AS keyword_rank
FROM vector_ranking AS v
FULL JOIN keyword_ranking AS k USING (id)
JOIN {table} AS i USING (id)
ORDER BY id"""  # noqa: S608


def fused_score(ranks: Iterable[int | None]) -> float:
    """Reciprocal rank fusion: each search that found the passage adds `1 / (RRF_K + rank)`."""
    return sum(1 / (RRF_K + rank) for rank in ranks if rank is not None)


async def ranked_rows(
    sql: str,
    question: str,
    embedder: Embedder,
    conninfo: str,
    scope_params: Row,
    limit: int,
    mode: Mode,
) -> list[Ranked]:
    """The `limit` rows of `sql` closest to `question`, best first, with their fused score.

    `scope_params` holds the parameters of the scope of `sql`. Raises `ValueError` when the
    question is longer than `MAX_QUESTION_LENGTH`.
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
        "candidates": CANDIDATES,
        **scope_params,
    }
    async with await psycopg.AsyncConnection.connect(conninfo, row_factory=dict_row) as connection:
        cursor = await connection.execute(sql, params)
        rows = await cursor.fetchall()
    ranked = []
    for row in rows:
        ranks = row.pop("vector_rank"), row.pop("keyword_rank")
        ranked.append(Ranked(row, fused_score(ranks), *ranks))
    return sorted(ranked, key=lambda found: -found.score)[:limit]
