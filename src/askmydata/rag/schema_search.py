"""Hybrid search over `rag.schema_items`: vector similarity and keywords, fused by rank.

Rules and reasons: `docs/rag.md`.
"""

import asyncio
from collections.abc import Sequence
from typing import Literal

import psycopg
from pydantic import PositiveInt

from askmydata.harness.models import Record
from askmydata.rag.embeddings import Embedder
from askmydata.rag.schema_index import SEARCH_TEXT
from askmydata.rag.schema_items import SchemaItem

RRF_K = 60
CANDIDATES = 50
DEFAULT_LIMIT = 5

VECTOR_RANKING = """
SELECT id FROM rag.schema_items WHERE source = %s
ORDER BY embedding <=> %s::vector, id LIMIT %s"""

QUESTION_LEXEMES = f"unnest(tsvector_to_array({SEARCH_TEXT.format('%s')}))"

KEYWORD_RANKING = f"""
SELECT i.id
FROM rag.schema_items AS i,
     to_tsquery('simple', array_to_string(
         ARRAY(SELECT quote_literal(lexeme) FROM {QUESTION_LEXEMES} AS lexeme), ' | '
     )) AS query
WHERE i.source = %s AND i.search @@ query
ORDER BY ts_rank_cd(i.search, query, 1) DESC, i.id LIMIT %s"""  # noqa: S608

ITEMS = """
SELECT id, source, kind, table_name, column_name, declared_in, content
FROM rag.schema_items WHERE id = ANY(%s)"""

Mode = Literal["hybrid", "vector", "keyword"]


class SearchResult(Record):
    """A passage, its fused score and its rank in each search (`None`: not among its candidates)."""

    item: SchemaItem
    score: float
    vector_rank: PositiveInt | None = None
    keyword_rank: PositiveInt | None = None


def fused_scores(rankings: Sequence[Sequence[int]]) -> dict[int, float]:
    """Reciprocal rank fusion: each ranking adds `1 / (RRF_K + rank)` to the ids it holds."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, item_id in enumerate(ranking, start=1):
            scores[item_id] = scores.get(item_id, 0.0) + 1 / (RRF_K + rank)
    return scores


async def search_schema(
    question: str,
    source: str,
    embedder: Embedder,
    conninfo: str,
    limit: int = DEFAULT_LIMIT,
    mode: Mode = "hybrid",
) -> list[SearchResult]:
    """The `limit` passages of `source` closest to `question`, best first.

    `mode` keeps only one of the two searches, to measure what each brings.
    """
    async with await psycopg.AsyncConnection.connect(conninfo) as connection:
        vector_ids: list[int] = []
        keyword_ids: list[int] = []
        if mode != "keyword":
            vector = await asyncio.to_thread(embedder.embed_query, question)
            vector_ids = await _ids(connection, VECTOR_RANKING, [source, str(vector), CANDIDATES])
        if mode != "vector":
            keyword_ids = await _ids(connection, KEYWORD_RANKING, [question, source, CANDIDATES])
        scores = fused_scores([vector_ids, keyword_ids])
        best = sorted(scores, key=lambda item_id: (-scores[item_id], item_id))[:limit]
        cursor = await connection.execute(ITEMS, [best])
        items = {row[0]: row[1:] for row in await cursor.fetchall()}
    return [
        SearchResult(
            item=_item(*items[item_id]),
            score=scores[item_id],
            vector_rank=_rank(vector_ids, item_id),
            keyword_rank=_rank(keyword_ids, item_id),
        )
        for item_id in best
    ]


async def _ids(connection: psycopg.AsyncConnection, sql: str, params: list[object]) -> list[int]:
    cursor = await connection.execute(sql, params)
    return [row[0] for row in await cursor.fetchall()]


def _rank(ranking: list[int], item_id: int) -> int | None:
    return ranking.index(item_id) + 1 if item_id in ranking else None


def _item(
    source: str, kind: str, table: str, column: str | None, declared_in: str | None, text: str
) -> SchemaItem:
    return SchemaItem.model_validate(
        {
            "source": source,
            "kind": kind,
            "table": table,
            "column": column,
            "declared_in": declared_in,
            "text": text,
        }
    )
