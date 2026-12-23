"""Connector over a PostgreSQL database, through a pool of read-only connections.

Rules and reasons: `docs/connectors.md`.
"""

import asyncio
from typing import Self

import psycopg
from psycopg_pool import AsyncConnectionPool, PoolClosed, PoolTimeout

from askmydata.connectors.base import (
    DEFAULT_LIMITS,
    Capabilities,
    Column,
    ConnectorError,
    ConnectorLimits,
    ForeignKey,
    QueryResult,
    Schema,
    SourceUnavailableError,
    Table,
    timed_out,
)
from askmydata.connectors.values import ResultCollector
from askmydata.sql import validate_query

DIALECT = "postgres"
SERVER_TIMEOUT_GRACE = 5.0
CANNOT_CONNECT = "Cannot reach the PostgreSQL source"
BUSY = "No PostgreSQL connection was free in time: retry later"
CLOSED = "The PostgreSQL source is closed"

READABLE_TABLES = """
c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg\\_%'
  AND has_schema_privilege(n.oid, 'USAGE')
  AND has_table_privilege(c.oid, 'SELECT')
"""

COLUMNS = (
    """
SELECT n.nspname || '.' || c.relname, a.attname, format_type(a.atttypid, a.atttypmod),
       NOT a.attnotnull
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE """
    + READABLE_TABLES
    + "ORDER BY n.nspname, c.relname, a.attnum"
)

KEYS = (
    """
SELECT n.nspname || '.' || c.relname, k.contype, a.attname,
       fn.nspname || '.' || fc.relname, fa.attname
FROM pg_constraint k
JOIN pg_class c ON c.oid = k.conrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
CROSS JOIN LATERAL unnest(k.conkey, k.confkey) WITH ORDINALITY AS key(attnum, fattnum, position)
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = key.attnum
LEFT JOIN pg_class fc ON fc.oid = k.confrelid
LEFT JOIN pg_namespace fn ON fn.oid = fc.relnamespace
LEFT JOIN pg_attribute fa ON fa.attrelid = fc.oid AND fa.attnum = key.fattnum
WHERE k.contype IN ('p', 'f') AND """
    + READABLE_TABLES
    + "ORDER BY n.nspname, c.relname, k.conname, key.position"
)


