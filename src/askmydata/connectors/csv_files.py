"""Connector over a directory of CSV files, queried through DuckDB.

Rules and reasons: `docs/connectors.md`.
"""

import asyncio
import re
import shutil
import tempfile
import weakref
from pathlib import Path
from typing import Self

import duckdb

from askmydata.connectors.base import (
    DEFAULT_LIMITS,
    Capabilities,
    Column,
    ConnectorError,
    ConnectorLimits,
    QueryResult,
    Schema,
    Table,
    timed_out,
)
from askmydata.connectors.declared_schema import declared_schema
from askmydata.connectors.restricted_duckdb import (
    connect_read_only,
    connect_writable,
    qualified,
    quoted,
)
from askmydata.connectors.values import ResultCollector
from askmydata.sql import validate_query

DIALECT = "duckdb"
NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
DATABASE_FILE = "csv-sources.duckdb"
RESERVED_SCHEMAS = frozenset({"main", "information_schema", "pg_catalog", "temp", "system"})
ABSOLUTE_PATH = re.compile(r"(?<![\w).])/(?:[^\s/'\"]+/)+[^\s'\"]*")
INTERRUPT_RETRY = 0.1
READ_CSV = "SELECT * FROM read_csv(?, header = true, hive_partitioning = false, sample_size = -1)"


class CsvConnector:
    """Read-only SQL over `<root>/<schema>/<table>.csv` files, as tables `schema.table`.

    The files are copied once into a private DuckDB database, then queries run on a
    connection that cannot read any file.
    """

    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection,
        schema: Schema,
        workdir: Path,
        limits: ConnectorLimits,
    ) -> None:
        self._connection = connection
        self._schema = schema
        self._tables = frozenset(table.name for table in schema.tables)
        self._limits = limits
        self._capabilities = Capabilities(
            dialect=DIALECT, supports_joins=True, max_rows=limits.max_rows
        )
        self._running: dict[asyncio.Future[QueryResult], duckdb.DuckDBPyConnection] = {}
        self._remove_copy = weakref.finalize(self, shutil.rmtree, workdir, ignore_errors=True)

    @classmethod
    async def open(cls, root: Path, limits: ConnectorLimits = DEFAULT_LIMITS) -> Self:
        return await asyncio.to_thread(cls._open, root, limits)

    @classmethod
    def _open(cls, root: Path, limits: ConnectorLimits) -> Self:
        workdir = Path(tempfile.mkdtemp(prefix="askmydata-csv-"))
        try:
            database = workdir / DATABASE_FILE
            schema = _build(database, _csv_files(root), root, limits)
            connection = connect_read_only(database, [], limits)
        except (duckdb.Error, OSError, ValueError) as error:
            shutil.rmtree(workdir, ignore_errors=True)
            message = f"Cannot load the CSV files: {without_paths(str(error))}"
            raise ConnectorError(message) from error
        except BaseException:
            shutil.rmtree(workdir, ignore_errors=True)
            raise
        return cls(connection, schema, workdir, limits)

    @property
    def capabilities(self) -> Capabilities:
        return self._capabilities

    async def schema(self) -> Schema:
        return self._schema

    async def execute(self, sql: str) -> QueryResult:
        """Run `sql` once `validate_query` accepts it, on a new cursor closed after use.

        Cancelling the call, or passing `query_timeout`, stops the query in DuckDB, not only
        the wait: `interrupt()` is repeated until the query ends, since it does nothing before
        the worker thread starts the query.
        """
        validate_query(sql, DIALECT, self._tables)
        try:
            cursor = self._connection.cursor()
        except duckdb.Error as error:
            raise ConnectorError("The CSV source is closed") from error
        run = asyncio.ensure_future(asyncio.to_thread(self._run, cursor, sql))
        self._running[run] = cursor
        run.add_done_callback(self._running.pop)
        try:
            async with asyncio.timeout(self._limits.query_timeout):
                return await asyncio.shield(run)
        except (asyncio.CancelledError, TimeoutError) as error:
            await _stop(run, cursor)
            if isinstance(error, TimeoutError):
                raise timed_out(self._limits.query_timeout) from error
            raise

    async def aclose(self) -> None:
        """Stop the running queries, close the connection and delete the copy of the files."""
        await asyncio.gather(*(_stop(run, cursor) for run, cursor in list(self._running.items())))
        try:
            self._connection.close()
        except duckdb.Error as error:
            raise ConnectorError("Cannot close the CSV source") from error
        finally:
            self._remove_copy()

    def _run(self, cursor: duckdb.DuckDBPyConnection, sql: str) -> QueryResult:
        with cursor:
            try:
                cursor.execute(sql)
                result = ResultCollector(
                    [column[0] for column in cursor.description or ()], self._limits
                )
                while (size := result.next_batch_size()) and (rows := cursor.fetchmany(size)):
                    result.add(rows)
            except ConnectorError:
                raise
            except Exception as error:
                raise ConnectorError(without_paths(str(error))) from error
        return result.result()


