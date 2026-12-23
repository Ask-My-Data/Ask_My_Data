"""Hybrid search over `rag.schema_items`: vector similarity and keywords, fused by rank.

Rules and reasons: `docs/rag.md`.
"""

from pydantic import PositiveInt

from askmydata.harness.models import Record
from askmydata.rag.embeddings import Embedder
from askmydata.rag.hybrid_search import DEFAULT_LIMIT, Mode, hybrid_sql, ranked_rows
from askmydata.rag.schema_items import SchemaItem

SEARCH = hybrid_sql(
    "rag.schema_items",
    'i.source, i.kind, i.table_name AS "table", i.column_name AS "column", i.declared_in,'
    " i.content AS text",
    "i.source = %(source)s",
)


class SearchResult(Record):
    """A passage, its fused score and its rank in each search (`None`: not among its candidates)."""

    item: SchemaItem
    score: float
    vector_rank: PositiveInt | None = None
    keyword_rank: PositiveInt | None = None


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
    found = await ranked_rows(
        SEARCH,
        question,
        embedder,
        conninfo,
        scope_params={"source": source},
        limit=limit,
        mode=mode,
    )
    return [
        SearchResult(
            item=SchemaItem.model_validate(ranked.row),
            score=ranked.score,
            vector_rank=ranked.vector_rank,
            keyword_rank=ranked.keyword_rank,
        )
        for ranked in found
    ]
