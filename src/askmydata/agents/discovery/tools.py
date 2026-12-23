"""The three tools of Discovery: the RAG search over schema metadata, the schema inspection and
the RAG search over the business documentation.

The schema tools name the data source, so the model can look at several sources in one run.
Every table returned by `describe_tables` is kept in the run's `DescribedTables`, and every
business passage returned by `search_business_docs` in its `FoundPassages`: the reply may only
select those, and code takes their facts from there, never from the model.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated

from pydantic import Field, PositiveInt

from askmydata.connectors import Connector, Schema, Table
from askmydata.harness.models import NonEmptyStr, Record
from askmydata.harness.tools import Tool, ToolError
from askmydata.rag import BusinessChunk, BusinessSearchResult, SearchResult
from askmydata.rag.hybrid_search import MAX_QUESTION_LENGTH

SEARCH_TOOL = "search_schema"
DESCRIBE_TOOL = "describe_tables"
BUSINESS_TOOL = "search_business_docs"

MAX_TABLES_PER_CALL = 10
MAX_NAME_LENGTH = 128

Name = Annotated[NonEmptyStr, Field(max_length=MAX_NAME_LENGTH)]

SchemaSearch = Callable[[str], Awaitable[Sequence[SearchResult]]]
"""The passages of one source closest to a question, best first (`askmydata.rag.search_schema`
bound to its source)."""

BusinessSearch = Callable[[str], Awaitable[Sequence[BusinessSearchResult]]]
"""The business passages closest to a question, best first (`askmydata.rag.search_business_docs`
bound to its embedder and account)."""


async def no_business_docs(query: str) -> Sequence[BusinessSearchResult]:
    """The search of a deployment without business documentation."""
    return ()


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


class BusinessParams(Record):
    query: NonEmptyStr = Field(max_length=MAX_QUESTION_LENGTH)


class BusinessPassage(Record):
    id: PositiveInt
    term: str
    document: str
    location: str
    text: str
    score: float


class BusinessOutput(Record):
    passages: tuple[BusinessPassage, ...]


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


class FoundPassages:
    """The business passages returned during one run, by their id in the run. One per run."""

    def __init__(self) -> None:
        self._chunks: list[BusinessChunk] = []

    def add(self, chunk: BusinessChunk) -> int:
        """The id of `chunk`: the same chunk found twice keeps its first id."""
        if chunk not in self._chunks:
            self._chunks.append(chunk)
        return self._chunks.index(chunk) + 1

    def get(self, passage_id: int) -> BusinessChunk | None:
        return self._chunks[passage_id - 1] if 0 < passage_id <= len(self._chunks) else None


def discovery_tools(
    described: DescribedTables, found: FoundPassages, business_search: BusinessSearch
) -> tuple[
    Tool[SearchParams, SearchOutput],
    Tool[DescribeParams, DescribeOutput],
    Tool[BusinessParams, BusinessOutput],
]:
    """The tools of one run, recording described tables and found passages."""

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

    async def search_business_docs(params: BusinessParams) -> BusinessOutput:
        results = await business_search(params.query)
        return BusinessOutput(
            passages=tuple(
                BusinessPassage(
                    id=found.add(result.chunk),
                    term=result.chunk.term,
                    document=result.chunk.document,
                    location=result.chunk.location,
                    text=result.chunk.text,
                    score=result.score,
                )
                for result in results
            )
        )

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
    business = Tool(
        name=BUSINESS_TOOL,
        description=(
            "Search the business documentation (KPI definitions, glossaries, reporting rules) "
            "of every dataset and return the passages closest to the query, best first, with "
            "their id, term, document, location and score. Use the business terms of the "
            "question."
        ),
        params=BusinessParams,
        output=BusinessOutput,
        permission="read_data",
        run=search_business_docs,
    )
    return search, describe, business
