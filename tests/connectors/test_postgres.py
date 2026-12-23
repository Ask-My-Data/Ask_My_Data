import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.types.json import set_json_loads

from askmydata.connectors import (
    ConnectorError,
    ConnectorLimits,
    CsvConnector,
    PostgresConnector,
    QueryResult,
    Schema,
)
from askmydata.connectors import postgres as module
from askmydata.connectors.base import DEFAULT_LIMITS
from askmydata.sql import SQLValidationError

pytestmark = pytest.mark.postgres

DATA = Path("data")
ENDLESS = "SELECT count(*) FROM ecommerce.orders a, ecommerce.orders b, ecommerce.orders c"
OTHER_QUERIES = "FROM pg_stat_activity WHERE usename = current_user AND pid <> pg_backend_pid()"


def with_source[T](
    use: Callable[[PostgresConnector], Awaitable[T]],
    limits: ConnectorLimits = DEFAULT_LIMITS,
    conninfo: str = "",
) -> T:
    async def scenario() -> T:
        connector = await PostgresConnector.open(conninfo, limits)
        try:
            return await use(connector)
        finally:
            await connector.aclose()

    return asyncio.run(scenario())


def run(sql: str, limits: ConnectorLimits = DEFAULT_LIMITS, conninfo: str = "") -> QueryResult:
    return with_source(lambda connector: connector.execute(sql), limits, conninfo)


