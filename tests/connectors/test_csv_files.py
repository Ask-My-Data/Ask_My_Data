import asyncio
import gc
import json
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from askmydata.connectors import (
    Capabilities,
    ConnectorError,
    ConnectorLimits,
    CsvConnector,
    QueryResult,
)
from askmydata.connectors.base import DEFAULT_LIMITS
from askmydata.connectors.csv_files import without_paths
from askmydata.sql import SQLValidationError

DATA = Path("data")
NUMBERS = {"s/t.csv": "a\n" + "".join(f"{n}\n" for n in range(2000))}
ENDLESS = "SELECT count(*) FROM s.t AS a, s.t AS b, s.t AS c, s.t AS d"


@pytest.fixture(scope="module")
def connector() -> Iterator[CsvConnector]:
    connector = asyncio.run(CsvConnector.open(DATA))
    yield connector
    asyncio.run(connector.aclose())


@pytest.fixture
def workdirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "tmp"
    directory.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(directory))
    return directory


@pytest.fixture
def numbers(tmp_path: Path, workdirs: Path) -> Path:
    return write_source(tmp_path / "data", NUMBERS)


def run(connector: CsvConnector, sql: str) -> QueryResult:
    return asyncio.run(connector.execute(sql))


def unchecked(connector: CsvConnector, sql: str) -> QueryResult:
    """Runs `sql` without `validate_query`, to test the barriers behind it."""
    return connector._run(connector._connection.cursor(), sql)


def with_source[T](
    root: Path,
    use: Callable[[CsvConnector], Awaitable[T]],
    limits: ConnectorLimits = DEFAULT_LIMITS,
) -> T:
    async def scenario() -> T:
        connector = await CsvConnector.open(root, limits)
        try:
            return await use(connector)
        finally:
            await connector.aclose()

    return asyncio.run(scenario())


def write_source(root: Path, files: Mapping[str, str | bytes]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            (root / name).write_bytes(content)
        else:
            (root / name).write_text(content)
    return root


def test_tables_have_the_same_qualified_names_as_in_postgresql(
    connector: CsvConnector, dataset_tables: list[str]
) -> None:
    schema = asyncio.run(connector.schema())

    assert sorted(table.name for table in schema.tables) == dataset_tables


def test_columns_and_types_are_inferred(connector: CsvConnector) -> None:
    tables = {table.name: table for table in asyncio.run(connector.schema()).tables}

    assert [(c.name, c.data_type) for c in tables["ecommerce.orders"].columns] == [
        ("order_id", "BIGINT"),
        ("customer_id", "BIGINT"),
        ("order_date", "DATE"),
        ("status", "VARCHAR"),
        ("channel", "VARCHAR"),
    ]


def test_a_query_returns_plain_json_values(connector: CsvConnector) -> None:
    result = run(connector, "SELECT * FROM ecommerce.orders ORDER BY order_id LIMIT 1")

    assert result.columns == ("order_id", "customer_id", "order_date", "status", "channel")
    assert result.rows == ((1, 35, "2024-01-01", "delivered", "web"),)
    assert not result.truncated


def test_every_row_of_a_file_is_loaded(connector: CsvConnector) -> None:
    lines = len((DATA / "ecommerce" / "orders.csv").read_text().splitlines())

    assert run(connector, "SELECT count(*) FROM ecommerce.orders").rows == ((lines - 1,),)


def test_nan_in_a_csv_column_becomes_none(connector: CsvConnector) -> None:
    sql = "SELECT consumption_kwh FROM energy.readings WHERE isnan(consumption_kwh)"

    result = run(connector, sql)

    assert result.rows
    assert all(row == (None,) for row in result.rows)


def test_nested_non_finite_numbers_become_none(connector: CsvConnector) -> None:
    sql = (
        "SELECT 'inf'::DOUBLE, ['nan'::DOUBLE, 1.5], {'a': '-inf'::DOUBLE}, MAP {'k': 'nan'::FLOAT}"
    )

    assert run(connector, sql).rows == ((None, [None, 1.5], {"a": None}, {"k": None}),)


def test_results_are_cut_at_max_rows_and_say_so(numbers: Path) -> None:
    async def use(connector: CsvConnector) -> tuple[QueryResult, QueryResult]:
        return (
            await connector.execute("SELECT * FROM s.t"),
            await connector.execute("SELECT * FROM s.t LIMIT 3"),
        )

    cut, complete = with_source(numbers, use, ConnectorLimits(max_rows=3))

    assert (cut.rows, cut.truncated) == (((0,), (1,), (2,)), True)
    assert (len(complete.rows), complete.truncated) == (3, False)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM 'data/ecommerce/orders.csv'",
        "SELECT * FROM duckdb_tables()",
        "SELECT * FROM sources.ecommerce.orders",
        "SUMMARIZE ecommerce.orders",
        "SELECT json_serialize_plan('SELECT current_setting(''allowed_paths'')')",
    ],
)
def test_queries_are_validated_before_running(connector: CsvConnector, sql: str) -> None:
    with pytest.raises(SQLValidationError):
        run(connector, sql)


