"""Common interface of the data connectors.

Agents only reach a data source through a `Connector`, never through a driver. Every
connector returns the same records, so PostgreSQL and CSV/DuckDB are interchangeable.
"""

from typing import Protocol, Self

from pydantic import JsonValue, PositiveFloat, PositiveInt, model_validator

from askmydata.errors import AskMyDataError
from askmydata.harness.models import NonEmptyStr, Record


class ConnectorError(AskMyDataError):
    """Raised by every connector when the source cannot answer (connection, SQL, schema).

    Its message is sent to the model, which can often fix the query: it is not retried as is.
    """

    code = "source_error"
    user_message = "The data source could not answer the query."


class SourceUnavailableError(ConnectorError):
    """The source cannot be reached, or no connection was free in time: a new call can pass."""

    code = "source_unavailable"
    retryable = True
    user_message = "The data source is unavailable right now. Try again in a moment."


class QueryTimeoutError(ConnectorError):
    """The query ran longer than `query_timeout`: it must be made more selective."""

    code = "query_timeout"
    user_message = "A query on the data source took too long and was stopped."


class ConnectorLimits(Record):
    """Resources one query, or one source, may use. Rules and reasons: `docs/connectors.md`."""

    max_rows: PositiveInt = 1000
    max_result_chars: PositiveInt = 64_000
    query_timeout: PositiveFloat = 30.0
    connect_timeout: PositiveFloat = 10.0
    pool_size: PositiveInt = 4
    duckdb_memory_mb: PositiveInt = 512
    duckdb_threads: PositiveInt = 2


DEFAULT_LIMITS = ConnectorLimits()


def timed_out(seconds: float) -> QueryTimeoutError:
    return QueryTimeoutError(
        f"The query ran longer than {seconds:g} seconds and was stopped: make it more selective"
    )


class Column(Record):
    name: NonEmptyStr
    data_type: NonEmptyStr
    nullable: bool = True


class ForeignKey(Record):
    column: NonEmptyStr
    references_table: NonEmptyStr
    references_column: NonEmptyStr


class Table(Record):
    name: NonEmptyStr
    columns: tuple[Column, ...]
    primary_key: tuple[NonEmptyStr, ...] = ()
    foreign_keys: tuple[ForeignKey, ...] = ()


class Schema(Record):
    """Tables, columns, keys and relations of a source."""

    tables: tuple[Table, ...] = ()


class Capabilities(Record):
    """What a source supports, so the model can write a query it accepts."""

    dialect: NonEmptyStr
    supports_joins: bool
    max_rows: PositiveInt
    max_result_chars: PositiveInt = DEFAULT_LIMITS.max_result_chars
    query_timeout: PositiveFloat = DEFAULT_LIMITS.query_timeout
    execute_timeout: PositiveFloat = DEFAULT_LIMITS.connect_timeout + DEFAULT_LIMITS.query_timeout
    """The longest one `execute` call can take before the connector stops it by itself, waiting
    for a connection included: a caller's own timeout must be longer, so the model gets the
    connector's message rather than a generic timeout."""

    @classmethod
    def of(cls, dialect: str, limits: ConnectorLimits, grace: float = 0.0) -> Self:
        """The capabilities of a source that supports joins and applies `limits`.

        `grace`: how long the connector waits after `query_timeout` for the server to stop.
        """
        return cls(
            dialect=dialect,
            supports_joins=True,
            max_rows=limits.max_rows,
            max_result_chars=limits.max_result_chars,
            query_timeout=limits.query_timeout,
            execute_timeout=limits.connect_timeout + limits.query_timeout + grace,
        )


class QueryResult(Record):
    """Rows of a query, values converted with `to_json_value`; `truncated`: rows were cut."""

    columns: tuple[str, ...]
    rows: tuple[tuple[JsonValue, ...], ...] = ()
    truncated: bool = False

    @model_validator(mode="after")
    def _rows_match_columns(self) -> Self:
        for row in self.rows:
            if len(row) != len(self.columns):
                raise ValueError("every row must have one value per column")
        return self


class Connector(Protocol):
    """A data source. Methods raise `ConnectorError` when the source fails."""

    @property
    def capabilities(self) -> Capabilities: ...

    async def schema(self) -> Schema: ...

    async def execute(self, sql: str) -> QueryResult: ...

    async def aclose(self) -> None: ...