class PostgresConnector:
    """Read-only SQL over the tables the connected account can read, named `schema.table`.

    Each query runs alone in a read-only transaction, on a connection of the pool that is
    reset before it is used again.
    """

    def __init__(self, pool: AsyncConnectionPool, schema: Schema, limits: ConnectorLimits) -> None:
        self._pool = pool
        self._schema = schema
        self._tables = frozenset(table.name for table in schema.tables)
        self._limits = limits
        self._capabilities = Capabilities.of(DIALECT, limits, grace=SERVER_TIMEOUT_GRACE)
        self._running: set[psycopg.AsyncConnection] = set()

    @classmethod
    async def open(cls, conninfo: str = "", limits: ConnectorLimits = DEFAULT_LIMITS) -> Self:
        """Connect with `conninfo`, or with the `PG*` environment variables when it is empty."""
        pool: AsyncConnectionPool = AsyncConnectionPool(
            conninfo,
            min_size=1,
            max_size=limits.pool_size,
            timeout=limits.connect_timeout,
            open=False,
            kwargs={"prepare_threshold": None},
            configure=_read_only,
            reset=_discard_session_state,
            check=AsyncConnectionPool.check_connection,
        )
        try:
            await pool.open(wait=True, timeout=limits.connect_timeout)
            async with pool.connection() as connection:
                schema = await _read_schema(connection)
                await connection.rollback()
        except BaseException as error:
            await pool.close()
            if isinstance(error, Exception):
                raise _connector_error(error) from error
            raise
        return cls(pool, schema, limits)

    @property
    def capabilities(self) -> Capabilities:
        return self._capabilities

    async def schema(self) -> Schema:
        return self._schema

    async def execute(self, sql: str) -> QueryResult:
        """Run `sql` once `validate_query` accepts it, alone in a read-only transaction.

        The server stops it after `query_timeout`; the whole call stops `SERVER_TIMEOUT_GRACE`
        later even if the server does not answer. Rules and reasons: `docs/connectors.md`.
        """
        validate_query(sql, DIALECT, self._tables)
        limits = self._limits
        try:
            async with self._pool.connection() as connection:
                self._running.add(connection)
                try:
                    async with asyncio.timeout(limits.query_timeout + SERVER_TIMEOUT_GRACE):
                        await connection.execute(
                            "SELECT set_config('statement_timeout', %s, true),"
                            " set_config('TimeZone', 'UTC', true)",
                            [str(max(1, round(limits.query_timeout * 1000)))],
                        )
                        async with connection.cursor(name="query") as cursor:
                            await cursor.execute(sql)
                            result = ResultCollector(
                                [column.name for column in cursor.description or ()], limits
                            )
                            while (size := result.next_batch_size()) and (
                                rows := await cursor.fetchmany(size)
                            ):
                                result.add(rows)
                finally:
                    self._running.discard(connection)
                    if not connection.closed:
                        await connection.rollback()
        except PoolClosed as error:
            raise ConnectorError(CLOSED) from error
        except PoolTimeout as error:
            raise SourceUnavailableError(BUSY) from error
        except TimeoutError as error:
            raise timed_out(limits.query_timeout) from error
        except psycopg.errors.QueryCanceled as error:
            if self._pool.closed:
                raise ConnectorError(CLOSED) from error
            raise timed_out(limits.query_timeout) from error
        except ConnectorError:
            raise
        except Exception as error:
            raise _connector_error(error) from error
        return result.result()

    async def aclose(self) -> None:
        """Close the pool, then cancel the queries still running on its connections."""
        await self._pool.close()
        for connection in list(self._running):
            await connection.cancel_safe()


async def _read_only(connection: psycopg.AsyncConnection) -> None:
    await connection.set_read_only(True)


async def _discard_session_state(connection: psycopg.AsyncConnection) -> None:
    await connection.set_autocommit(True)
    await connection.execute("DISCARD ALL")
    await connection.set_autocommit(False)


async def _read_schema(connection: psycopg.AsyncConnection) -> Schema:
    columns: dict[str, list[Column]] = {}
    for table, column, data_type, nullable in await (await connection.execute(COLUMNS)).fetchall():
        columns.setdefault(table, []).append(
            Column(name=column, data_type=data_type, nullable=nullable)
        )
    primary_keys: dict[str, list[str]] = {}
    foreign_keys: dict[str, list[ForeignKey]] = {}
    keys = await (await connection.execute(KEYS)).fetchall()
    for table, kind, column, target_table, target_column in keys:
        if kind == "p":
            primary_keys.setdefault(table, []).append(column)
        elif target_table in columns:
            foreign_keys.setdefault(table, []).append(
                ForeignKey(
                    column=column,
                    references_table=target_table,
                    references_column=target_column,
                )
            )
    return Schema(
        tables=tuple(
            Table(
                name=name,
                columns=tuple(table_columns),
                primary_key=tuple(primary_keys.get(name, ())),
                foreign_keys=tuple(foreign_keys.get(name, ())),
            )
            for name, table_columns in columns.items()
        )
    )


def _connector_error(error: Exception) -> ConnectorError:
    """Messages reach the model: only the server's own message, never host, port or user."""
    if isinstance(error, RecursionError):
        return ConnectorError("A value is nested too deeply")
    if isinstance(error, psycopg.Error):
        if error.sqlstate and not error.sqlstate.startswith("08"):
            return ConnectorError(error.diag.message_primary or error.sqlstate)
        if not isinstance(error, psycopg.OperationalError | psycopg.InterfaceError):
            return ConnectorError(str(error))
    return SourceUnavailableError(CANNOT_CONNECT)