def test_no_file_can_be_read_even_without_validation(connector: CsvConnector) -> None:
    path = (DATA / "ecommerce" / "orders.csv").absolute()

    with pytest.raises(ConnectorError) as error:
        unchecked(connector, f"SELECT * FROM '{path}'")

    assert str(path) not in str(error.value)
    assert "<path>" in str(error.value)


def test_a_temporary_view_does_not_outlive_its_query(connector: CsvConnector) -> None:
    unchecked(connector, "CREATE TEMP VIEW orders AS SELECT 1 AS order_id")

    with pytest.raises(ConnectorError, match="does not exist"):
        unchecked(connector, "SELECT * FROM orders")


def test_queries_run_in_parallel(connector: CsvConnector) -> None:
    async def scenario() -> list[QueryResult]:
        queries = [f"SELECT {n}, count(*) FROM hr.employees" for n in range(20)]
        return await asyncio.gather(*(connector.execute(sql) for sql in queries))

    results = asyncio.run(scenario())
    employees = len((DATA / "hr" / "employees.csv").read_text().splitlines()) - 1

    assert [result.rows for result in results] == [((n, employees),) for n in range(20)]


def test_driver_errors_become_connector_errors(connector: CsvConnector) -> None:
    with pytest.raises(ConnectorError, match="Could not convert string 'x'"):
        run(connector, "SELECT 'x'::INTEGER")


def test_cancelling_a_query_stops_it_in_duckdb(numbers: Path) -> None:
    async def use(connector: CsvConnector) -> float:
        start = time.perf_counter()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(connector.execute(ENDLESS), 0.2)
        return time.perf_counter() - start

    assert with_source(numbers, use) < 2


def test_results_are_cut_before_passing_the_size_limit(numbers: Path) -> None:
    async def use(connector: CsvConnector) -> QueryResult:
        return await connector.execute("SELECT a FROM s.t ORDER BY a")

    result = with_source(numbers, use, ConnectorLimits(max_result_chars=50))

    assert result.truncated
    assert result.rows[:2] == ((0,), (1,))
    assert len(json.dumps(result.rows)) <= 50


def test_large_rows_stop_the_fetch_at_the_size_limit_without_loading_the_rest(
    connector: CsvConnector,
) -> None:
    start = time.perf_counter()

    result = run(connector, "SELECT range(10000) FROM ecommerce.orders LIMIT 1001")

    assert (len(result.rows), result.truncated) == (1, True)
    assert time.perf_counter() - start < 1.5


def test_column_names_built_from_the_data_count_in_the_size_limit(connector: CsvConnector) -> None:
    sql = "SELECT * FROM (PIVOT ecommerce.orders ON order_id || repeat('x', 200) USING count(*))"

    with pytest.raises(ConnectorError, match="column names are longer than"):
        run(connector, sql)


def test_a_query_over_the_timeout_is_stopped_in_duckdb(numbers: Path) -> None:
    async def use(connector: CsvConnector) -> tuple[float, QueryResult]:
        start = time.perf_counter()
        with pytest.raises(ConnectorError, match=r"ran longer than 0\.2 seconds"):
            await asyncio.wait_for(connector.execute(ENDLESS), 5)
        return time.perf_counter() - start, await connector.execute("SELECT 1")

    elapsed, next_result = with_source(numbers, use, ConnectorLimits(query_timeout=0.2))

    assert elapsed < 2
    assert next_result.rows == ((1,),)


def test_the_timeout_stops_a_query_that_started_late_because_threads_were_busy(
    numbers: Path,
) -> None:
    async def use(connector: CsvConnector) -> float:
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
        busy = asyncio.create_task(asyncio.to_thread(time.sleep, 0.5))
        start = time.perf_counter()
        with pytest.raises(ConnectorError, match="ran longer than"):
            await asyncio.wait_for(connector.execute(ENDLESS), 5)
        await busy
        return time.perf_counter() - start

    assert with_source(numbers, use, ConnectorLimits(query_timeout=0.2)) < 2


def test_closing_stops_running_queries_and_removes_the_copy(numbers: Path, workdirs: Path) -> None:
    async def scenario() -> None:
        connector = await CsvConnector.open(numbers)
        query = asyncio.create_task(connector.execute(ENDLESS))
        await asyncio.sleep(0.2)
        await connector.aclose()
        with pytest.raises(ConnectorError, match="Interrupted"):
            await query

    asyncio.run(scenario())

    assert not any(workdirs.iterdir())


