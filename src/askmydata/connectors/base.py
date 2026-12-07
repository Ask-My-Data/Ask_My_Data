"""Common interface of the data connectors.

Agents only reach a data source through a `Connector`, never through a driver. Every
connector returns the same records, so PostgreSQL and CSV/DuckDB are interchangeable.
"""

from typing import Protocol, Self

from pydantic import JsonValue, PositiveInt, model_validator

from askmydata.harness.models import NonEmptyStr, Record

DEFAULT_MAX_ROWS = 1000


class ConnectorError(Exception):
    """Raised by every connector when the source cannot answer (connection, SQL, schema)."""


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


class QueryResult(Record):
    """Rows of a query, values converted with `to_json_value`; `truncated`: cut at `max_rows`."""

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
