"""Connector over a PostgreSQL database, through a pool of read-only connections.

Rules and reasons: `docs/connectors.md`.
"""

from typing import Self

import psycopg
from psycopg_pool import AsyncConnectionPool, PoolClosed, PoolTimeout

from askmydata.connectors.base import (
    DEFAULT_MAX_ROWS,
    Capabilities,
    Column,
    ConnectorError,
    ForeignKey,
    QueryResult,
    Schema,
    Table,
)
from askmydata.connectors.values import query_result
from askmydata.sql import validate_query

DIALECT = "postgres"
DEFAULT_POOL_SIZE = 4
DEFAULT_CONNECT_TIMEOUT = 10.0
CANNOT_CONNECT = "Cannot reach the PostgreSQL source"
BUSY = "No PostgreSQL connection was free in time: retry later"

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

    def __init__(self, pool: AsyncConnectionPool, schema: Schema, max_rows: int) -> None:
        self._pool = pool
        self._schema = schema
        self._tables = frozenset(table.name for table in schema.tables)
        self._capabilities = Capabilities(dialect=DIALECT, supports_joins=True, max_rows=max_rows)
        self._running: set[psycopg.AsyncConnection] = set()

    @classmethod
    async def open(
        cls,
        conninfo: str = "",
        max_rows: int = DEFAULT_MAX_ROWS,
        pool_size: int = DEFAULT_POOL_SIZE,
        timeout: float = DEFAULT_CONNECT_TIMEOUT,
    ) -> Self:
        """Connect with `conninfo`, or with the `PG*` environment variables when it is empty."""
        pool: AsyncConnectionPool = AsyncConnectionPool(
            conninfo,
            min_size=1,
            max_size=pool_size,
            timeout=timeout,
            open=False,
            kwargs={"prepare_threshold": None},
            configure=_read_only,
            reset=_discard_session_state,
            check=AsyncConnectionPool.check_connection,
        )
        try:
            await pool.open(wait=True, timeout=timeout)
            async with pool.connection() as connection:
                schema = await _read_schema(connection)
                await connection.rollback()
        except BaseException as error:
            await pool.close()
            if isinstance(error, Exception):
                raise _connector_error(error) from error
            raise
        return cls(pool, schema, max_rows)

    @property
    def capabilities(self) -> Capabilities:
        return self._capabilities

    async def schema(self) -> Schema:
        return self._schema

    async def execute(self, sql: str) -> QueryResult:
        """Run `sql` once `validate_query` accepts it, alone in a read-only transaction.

        Cancelling the call cancels the query on the server.
        """
        validate_query(sql, DIALECT, self._tables)
        max_rows = self._capabilities.max_rows
        try:
            async with self._pool.connection() as connection:
                self._running.add(connection)
                try:
                    async with connection.cursor(name="query") as cursor:
                        await cursor.execute(sql)
                        columns = [column.name for column in cursor.description or ()]
                        rows = await cursor.fetchmany(max_rows + 1)
                finally:
                    self._running.discard(connection)
                    if not connection.closed:
                        await connection.rollback()
        except PoolClosed as error:
            raise ConnectorError("The PostgreSQL source is closed") from error
        except PoolTimeout as error:
            raise ConnectorError(BUSY) from error
        except Exception as error:
            raise _connector_error(error) from error
        return query_result(columns, rows, max_rows)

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
    return ConnectorError(CANNOT_CONNECT)