@pytest.fixture
def unchecked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Runs queries without `validate_query`, to test the barriers behind it."""
    monkeypatch.setattr(module, "validate_query", lambda *_: None)


@pytest.fixture
def failing_json_loads() -> Iterator[None]:
    def recursion_error(_: str | bytes) -> object:
        raise RecursionError

    set_json_loads(recursion_error)
    yield
    set_json_loads(json.loads)


@pytest.fixture(autouse=True)
def no_query_left() -> Iterator[None]:
    yield
    with psycopg.connect(autocommit=True) as connection:
        connection.execute(f"SELECT pg_cancel_backend(pid) {OTHER_QUERIES} AND state = 'active'")


async def active_queries() -> list[str]:
    async with await psycopg.AsyncConnection.connect() as connection:
        cursor = await connection.execute(f"SELECT query {OTHER_QUERIES} AND state = 'active'")
        return [row[0] for row in await cursor.fetchall()]


def test_tables_have_the_same_qualified_names_as_in_the_schema_files(
    dataset_tables: list[str],
) -> None:
    async def use(connector: PostgresConnector) -> list[str]:
        return [table.name for table in (await connector.schema()).tables]

    assert sorted(with_source(use)) == dataset_tables


def test_columns_and_keys_are_read() -> None:
    async def use(connector: PostgresConnector) -> dict[str, Any]:
        return {table.name: table for table in (await connector.schema()).tables}

    orders = with_source(use)["ecommerce.orders"]

    assert [(c.name, c.data_type, c.nullable) for c in orders.columns][:3] == [
        ("order_id", "integer", False),
        ("customer_id", "integer", False),
        ("order_date", "date", False),
    ]
    assert orders.primary_key == ("order_id",)
    assert [(k.column, k.references_table, k.references_column) for k in orders.foreign_keys] == [
        ("customer_id", "ecommerce.customers", "customer_id")
    ]


def test_csv_files_have_the_same_keys_and_required_columns_as_postgresql() -> None:
    async def csv_schema() -> Schema:
        connector = await CsvConnector.open(DATA)
        try:
            return await connector.schema()
        finally:
            await connector.aclose()

    def keys(schema: Schema) -> dict[str, object]:
        return {
            table.name: (
                table.primary_key,
                sorted(
                    (k.column, k.references_table, k.references_column) for k in table.foreign_keys
                ),
                [(column.name, column.nullable) for column in table.columns],
            )
            for table in schema.tables
        }

    postgres = with_source(lambda connector: connector.schema())

    assert keys(asyncio.run(csv_schema())) == keys(postgres)


def test_a_query_returns_plain_json_values() -> None:
    result = run("SELECT * FROM ecommerce.orders ORDER BY order_id LIMIT 1")

    assert result.columns == ("order_id", "customer_id", "order_date", "status", "channel")
    assert result.rows == ((1, 35, "2024-01-01", "delivered", "web"),)
    assert not result.truncated


def test_nan_in_a_column_becomes_none() -> None:
    sql = "SELECT consumption_kwh FROM energy.readings WHERE consumption_kwh = 'NaN'"

    result = run(sql)

    assert result.rows
    assert all(row == (None,) for row in result.rows)


def test_non_finite_numbers_become_none_and_decimals_stay_exact() -> None:
    sql = (
        "SELECT 'NaN'::real, 'Infinity'::double precision, '-Infinity'::numeric,"
        " ARRAY['NaN'::float8, 1.5], sum(x), 0.1234567890123456789::numeric"
        " FROM (VALUES (1.10), (2.20)) AS v(x)"
    )

    assert run(sql).rows == ((None, None, None, [None, 1.5], 3.3, "0.1234567890123456789"),)


def test_results_are_cut_at_max_rows_and_say_so() -> None:
    async def use(connector: PostgresConnector) -> tuple[QueryResult, QueryResult]:
        sql = "SELECT order_id FROM ecommerce.orders ORDER BY order_id"
        return await connector.execute(sql), await connector.execute(f"{sql} LIMIT 3")

    cut, complete = with_source(use, ConnectorLimits(max_rows=3))

    assert (cut.rows, cut.truncated) == (((1,), (2,), (3,)), True)
    assert (len(complete.rows), complete.truncated) == (3, False)


def test_a_huge_result_is_cut_on_the_server_not_after_loading_it() -> None:
    sql = "SELECT a.order_id FROM ecommerce.orders a, ecommerce.orders b, ecommerce.orders c"
    start = time.perf_counter()

    result = run(sql, ConnectorLimits(max_rows=10))

    assert (len(result.rows), result.truncated) == (10, True)
    assert time.perf_counter() - start < 2


def test_results_are_cut_before_passing_the_size_limit() -> None:
    sql = "SELECT order_id, status FROM ecommerce.orders ORDER BY order_id"

    result = run(sql, ConnectorLimits(max_result_chars=100))

    assert result.truncated
    assert 0 < len(result.rows) < 10
    assert len(json.dumps(result.rows)) <= 100


def test_large_rows_stop_the_fetch_at_the_size_limit_without_loading_the_rest() -> None:
    sql = "SELECT array_fill(1::numeric, ARRAY[20000]) FROM ecommerce.orders LIMIT 1001"
    start = time.perf_counter()

    result = run(sql)

    assert (len(result.rows), result.truncated) == (1, True)
    assert time.perf_counter() - start < 1.5


def test_types_without_a_json_form_are_returned_as_their_postgresql_text() -> None:
    sql = "SELECT 1::money, point(1, 2), '<a/>'::xml, ROW(1, 'a')"

    assert run(sql).rows == (("$1.00", "(1,2)", "<a/>", ["1", "a"]),)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1; SELECT 2",
        "SELECT * FROM pg_catalog.pg_authid",
        "SELECT current_setting('data_directory')",
        "SELECT * FROM orders",
    ],
)
def test_queries_are_validated_before_running(sql: str) -> None:
    with pytest.raises(SQLValidationError):
        run(sql)


@pytest.mark.usefixtures("unchecked")
def test_several_statements_are_refused_by_the_server() -> None:
    with pytest.raises(ConnectorError, match="multiple commands"):
        run("SELECT 1; SET TRANSACTION READ WRITE")


@pytest.mark.usefixtures("unchecked")
def test_each_query_runs_in_a_read_only_transaction_whatever_the_session_default() -> None:
    sql = "SELECT current_setting('transaction_read_only')"

    result = run(sql, conninfo="options='-c default_transaction_read_only=off'")

    assert result.rows == (("on",),)


@pytest.mark.usefixtures("unchecked")
def test_each_query_runs_in_utc_whatever_the_session_time_zone() -> None:
    sql = "SELECT current_setting('TimeZone'), extract(timezone FROM now())"

    result = run(sql, conninfo="options='-c TimeZone=Europe/Paris'")

    assert result.rows == (("UTC", 0),)


@pytest.mark.usefixtures("unchecked")
def test_session_state_is_discarded_before_a_connection_is_reused() -> None:
    async def use(connector: PostgresConnector) -> QueryResult:
        await connector.execute("SELECT pg_advisory_lock(42)")
        return await connector.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()"
        )

    assert with_source(use, ConnectorLimits(pool_size=1)).rows == ((0,),)


def test_queries_run_in_parallel() -> None:
    async def use(connector: PostgresConnector) -> list[QueryResult]:
        queries = [f"SELECT {n}, count(*) FROM hr.employees" for n in range(20)]
        return await asyncio.gather(*(connector.execute(sql) for sql in queries))

    results = with_source(use)
    employees = len((DATA / "hr" / "employees.csv").read_text().splitlines()) - 1

    assert [result.rows for result in results] == [((n, employees),) for n in range(20)]


def test_cancelling_a_query_cancels_it_on_the_server() -> None:
    async def use(connector: PostgresConnector) -> tuple[float, list[str]]:
        start = time.perf_counter()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(connector.execute(ENDLESS), 0.5)
        return time.perf_counter() - start, await active_queries()

    elapsed, still_running = with_source(use)

    assert elapsed < 2
    assert still_running == []


def test_a_query_over_the_timeout_is_stopped_by_the_server() -> None:
    async def use(connector: PostgresConnector) -> tuple[float, list[str]]:
        start = time.perf_counter()
        with pytest.raises(ConnectorError, match=r"ran longer than 0\.3 seconds"):
            await connector.execute(ENDLESS)
        return time.perf_counter() - start, await active_queries()

    elapsed, still_running = with_source(use, ConnectorLimits(query_timeout=0.3))

    assert elapsed < module.SERVER_TIMEOUT_GRACE
    assert still_running == []


def test_the_timeout_survives_the_reset_of_a_reused_connection() -> None:
    async def use(connector: PostgresConnector) -> float:
        await connector.execute("SELECT 1")
        start = time.perf_counter()
        with pytest.raises(ConnectorError, match="ran longer than"):
            await connector.execute(ENDLESS)
        return time.perf_counter() - start

    limits = ConnectorLimits(pool_size=1, query_timeout=0.3)

    assert with_source(use, limits) < module.SERVER_TIMEOUT_GRACE


def test_a_connection_whose_cancel_failed_is_closed_and_the_server_still_stops_the_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def lost_cancel(*_: object, **__: object) -> None:
        pass

    monkeypatch.setattr(psycopg.AsyncConnection, "cancel_safe", lost_cancel)

    async def use(connector: PostgresConnector) -> tuple[list[str], list[str], QueryResult]:
        query = asyncio.create_task(connector.execute(ENDLESS))
        await asyncio.sleep(0.3)
        query.cancel()
        await asyncio.sleep(0)
        query.cancel()
        with pytest.raises(asyncio.CancelledError):
            await query
        after_cancel = await active_queries()
        async with asyncio.timeout(3):
            while await active_queries():
                await asyncio.sleep(0.05)
        return after_cancel, await active_queries(), await connector.execute("SELECT 1")

    limits = ConnectorLimits(pool_size=1, query_timeout=0.5)
    after_cancel, after_timeout, next_result = with_source(use, limits)

    assert after_cancel
    assert after_timeout == []
    assert next_result.rows == ((1,),)


def test_closing_cancels_running_queries() -> None:
    async def scenario() -> list[str]:
        connector = await PostgresConnector.open()
        query = asyncio.create_task(connector.execute(ENDLESS))
        await asyncio.sleep(0.5)
        await asyncio.wait_for(connector.aclose(), 2)
        with pytest.raises(ConnectorError, match="source is closed"):
            await query
        return await active_queries()

    assert asyncio.run(scenario()) == []


def test_closing_cancels_a_query_started_while_closing() -> None:
    async def scenario() -> list[str]:
        connector = await PostgresConnector.open()
        first = asyncio.create_task(connector.execute(ENDLESS))
        await asyncio.sleep(0.5)
        second = asyncio.create_task(connector.execute(ENDLESS))
        await asyncio.wait_for(connector.aclose(), 2)
        await asyncio.wait_for(asyncio.gather(first, second, return_exceptions=True), 2)
        return await active_queries()

    assert asyncio.run(scenario()) == []


def test_cancelling_twice_still_raises_cancelled_error() -> None:
    async def use(connector: PostgresConnector) -> None:
        query = asyncio.create_task(connector.execute(ENDLESS))
        await asyncio.sleep(0.5)
        query.cancel()
        await asyncio.sleep(0)
        query.cancel()
        with pytest.raises(asyncio.CancelledError):
            await query

    with_source(use)


def test_a_full_pool_says_the_source_is_busy() -> None:
    async def use(connector: PostgresConnector) -> None:
        running = asyncio.create_task(connector.execute(ENDLESS))
        await asyncio.sleep(0.3)
        with pytest.raises(ConnectorError, match="free"):
            await connector.execute("SELECT 1")
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)

    with_source(use, ConnectorLimits(pool_size=1, connect_timeout=0.3))


def test_closing_refuses_later_queries() -> None:
    async def scenario() -> None:
        connector = await PostgresConnector.open()
        await connector.aclose()
        with pytest.raises(ConnectorError, match="closed"):
            await connector.execute("SELECT 1")

    asyncio.run(scenario())


def test_server_errors_keep_only_the_server_message() -> None:
    with pytest.raises(ConnectorError) as error:
        run("SELECT 'x'::integer")

    assert str(error.value) == 'invalid input syntax for type integer: "x"'


def test_connection_errors_do_not_reveal_connection_settings() -> None:
    with pytest.raises(ConnectorError) as error:
        asyncio.run(
            PostgresConnector.open("password=wrong-password", ConnectorLimits(connect_timeout=0.2))
        )

    assert str(error.value) == module.CANNOT_CONNECT


def test_a_value_nested_too_deeply_becomes_a_connector_error() -> None:
    nested = "[" * 200 + "]" * 200

    with pytest.raises(ConnectorError, match="nested deeper"):
        run(f"SELECT '{nested}'::jsonb")


@pytest.mark.usefixtures("failing_json_loads")
def test_a_recursion_error_of_the_driver_becomes_a_connector_error() -> None:
    with pytest.raises(ConnectorError, match="nested too deeply"):
        run("SELECT '[]'::jsonb")
