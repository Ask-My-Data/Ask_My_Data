import asyncio
import hashlib
import os
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import closing
from pathlib import Path

import pytest

from askmydata.connectors import (
    Capabilities,
    Connector,
    ConnectorError,
    ConnectorLimits,
    CsvConnector,
    ForeignKey,
    QueryResult,
    QueryTimeoutError,
    SqliteConnector,
    Table,
)
from askmydata.connectors.base import DEFAULT_LIMITS
from askmydata.connectors.sqlite import _connect
from askmydata.sql import SQLValidationError

DATA = Path("data")
ENDLESS = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n"
JOIN = (
    "SELECT c.customer_id, count(o.order_id) AS orders FROM ecommerce.customers AS c"
    " JOIN ecommerce.orders AS o ON o.customer_id = c.customer_id"
    " GROUP BY c.customer_id ORDER BY orders DESC, c.customer_id LIMIT 5"
)


@pytest.fixture(scope="module")
def connector(sqlite_files: dict[str, Path]) -> Iterator[SqliteConnector]:
    connector = asyncio.run(SqliteConnector.open(sqlite_files["ecommerce"]))
    yield connector
    asyncio.run(connector.aclose())


def run(connector: SqliteConnector, sql: str) -> QueryResult:
    return asyncio.run(connector.execute(sql))


def unchecked(connector: SqliteConnector, sql: str) -> QueryResult:
    """Runs `sql` without `validate_query`, to test the barriers behind it."""
    return connector._run(sql, threading.Event())


def with_source[T](
    path: Path,
    use: Callable[[SqliteConnector], Awaitable[T]],
    limits: ConnectorLimits = DEFAULT_LIMITS,
) -> T:
    async def scenario() -> T:
        connector = await SqliteConnector.open(path, limits)
        try:
            return await use(connector)
        finally:
            await connector.aclose()

    return asyncio.run(scenario())


def write_database(path: Path, *statements: str) -> Path:
    with closing(sqlite3.connect(path)) as connection, connection:
        for statement in statements:
            connection.execute(statement)
    return path


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_connector_has_the_common_interface(connector: SqliteConnector) -> None:
    source: Connector = connector
    assert source.capabilities.dialect == "sqlite"


def test_the_files_expose_the_qualified_names_of_the_datasets(
    sqlite_files: dict[str, Path], dataset_tables: list[str]
) -> None:
    async def names(connector: SqliteConnector) -> list[str]:
        return [table.name for table in (await connector.schema()).tables]

    tables = [name for path in sqlite_files.values() for name in with_source(path, names)]

    assert sorted(tables) == dataset_tables


def test_the_schema_matches_the_csv_source_with_its_keys(sqlite_files: dict[str, Path]) -> None:
    async def schema(connector: SqliteConnector | CsvConnector) -> dict[str, object]:
        return {
            table.name: (
                [(column.name, column.data_type) for column in table.columns],
                table.primary_key,
                table.foreign_keys,
            )
            for table in (await connector.schema()).tables
        }

    async def csv_schema() -> dict[str, object]:
        csv = await CsvConnector.open(DATA)
        try:
            return await schema(csv)
        finally:
            await csv.aclose()

    sqlite_tables: dict[str, object] = {}
    for path in sqlite_files.values():
        sqlite_tables |= with_source(path, schema)

    assert sqlite_tables == asyncio.run(csv_schema())


def test_a_query_returns_the_same_rows_as_the_csv_source(connector: SqliteConnector) -> None:
    async def csv_rows() -> QueryResult:
        csv = await CsvConnector.open(DATA)
        try:
            return await csv.execute(JOIN)
        finally:
            await csv.aclose()

    result = run(connector, JOIN)

    assert result == asyncio.run(csv_rows())
    assert result.columns == ("customer_id", "orders")
    assert all(isinstance(value, int) for row in result.rows for value in row)


def test_results_are_cut_at_max_rows_and_say_so(sqlite_files: dict[str, Path]) -> None:
    result = with_source(
        sqlite_files["ecommerce"],
        lambda c: c.execute("SELECT order_id FROM ecommerce.orders"),
        ConnectorLimits(max_rows=3),
    )

    assert len(result.rows) == 3
    assert result.truncated


def test_results_are_cut_before_passing_the_size_limit(sqlite_files: dict[str, Path]) -> None:
    result = with_source(
        sqlite_files["ecommerce"],
        lambda c: c.execute("SELECT * FROM ecommerce.customers"),
        ConnectorLimits(max_result_chars=500),
    )

    assert 0 < len(result.rows) < 10
    assert result.truncated


