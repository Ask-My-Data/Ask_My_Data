"""Connector over one SQLite file, read-only, as tables `<file stem>.<table>`.

Rules and reasons: `docs/connectors.md`.
"""

import asyncio
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Self

from askmydata.connectors.base import (
    DEFAULT_LIMITS,
    Capabilities,
    ConnectorError,
    ConnectorLimits,
    QueryResult,
    Schema,
    timed_out,
)
from askmydata.connectors.names import RESERVED_SCHEMAS, checked_name, without_paths
from askmydata.connectors.sqlite_schema import read_schema
from askmydata.connectors.values import ResultCollector
from askmydata.sql import validate_query

DIALECT = "sqlite"
MAX_VALUE_BYTES = 10_000_000
PROGRESS_STEPS = 1000
ALLOWED_ACTIONS = frozenset(
    {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
)
DENIED_FUNCTIONS = frozenset({"fts3_tokenizer"})
WAL_VERSIONS_OFFSET = 18


class SqliteConnector:
    """Read-only SQL over `<name>.sqlite`, whose tables are shown as `name.table`.

    Each query runs on its own connection that attaches the file read-only and is only
    allowed to read it.
    """

    def __init__(self, path: Path, schema: Schema, limits: ConnectorLimits) -> None:
        self._path = path
        self._name = path.stem
        self._schema = schema
        self._tables = frozenset(table.name for table in schema.tables)
        self._limits = limits
        self._capabilities = Capabilities.of(DIALECT, limits)
        self._running: dict[asyncio.Future[QueryResult], threading.Event] = {}
        self._closed = False

    @classmethod
    async def open(cls, path: Path, limits: ConnectorLimits = DEFAULT_LIMITS) -> Self:
        return await asyncio.to_thread(cls._open, path, limits)

    @classmethod
    def _open(cls, path: Path, limits: ConnectorLimits) -> Self:
        if path.is_symlink() or not path.is_file():
            raise ConnectorError(f"Not a regular file: {path.name}")
        name = checked_name(path.stem, path.name)
        if name in RESERVED_SCHEMAS:
            raise ConnectorError(f"Reserved file name: {path.name}")
        path = path.absolute()
        try:
            with closing(_connect(path, name)) as connection:
                if _in_wal_mode(path):
                    raise ConnectorError(
                        f"{path.name} is in WAL mode: convert it with PRAGMA journal_mode=DELETE"
                    )
                schema = read_schema(connection, name, path.name)
        except sqlite3.Error as error:
            message = f"Cannot read the SQLite file: {without_paths(str(error))}"
            raise ConnectorError(message) from error
        return cls(path, schema, limits)

    @property
    def capabilities(self) -> Capabilities:
        return self._capabilities

    async def schema(self) -> Schema:
        return self._schema

    async def execute(self, sql: str) -> QueryResult:
        """Run `sql` once `validate_query` accepts it, on a connection closed after use.

        Cancelling the call, or passing `query_timeout`, stops the query in SQLite: its
        progress handler checks a stop flag, even when the query starts late.
        """
        validate_query(sql, DIALECT, self._tables)
        if self._closed:
            raise ConnectorError("The SQLite source is closed")
        stop = threading.Event()
        run = asyncio.ensure_future(asyncio.to_thread(self._run, sql, stop))
        self._running[run] = stop
        run.add_done_callback(self._running.pop)
        try:
            async with asyncio.timeout(self._limits.query_timeout):
                return await asyncio.shield(run)
        except (asyncio.CancelledError, TimeoutError) as error:
            await _stop(run, stop)
            if isinstance(error, TimeoutError):
                raise timed_out(self._limits.query_timeout) from error
            raise

    async def aclose(self) -> None:
        """Refuse new queries and stop the running ones."""
        self._closed = True
        await asyncio.gather(*(_stop(run, stop) for run, stop in list(self._running.items())))

    def _run(self, sql: str, stop: threading.Event) -> QueryResult:
        try:
            with closing(_connect(self._path, self._name)) as connection:
                connection.set_authorizer(_authorize)
                connection.set_progress_handler(stop.is_set, PROGRESS_STEPS)
                cursor = connection.execute(sql)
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


async def _stop(run: asyncio.Future[QueryResult], stop: threading.Event) -> None:
    stop.set()
    await asyncio.wait({run})
    if not run.cancelled():
        run.exception()


def _connect(path: Path, schema: str) -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:", uri=True, check_same_thread=False, autocommit=True)
    connection.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
    connection.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
    connection.execute("ATTACH DATABASE ? AS ?", (f"{path.as_uri()}?mode=ro&immutable=1", schema))
    connection.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 1)
    connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)
    return connection


def _in_wal_mode(path: Path) -> bool:
    """Read from the file header: SQLite does not report it once the file is immutable."""
    with path.open("rb") as file:
        file.seek(WAL_VERSIONS_OFFSET)
        return file.read(2) == b"\x02\x02"


def _authorize(action: int, table: str | None, function: str | None, *_: str | None) -> int:
    """Set after `_connect`: only reads of the tables of the file, function calls and `WITH`."""
    if action not in ALLOWED_ACTIONS:
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_READ and (table or "").lower().startswith("sqlite_"):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and (function or "").lower() in DENIED_FUNCTIONS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK
