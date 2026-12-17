"""The two tools of Discovery: the RAG search over schema metadata and the schema inspection.

Both name the data source, so the model can look at several sources in one run. Every table
returned by `describe_tables` is kept in the run's `DescribedTables`: the reply may only select
tables described there, and code takes their columns and keys from it, never from the model.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated

from pydantic import Field

from askmydata.connectors import Connector, Schema, Table
from askmydata.harness.models import NonEmptyStr, Record
from askmydata.harness.tools import Tool, ToolError
from askmydata.rag import SearchResult
from askmydata.rag.schema_search import MAX_QUESTION_LENGTH

SEARCH_TOOL = "search_schema"
DESCRIBE_TOOL = "describe_tables"

MAX_TABLES_PER_CALL = 10
MAX_NAME_LENGTH = 128

Name = Annotated[NonEmptyStr, Field(max_length=MAX_NAME_LENGTH)]

SchemaSearch = Callable[[str], Awaitable[Sequence[SearchResult]]]
"""The passages of one source closest to a question, best first (`askmydata.rag.search_schema`
bound to its source)."""


@dataclass(frozen=True)
class DiscoverySource:
    """A data source Discovery can explore: its connector and its schema search."""

    connector: Connector
    search: SchemaSearch


class SearchParams(Record):
    data_source: Name
    query: NonEmptyStr = Field(max_length=MAX_QUESTION_LENGTH)


class Passage(Record):
    """A passage of the schema search and its provenance (`askmydata.rag.SchemaItem`)."""

    source: str
    kind: str
    table: str
    column: str | None
    declared_in: str | None
    text: str
    score: float


class SearchOutput(Record):
    passages: tuple[Passage, ...]


class DescribeParams(Record):
    data_source: Name
    tables: tuple[Name, ...] = Field(min_length=1, max_length=MAX_TABLES_PER_CALL)


class DescribeOutput(Record):
    tables: tuple[Table, ...]
    unknown_tables: tuple[str, ...]


class DescribedTables:
    """The schemas read and the tables described during one run. One per run."""

    def __init__(self, sources: Mapping[str, DiscoverySource]) -> None:
        self.sources = sources
        self._schemas: dict[str, Schema] = {}
        self._described: dict[tuple[str, str], Table] = {}

    def source(self, name: str) -> DiscoverySource:
        try:
            return self.sources[name]
        except KeyError:
            raise ToolError(
                f"Unknown data source {name!r}; known sources: {self.known_sources()}"
            ) from None

    def known_sources(self) -> str:
        return ", ".join(sorted(self.sources))

    async def describe(self, source_name: str, names: Sequence[str]) -> DescribeOutput:
        schema = self._schemas.get(source_name)
        if schema is None:
            schema = await self.source(source_name).connector.schema()
            self._schemas[source_name] = schema
        tables = {table.name: table for table in schema.tables}
        requested = list(dict.fromkeys(names))
        found = tuple(tables[name] for name in requested if name in tables)
        for table in found:
            self._described[(source_name, table.name)] = table
        unknown = tuple(name for name in requested if name not in tables)
        return DescribeOutput(tables=found, unknown_tables=unknown)

    def get(self, source_name: str, table: str) -> Table | None:
        return self._described.get((source_name, table))


def discovery_tools(
    described: DescribedTables,
) -> tuple[Tool[SearchParams, SearchOutput], Tool[DescribeParams, DescribeOutput]]:
    """The tools of one run, recording described tables into `described`."""

    async def search_schema(params: SearchParams) -> SearchOutput:
        source = described.source(params.data_source)
        results = await source.search(params.query)
        return SearchOutput(
            passages=tuple(
                Passage(
                    source=result.item.source,
                    kind=result.item.kind,
                    table=result.item.table,
                    column=result.item.column,
                    declared_in=result.item.declared_in,
                    text=result.item.text,
                    score=result.score,
                )
                for result in results
            )
        )

    async def describe_tables(params: DescribeParams) -> DescribeOutput:
        return await described.describe(params.data_source, params.tables)

    search = Tool(
        name=SEARCH_TOOL,
        description=(
            "Search the descriptions of the tables, columns and joins of one data source and "
            "return the passages closest to the query, best first, with their provenance (source, "
            "table, column, where their keys are declared) and score. Use words of the question "
            "or business terms."
        ),
        params=SearchParams,
        output=SearchOutput,
        permission="read_data",
        run=search_schema,
    )
    describe = Tool(
        name=DESCRIBE_TOOL,
        description=(
            f"Return the columns, types, primary key and foreign keys of up to "
            f"{MAX_TABLES_PER_CALL} tables of one data source, by schema-qualified name "
            "(`schema.table`), and the names that are not tables of the source."
        ),
        params=DescribeParams,
        output=DescribeOutput,
        permission="read_data",
        run=describe_tables,
    )
    return search, describe