async def _stop(run: asyncio.Future[QueryResult], cursor: duckdb.DuckDBPyConnection) -> None:
    while not run.done():
        cursor.interrupt()
        await asyncio.wait({run}, timeout=INTERRUPT_RETRY)
    if not run.cancelled():
        run.exception()


def without_paths(message: str) -> str:
    """Error messages are sent to the model: absolute paths would reveal the host."""
    return ABSOLUTE_PATH.sub("<path>", message)


def _csv_files(root: Path) -> dict[tuple[str, str], Path]:
    files: dict[tuple[str, str], Path] = {}
    for directory in sorted(root.iterdir()):
        csv_files = sorted(directory.glob("*.csv")) if directory.is_dir() else []
        for file in csv_files:
            shown = f"{directory.name}/{file.name}"
            if directory.is_symlink() or file.is_symlink() or not file.is_file():
                raise ConnectorError(f"Not a regular file: {shown}")
            schema, table = _name(directory.name, shown), _name(file.stem, shown)
            if schema in RESERVED_SCHEMAS:
                raise ConnectorError(f"Reserved directory name: {shown}")
            files[schema, table] = file.absolute()
    if not files:
        raise ConnectorError("No CSV file found in the data directory")
    return files


def _name(name: str, shown: str) -> str:
    if not NAME.fullmatch(name):
        raise ConnectorError(
            f"Invalid name in {shown}: use lowercase letters, digits and underscores"
        )
    return name


def _build(
    database: Path, files: dict[tuple[str, str], Path], root: Path, limits: ConnectorLimits
) -> Schema:
    with connect_writable(database, list(files.values()), limits) as build:
        for schema in sorted({schema for schema, _ in files}):
            build.execute(f"CREATE SCHEMA {quoted(schema)}")
        for (schema, table), path in files.items():
            target = qualified(f"{schema}.{table}")
            build.execute(f"CREATE TABLE {target} AS {READ_CSV}", [str(path)])
        columns = build.execute(
            "SELECT table_schema, table_name, column_name, data_type"
            " FROM information_schema.columns WHERE table_catalog = current_database()"
            " ORDER BY table_schema, table_name, ordinal_position"
        ).fetchall()
        return declared_schema(build, _loaded(columns), root, {schema for schema, _ in files})


def _loaded(columns: list[tuple[str, str, str, str]]) -> Schema:
    tables: dict[str, list[Column]] = {}
    for schema, table, column, data_type in columns:
        if CONTROL_CHARACTERS.search(column):
            raise ConnectorError(f"Invalid column name in {schema}/{table}.csv: control character")
        tables.setdefault(f"{schema}.{table}", []).append(Column(name=column, data_type=data_type))
    return Schema(
        tables=tuple(Table(name=name, columns=tuple(cols)) for name, cols in tables.items())
    )