def test_closing_refuses_later_queries(numbers: Path, workdirs: Path) -> None:
    connector = asyncio.run(CsvConnector.open(numbers))
    assert any(workdirs.iterdir())

    asyncio.run(connector.aclose())

    assert not any(workdirs.iterdir())
    with pytest.raises(ConnectorError, match="closed"):
        run(connector, "SELECT 1")


def test_a_source_never_closed_still_removes_its_copy(numbers: Path, workdirs: Path) -> None:
    connector = asyncio.run(CsvConnector.open(numbers))

    del connector
    gc.collect()

    assert not any(workdirs.iterdir())


def test_column_names_from_headers_are_kept_and_quoted(tmp_path: Path, workdirs: Path) -> None:
    root = write_source(tmp_path / "data", {"s/t.csv": 'a,a,"x"" FROM y; --",é\n1,2,3,4\n'})

    async def use(connector: CsvConnector) -> tuple[list[str], QueryResult]:
        schema = await connector.schema()
        result = await connector.execute('SELECT "x"" FROM y; --", a_1 FROM s.t')
        return [column.name for column in schema.tables[0].columns], result

    names, result = with_source(root, use)

    assert names == ["a", "a_1", 'x" FROM y; --', "é"]
    assert result.rows == ((3, 2),)


def test_a_directory_named_like_the_internal_database_loads(tmp_path: Path, workdirs: Path) -> None:
    root = write_source(tmp_path / "data", {"sources/t.csv": "a\n1\n"})

    async def use(connector: CsvConnector) -> QueryResult:
        return await connector.execute("SELECT a FROM sources.t")

    assert with_source(root, use).rows == ((1,),)


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({}, "No CSV file found"),
        ({"Shop/orders.csv": "a\n1\n"}, "Invalid name in Shop/orders.csv"),
        ({"shop/order-items.csv": "a\n1\n"}, "Invalid name in shop/order-items.csv"),
        ({"main/orders.csv": "a\n1\n"}, "Reserved directory name: main/orders.csv"),
        ({"s/t.csv": b'"a\x00b",c\n1,2\n'}, "Invalid column name in s/t.csv"),
        ({"s/t.csv": '"a\nb",c\n1,2\n'}, "Invalid column name in s/t.csv"),
    ],
)
def test_bad_sources_are_refused(
    tmp_path: Path, workdirs: Path, files: dict[str, str | bytes], message: str
) -> None:
    root = write_source(tmp_path / "data", files)

    with pytest.raises(ConnectorError, match=message):
        asyncio.run(CsvConnector.open(root))

    assert not any(workdirs.iterdir())


@pytest.mark.parametrize("link", ["file", "directory"])
def test_symbolic_links_are_refused(tmp_path: Path, workdirs: Path, link: str) -> None:
    secret = write_source(tmp_path / "outside", {"s/secret.csv": "password\nhunter2\n"})
    root = tmp_path / "data"
    root.mkdir()
    if link == "file":
        (root / "s").mkdir()
        (root / "s" / "secret.csv").symlink_to(secret / "s" / "secret.csv")
    else:
        (root / "s").symlink_to(secret / "s")

    with pytest.raises(ConnectorError, match=r"Not a regular file: s/secret\.csv"):
        asyncio.run(CsvConnector.open(root))


@pytest.mark.parametrize(
    "files", [None, {"s/t.csv": b"a,b\n1,\xff\xfe\n"}], ids=["missing", "not utf-8"]
)
def test_load_errors_do_not_reveal_paths(
    tmp_path: Path, workdirs: Path, files: dict[str, str | bytes] | None
) -> None:
    root = tmp_path / "data"
    if files is not None:
        write_source(root, files)

    with pytest.raises(ConnectorError, match="Cannot load the CSV files") as error:
        asyncio.run(CsvConnector.open(root.absolute()))

    assert str(tmp_path) not in str(error.value)
    assert not any(workdirs.iterdir())


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("file = /home/someone/data/t.csv\n", "file = <path>\n"),
        ('Cannot open "/tmp/askmydata-csv-1/csv-sources.duckdb"', 'Cannot open "<path>"'),
        ("SELECT a/b/c, 1/2 FROM t", "SELECT a/b/c, 1/2 FROM t"),
    ],
)
def test_without_paths(message: str, expected: str) -> None:
    assert without_paths(message) == expected


def test_capabilities_give_the_limits_of_the_source(numbers: Path) -> None:
    limits = ConnectorLimits(max_rows=7, max_result_chars=900, query_timeout=4.5)

    async def capabilities(connector: CsvConnector) -> Capabilities:
        return connector.capabilities

    found = with_source(numbers, capabilities, limits)

    assert (found.dialect, found.max_rows, found.max_result_chars, found.query_timeout) == (
        "duckdb",
        7,
        900,
        4.5,
    )