@pytest.mark.parametrize(
    "sql",
    [
        "ATTACH DATABASE 'x.sqlite' AS x",
        "PRAGMA ecommerce.table_info(orders)",
        "SELECT * FROM sqlite_master",
        "SELECT * FROM ecommerce.sqlite_schema",
        "SELECT load_extension('x')",
        "SELECT fts3_tokenizer('simple')",
        "INSERT INTO ecommerce.orders (order_id) VALUES (1)",
        "SELECT * FROM ecommerce.missing",
    ],
)
def test_queries_are_validated_before_running(connector: SqliteConnector, sql: str) -> None:
    with pytest.raises(SQLValidationError):
        run(connector, sql)


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO ecommerce.orders (order_id) VALUES (-1)",
        "UPDATE ecommerce.orders SET status = 'x'",
        "DELETE FROM ecommerce.orders",
        "DROP TABLE ecommerce.orders",
        "CREATE TEMP TABLE t (a)",
        "CREATE TEMP VIEW v AS SELECT 1",
        "ATTACH DATABASE ':memory:' AS other",
        "DETACH DATABASE ecommerce",
        "PRAGMA query_only = OFF",
        "PRAGMA ecommerce.table_info(orders)",
        "SELECT * FROM ecommerce.sqlite_schema",
        "SELECT * FROM sqlite_temp_schema",
        "SELECT load_extension('x')",
        "SELECT FTS3_TOKENIZER('simple')",
        "VACUUM ecommerce INTO 'copy.sqlite'",
    ],
)
def test_the_database_refuses_anything_but_reading_even_without_validation(
    connector: SqliteConnector, sqlite_files: dict[str, Path], sql: str
) -> None:
    before = digest(sqlite_files["ecommerce"])

    with pytest.raises(ConnectorError):
        unchecked(connector, sql)

    assert digest(sqlite_files["ecommerce"]) == before


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("INSERT INTO ecommerce.orders (order_id) VALUES (-1)", "readonly"),
        ("ATTACH DATABASE ':memory:' AS other", "too many attached databases"),
    ],
)
def test_the_connection_cannot_write_or_attach_even_without_the_authorizer(
    sqlite_files: dict[str, Path], sql: str, message: str
) -> None:
    path = sqlite_files["ecommerce"]
    before = digest(path)

    with (
        closing(_connect(path.absolute(), "ecommerce")) as connection,
        pytest.raises(sqlite3.OperationalError, match=message),
    ):
        connection.execute(sql)

    assert digest(path) == before


def test_a_huge_value_is_refused(connector: SqliteConnector) -> None:
    with pytest.raises(ConnectorError, match="too big"):
        run(connector, "SELECT length(randomblob(20000000))")


def test_a_query_over_the_timeout_is_stopped_in_sqlite(sqlite_files: dict[str, Path]) -> None:
    started = time.monotonic()

    with pytest.raises(QueryTimeoutError):
        with_source(
            sqlite_files["ecommerce"],
            lambda c: c.execute(ENDLESS),
            ConnectorLimits(query_timeout=0.3),
        )

    assert time.monotonic() - started < 5


def test_cancelling_a_query_stops_it_in_sqlite(connector: SqliteConnector) -> None:
    async def scenario() -> None:
        task = asyncio.create_task(connector.execute(ENDLESS))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not connector._running

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


def test_a_query_that_starts_after_it_was_stopped_ends_at_once(connector: SqliteConnector) -> None:
    stop = threading.Event()
    stop.set()

    with pytest.raises(ConnectorError, match="interrupted"):
        connector._run(ENDLESS, stop)


def test_closing_stops_running_queries_and_refuses_later_ones(
    sqlite_files: dict[str, Path],
) -> None:
    async def scenario() -> None:
        connector = await SqliteConnector.open(sqlite_files["ecommerce"])
        task = asyncio.create_task(connector.execute(ENDLESS))
        await asyncio.sleep(0.2)
        await connector.aclose()
        with pytest.raises(ConnectorError):
            await task
        with pytest.raises(ConnectorError, match="closed"):
            await connector.execute("SELECT 1")

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


def test_queries_run_in_parallel(connector: SqliteConnector) -> None:
    queries = [f"SELECT count(*) FROM ecommerce.orders WHERE order_id > {n}" for n in range(5)]

    async def scenario() -> list[QueryResult]:
        return await asyncio.gather(*(connector.execute(sql) for sql in queries))

    results = asyncio.run(scenario())

    assert results == [run(connector, sql) for sql in queries]
    assert len({result.rows for result in results}) == 5


def test_driver_errors_become_connector_errors(connector: SqliteConnector) -> None:
    with pytest.raises(ConnectorError, match="no such column"):
        run(connector, "SELECT missing FROM ecommerce.orders")


def test_keys_types_and_required_columns_are_read(tmp_path: Path) -> None:
    path = write_database(
        tmp_path / "shop.sqlite",
        "CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, city)",
        "CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers)",
    )

    async def tables(connector: SqliteConnector) -> dict[str, Table]:
        return {t.name: t for t in (await connector.schema()).tables}

    customers, orders = with_source(path, tables).values()

    assert orders.foreign_keys == (
        ForeignKey(column="customer_id", references_table="shop.customers", references_column="id"),
    )
    assert customers.primary_key == ("id",)
    assert [(c.name, c.data_type, c.nullable) for c in customers.columns] == [
        ("id", "INTEGER", True),
        ("name", "TEXT", False),
        ("city", "ANY", True),
    ]


