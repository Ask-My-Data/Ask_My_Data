import asyncio
from collections.abc import Callable

import psycopg
import pytest

from askmydata.rag import (
    Embedder,
    SearchResult,
    fused_score,
    index_conninfo,
    search_conninfo,
    search_schema,
)
from askmydata.rag.quality import QUESTIONS, recall, reciprocal_rank
from askmydata.rag.schema_search import DEFAULT_LIMIT, MAX_QUESTION_LENGTH, RRF_K, Mode

JOIN = "Join ecommerce.orders with ecommerce.customers"


def search(
    question: str,
    source: str,
    embedder: Embedder,
    limit: int = DEFAULT_LIMIT,
    mode: Mode = "hybrid",
) -> list[SearchResult]:
    return asyncio.run(
        search_schema(question, source, embedder, search_conninfo(), limit=limit, mode=mode)
    )


def found(results: list[SearchResult]) -> list[tuple[str, str, str | None]]:
    return [(r.item.kind, r.item.table, r.item.column) for r in results]


def test_fusion_adds_the_reciprocal_ranks_of_each_search() -> None:
    assert fused_score([2, 1]) == 1 / (RRF_K + 2) + 1 / (RRF_K + 1)
    assert fused_score([None, 3]) == 1 / (RRF_K + 3)
    assert fused_score([None, None]) == 0


def test_a_too_long_question_is_refused_before_any_work(
    embedder: Embedder, queries: list[str]
) -> None:
    with pytest.raises(ValueError, match="longer than"):
        asyncio.run(search_schema("x" * (MAX_QUESTION_LENGTH + 1), "any", embedder, conninfo=""))

    assert queries == []


def test_quality_measures_compare_found_tables_with_expected_ones() -> None:
    expected = frozenset({"shop.orders", "shop.customers"})

    assert recall(["shop.orders", "shop.orders", "shop.notes"], expected) == 0.5
    assert reciprocal_rank(["shop.notes", "shop.customers"], expected) == 0.5
    assert reciprocal_rank(["shop.notes"], expected) == 0.0


def test_quality_questions_only_expect_tables_of_the_datasets(dataset_tables: list[str]) -> None:
    assert set().union(*(tables for _, tables in QUESTIONS)) <= set(dataset_tables)


@pytest.mark.postgres
def test_results_are_ranked_passages_with_scores_and_provenance(
    index_postgres: Callable[[], int], source: str, embedder: Embedder
) -> None:
    index_postgres()

    results = search(JOIN, source, embedder, limit=3)

    assert found(results)[0] == ("join", "ecommerce.orders", "customer_id")
    assert results[0].item.declared_in == "PostgreSQL catalog"
    assert results[0].item.source == source
    assert len(results) == 3
    assert [r.score for r in results] == sorted((r.score for r in results), reverse=True)
    assert results[0].vector_rank == 1
    assert results[0].keyword_rank is not None


@pytest.mark.postgres
@pytest.mark.parametrize("mode", ["vector", "keyword"])
def test_one_search_alone_reports_only_its_ranks(
    index_postgres: Callable[[], int],
    source: str,
    embedder: Embedder,
    queries: list[str],
    mode: Mode,
) -> None:
    index_postgres()

    results = search(JOIN, source, embedder, mode=mode)

    assert found(results)[0] == ("join", "ecommerce.orders", "customer_id")
    assert queries == ([] if mode == "keyword" else [JOIN])
    assert all((r.vector_rank is None) == (mode == "keyword") for r in results)
    assert all((r.keyword_rank is None) == (mode == "vector") for r in results)


@pytest.mark.postgres
def test_keywords_match_parts_of_technical_names(
    index_postgres: Callable[[], int], source: str, embedder: Embedder
) -> None:
    index_postgres()

    results = search("consumption kwh", source, embedder, limit=1, mode="keyword")

    assert found(results) == [("column", "energy.readings", "consumption_kwh")]


@pytest.mark.postgres
def test_keywords_match_one_part_of_a_qualified_name(
    index_postgres: Callable[[], int], source: str, embedder: Embedder
) -> None:
    index_postgres()

    results = search("readings", source, embedder, mode="keyword")

    assert results
    assert {r.item.table for r in results} == {"energy.readings"}


@pytest.mark.postgres
@pytest.mark.parametrize(
    "question",
    [
        "",
        "'; DROP TABLE rag.schema_items; --",
        "a & !b | (c:*",
        "file.txt:5",
        "orders\x00customers",
        " ".join(f"w{n}" for n in range(300))[:MAX_QUESTION_LENGTH],
    ],
)
def test_any_question_is_only_data(
    index_postgres: Callable[[], int], source: str, embedder: Embedder, question: str
) -> None:
    count = index_postgres()

    search(question, source, embedder)

    with psycopg.connect(index_conninfo()) as connection:
        rows = connection.execute(
            "SELECT count(*) FROM rag.schema_items WHERE source = %s", [source]
        ).fetchone()
    assert rows == (count,)


@pytest.mark.postgres
def test_a_search_only_returns_passages_of_its_source(
    index_postgres: Callable[[], int], embedder: Embedder
) -> None:
    index_postgres()

    assert search(JOIN, "another-source", embedder) == []


@pytest.mark.postgres
def test_the_search_account_cannot_change_the_index(
    index_postgres: Callable[[], int], source: str
) -> None:
    index_postgres()

    with (
        psycopg.connect(search_conninfo()) as connection,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        connection.execute("BEGIN READ WRITE")
        connection.execute("DELETE FROM rag.schema_items WHERE source = %s", [source])
