"""Hybrid search over `rag.business_chunks`, the same as over the schema (`hybrid_search`).

Every dataset's documents are searched: a definition holds whatever source answers the question.
Rules and reasons: `docs/rag.md`.
"""

from pydantic import PositiveInt

from askmydata.harness.models import Record
from askmydata.rag.business_chunks import BusinessChunk
from askmydata.rag.embeddings import Embedder
from askmydata.rag.hybrid_search import DEFAULT_LIMIT, Mode, hybrid_sql, ranked_rows

SEARCH = hybrid_sql(
    "rag.business_chunks",
    "i.source, i.document, i.location, i.term, i.content AS text",
    "TRUE",
)


class BusinessSearchResult(Record):
    """A chunk, its fused score and its rank in each search (`None`: not among its candidates)."""

    chunk: BusinessChunk
    score: float
    vector_rank: PositiveInt | None = None
    keyword_rank: PositiveInt | None = None


async def search_business_docs(
    question: str,
    embedder: Embedder,
    conninfo: str,
    limit: int = DEFAULT_LIMIT,
    mode: Mode = "hybrid",
) -> list[BusinessSearchResult]:
    """The `limit` chunks closest to `question`, best first.

    Raises `ValueError` when the question is longer than `MAX_QUESTION_LENGTH`.
    """
    found = await ranked_rows(
        SEARCH, question, embedder, conninfo, scope_params={}, limit=limit, mode=mode
    )
    return [
        BusinessSearchResult(
            chunk=BusinessChunk.model_validate(ranked.row),
            score=ranked.score,
            vector_rank=ranked.vector_rank,
            keyword_rank=ranked.keyword_rank,
        )
        for ranked in found
    ]
