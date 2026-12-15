"""The deterministic checks of the validator (#20): each one accepts a sound result and flags its
own problem, without any model."""

import pytest
from pydantic import JsonValue

from askmydata.agents.contracts import DataContext, ExecutedQuery, ValidatorInput
from askmydata.agents.validator import Finding, run_checks
from askmydata.connectors import Column, QueryResult, Table

ORDERS = Table(
    name="ecommerce.orders",
    columns=(
        Column(name="customer_id", data_type="INTEGER"),
        Column(name="status", data_type="TEXT"),
    ),
)
SQL = "SELECT count(DISTINCT customer_id) AS n FROM ecommerce.orders WHERE status = 'delivered'"


def request(
    sql: str = SQL,
    rows: tuple[tuple[JsonValue, ...], ...] = ((812,),),
    truncated: bool = False,
) -> ValidatorInput:
    columns = tuple(f"c{i}" for i in range(len(rows[0]))) if rows else ("n",)
    result = QueryResult(columns=columns, rows=rows, truncated=truncated)
    return ValidatorInput(
        question="How many customers had a delivered order?",
        task="Count the customers with a delivered order.",
        context=DataContext(data_source="ecommerce", tables=(ORDERS,)),
        query=ExecutedQuery(sql=sql, result=result),
        analysis="812 customers had a delivered order.",
    )


def checks(found: tuple[Finding, ...]) -> list[tuple[str, str]]:
    return [(finding.check, finding.severity) for finding in found]


# The id is not "postgres": that keyword marks tests needing the Compose database.
@pytest.mark.parametrize("dialect", ["duckdb", "postgres"], ids=["duckdb", "pg"])
def test_a_sound_result_has_no_finding(dialect: str) -> None:
    assert run_checks(request(), dialect) == ()


def test_a_cte_over_a_discovered_table_is_accepted() -> None:
    sql = "WITH d AS (SELECT customer_id FROM ecommerce.orders) SELECT count(*) FROM d"

    assert run_checks(request(sql), "duckdb") == ()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count(*) FROM ecommerce.customers",  # not found by discovery
        "SELECT count(*) FROM orders",  # not in the form the schema gives
        "SELECT count(*) FROM ecommerce.orders o JOIN ecommerce.order_items i USING (order_id)",
        "DELETE FROM ecommerce.orders",
        "SELECT count(*) FROM ecommerce.orders; SELECT 1",
        "SELEC count(*) FROM",
    ],
)
def test_a_query_outside_the_discovered_tables_is_invalid(sql: str) -> None:
    [finding] = run_checks(request(sql), "duckdb")

    assert (finding.check, finding.severity) == ("tables", "invalid")
    assert finding.reason.startswith("The query is not a read query over the discovered tables")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 123456 AS revenue",
        "WITH x AS (SELECT 812 AS n) SELECT n FROM x",
        "SELECT * FROM (VALUES (1), (2)) AS t(n)",
        "SELECT 1 UNION ALL SELECT 2",
    ],
)
@pytest.mark.parametrize("dialect", ["duckdb", "postgres"], ids=["duckdb", "pg"])
def test_a_query_that_reads_no_table_is_invalid(sql: str, dialect: str) -> None:
    [finding] = run_checks(request(sql), dialect)

    assert (finding.check, finding.severity) == ("no_table", "invalid")
    assert finding.reason == "The query reads no table: its result does not come from the data."


def test_a_table_read_in_a_subquery_counts() -> None:
    sql = "SELECT (SELECT count(*) FROM ecommerce.orders) AS n"

    assert run_checks(request(sql), "duckdb") == ()


def test_the_rejected_table_is_named_in_the_reason() -> None:
    [finding] = run_checks(request("SELECT count(*) FROM ecommerce.customers"), "duckdb")

    assert "ecommerce.customers" in finding.reason


def test_an_empty_result_is_uncertain() -> None:
    assert checks(run_checks(request(rows=()), "duckdb")) == [("empty", "uncertain")]


@pytest.mark.parametrize("rows", [((None,),), ((None, None), (None, None))])
def test_a_result_of_only_nulls_is_uncertain(rows: tuple[tuple[JsonValue, ...], ...]) -> None:
    assert checks(run_checks(request(rows=rows), "duckdb")) == [("all_null", "uncertain")]


def test_some_nulls_among_values_are_not_a_finding() -> None:
    assert run_checks(request(rows=((None, 3), ("web", None))), "duckdb") == ()


def test_a_truncated_result_is_uncertain_and_says_where_it_was_cut() -> None:
    rows = tuple((i,) for i in range(1000))

    [finding] = run_checks(request(rows=rows, truncated=True), "duckdb")

    assert (finding.check, finding.severity) == ("truncated", "uncertain")
    assert "1000 rows" in finding.reason
    assert "(rows or size)" in finding.reason


def test_findings_come_in_a_fixed_order() -> None:
    sql = "SELECT count(*) FROM ecommerce.customers"

    found = run_checks(request(sql, rows=(), truncated=True), "duckdb")

    assert checks(found) == [
        ("tables", "invalid"),
        ("empty", "uncertain"),
        ("truncated", "uncertain"),
    ]
