"""`run_sql`: the only way the SQL Analyst reaches the data.

The connector validates every query (`askmydata.sql.validate_query`), then runs it read-only
within its limits. The model reads a preview; the full result stays in the run's `QueryLog`,
so code can return the exact rows of the query the model chose: the tool output is what the
model reads, the log is what code takes.
"""

import json

from pydantic import JsonValue, NonNegativeInt, PositiveInt

from askmydata.agents.contracts import ExecutedQuery
from askmydata.connectors import Connector
from askmydata.harness.models import NonEmptyStr, Record
from askmydata.harness.tools import Tool, ToolError
from askmydata.sql import SQLValidationError

TOOL_NAME = "run_sql"

PREVIEW_ROWS = 20
PREVIEW_CHARS = 8_000
"""At most this many rows, and characters of rows as JSON, are shown to the model; the log
keeps them all."""

TIMEOUT_MARGIN = 5.0
"""Seconds the tool waits past the connector's own `execute_timeout`, so the connector's
"ran longer than N seconds" message reaches the model before the tool timeout fires."""


class RunSqlParams(Record):
    sql: NonEmptyStr


class SqlPreview(Record):
    """What the model reads: the first rows, and how many rows the query returned."""

    query_id: PositiveInt
    columns: tuple[str, ...]
    rows: tuple[tuple[JsonValue, ...], ...]
    row_count: NonNegativeInt
    truncated: bool


class QueryLog:
    """The queries that succeeded during one run, by `query_id`. One log per run."""

    def __init__(self) -> None:
        self._queries: list[ExecutedQuery] = []

    def add(self, query: ExecutedQuery) -> int:
        self._queries.append(query)
        return len(self._queries)

    def get(self, query_id: int) -> ExecutedQuery | None:
        if 1 <= query_id <= len(self._queries):
            return self._queries[query_id - 1]
        return None


def preview(rows: tuple[tuple[JsonValue, ...], ...]) -> tuple[tuple[JsonValue, ...], ...]:
    """The first rows, up to `PREVIEW_ROWS` rows and `PREVIEW_CHARS` characters."""
    size = 0
    for count, row in enumerate(rows[:PREVIEW_ROWS]):
        size += len(json.dumps(row))
        if size > PREVIEW_CHARS:
            return rows[:count]
    return rows[:PREVIEW_ROWS]


def sql_tool(connector: Connector, log: QueryLog) -> Tool[RunSqlParams, SqlPreview]:
    """The `run_sql` tool of one run, on `connector`, recording into `log`."""

    async def run_sql(params: RunSqlParams) -> SqlPreview:
        try:
            result = await connector.execute(params.sql)
        except SQLValidationError as error:
            raise ToolError(f"The query was refused: {error}") from error
        query_id = log.add(ExecutedQuery(sql=params.sql, result=result))
        return SqlPreview(
            query_id=query_id,
            columns=result.columns,
            rows=preview(result.rows),
            row_count=len(result.rows),
            truncated=result.truncated,
        )

    return Tool(
        name=TOOL_NAME,
        description=(
            "Run one read-only SELECT query on the data source and return its query_id, its "
            f"columns, its first rows (at most {PREVIEW_ROWS}), its row count and whether the "
            "result was cut at a limit (truncated)."
        ),
        params=RunSqlParams,
        output=SqlPreview,
        permission="read_data",
        run=run_sql,
        timeout=connector.capabilities.execute_timeout + TIMEOUT_MARGIN,
    )