@pytest.mark.parametrize(
    ("name", "statements", "message"),
    [
        ("Shop.sqlite", ["CREATE TABLE t (a)"], "Invalid name in Shop.sqlite"),
        ("main.sqlite", ["CREATE TABLE t (a)"], "Reserved file name"),
        ("shop.sqlite", [], "No table found"),
        ("shop.sqlite", ["CREATE TABLE Orders (a)"], "Invalid name in shop.sqlite, table Orders"),
        ("shop.sqlite", ['CREATE TABLE t ("a\nb")'], "control character"),
        (
            "shop.sqlite",
            ['CREATE TABLE t (a REFERENCES "T x")'],
            "Invalid name in shop.sqlite, table t",
        ),
        (
            "shop.sqlite",
            ["CREATE TABLE a (x)", "CREATE TABLE b (y REFERENCES a)"],
            "Invalid foreign key in shop.sqlite, table b",
        ),
        (
            "shop.sqlite",
            ["CREATE TABLE a (x PRIMARY KEY)", 'CREATE TABLE b (y REFERENCES a ("x\nz"))'],
            "Invalid foreign key in shop.sqlite, table b: control character",
        ),
    ],
)
def test_bad_sources_are_refused(
    tmp_path: Path, name: str, statements: list[str], message: str
) -> None:
    path = write_database(tmp_path / name, *statements)

    with pytest.raises(ConnectorError, match=message):
        asyncio.run(SqliteConnector.open(path))


def test_a_database_in_wal_mode_is_refused(tmp_path: Path) -> None:
    path = write_database(tmp_path / "shop.sqlite", "PRAGMA journal_mode=WAL", "CREATE TABLE t (a)")

    with pytest.raises(ConnectorError, match="shop.sqlite is in WAL mode: convert it"):
        asyncio.run(SqliteConnector.open(path))


def test_reading_writes_nothing_next_to_the_file(tmp_path: Path) -> None:
    path = write_database(
        tmp_path / "shop.sqlite", "CREATE TABLE t (a)", "INSERT INTO t VALUES (1)"
    )

    async def rows(connector: SqliteConnector) -> QueryResult:
        return await connector.execute("SELECT a FROM shop.t")

    assert with_source(path, rows).rows == ((1,),)
    assert [file.name for file in tmp_path.iterdir()] == ["shop.sqlite"]


def test_a_writer_holding_the_file_does_not_block_reading(tmp_path: Path) -> None:
    path = write_database(
        tmp_path / "shop.sqlite", "CREATE TABLE t (a)", "INSERT INTO t VALUES (1)"
    )
    connector = asyncio.run(SqliteConnector.open(path))

    with closing(sqlite3.connect(path, autocommit=True)) as writer:
        writer.execute("BEGIN EXCLUSIVE")
        result = run(connector, "SELECT a FROM shop.t")

    asyncio.run(connector.aclose())
    assert result.rows == ((1,),)


def test_a_file_that_is_not_a_database_is_refused_without_its_path(tmp_path: Path) -> None:
    path = tmp_path / "shop.sqlite"
    path.write_bytes(b"not a database" * 100)

    with pytest.raises(ConnectorError) as error:
        asyncio.run(SqliteConnector.open(path))

    assert str(tmp_path) not in str(error.value)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_a_file_that_cannot_be_read_is_refused_without_its_path(
    tmp_path: Path, sqlite_files: dict[str, Path]
) -> None:
    path = tmp_path / "shop.sqlite"
    path.write_bytes(sqlite_files["ecommerce"].read_bytes())
    path.chmod(0)

    with pytest.raises(ConnectorError, match="unable to open database") as error:
        asyncio.run(SqliteConnector.open(path))

    assert str(tmp_path) not in str(error.value)


@pytest.mark.parametrize("kind", ["link", "directory", "missing"])
def test_only_a_regular_file_is_opened(
    tmp_path: Path, sqlite_files: dict[str, Path], kind: str
) -> None:
    path = tmp_path / "shop.sqlite"
    if kind == "link":
        path.symlink_to(sqlite_files["ecommerce"])
    elif kind == "directory":
        path.mkdir()

    with pytest.raises(ConnectorError, match="Not a regular file: shop.sqlite"):
        asyncio.run(SqliteConnector.open(path))


def test_capabilities_give_the_limits_of_the_source(sqlite_files: dict[str, Path]) -> None:
    limits = ConnectorLimits(max_rows=7, query_timeout=3)

    connector = asyncio.run(SqliteConnector.open(sqlite_files["hr"], limits))
    asyncio.run(connector.aclose())

    capabilities = connector.capabilities

    assert capabilities == Capabilities.of("sqlite", limits)
