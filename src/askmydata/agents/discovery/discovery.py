"""Discovery (#18): finds the tables and columns relevant to a question, on one data source.

The model searches with `search_schema` and `search_business_docs`, reads tables with
`describe_tables`, then replies with names and passage ids only (ADR 0003). Code builds the
`DataContext` from the tables described and the passages found in this run: types, nullability,
keys and definitions come from the source and the documents, never from the model. An invalid
reply gets one correction; then the run fails with `AgentError`. See `docs/discovery.md`.
"""

from collections.abc import Mapping
from importlib.resources import files

from pydantic import Field, PositiveInt

from askmydata.agents.base import RunContext
from askmydata.agents.contracts import (
    BusinessDefinition,
    DataContext,
    DiscoveryInput,
    DiscoveryOutput,
)
from askmydata.agents.discovery.request import discovery_request
from askmydata.agents.discovery.tools import (
    BUSINESS_TOOL,
    DESCRIBE_TOOL,
    BusinessSearch,
    DescribedTables,
    DiscoverySource,
    FoundPassages,
    discovery_tools,
    no_business_docs,
)
from askmydata.agents.supervisor.structured import InvalidReplyError, ask_json, read_json
from askmydata.connectors import Table
from askmydata.harness.loop import AgentLoop, LoopLimits
from askmydata.harness.models import AssistantMessage, NonEmptyStr, Record
from askmydata.harness.tools import ToolRegistry
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMAdapter

AGENT_NAME = "discovery"

DISCOVERY_LIMITS = LoopLimits(max_iterations=8, max_tool_calls=8)
"""Room for a few searches and descriptions, within one question."""


def discovery_prompt() -> str:
    path = files("askmydata.agents.discovery").joinpath("prompts/discovery.md")
    return path.read_text("utf-8")


class TableChoice(Record):
    name: NonEmptyStr
    columns: tuple[NonEmptyStr, ...] = Field(min_length=1)


class DiscoveryReply(Record):
    """What the model returns: the source, for each relevant table its relevant columns, and the
    ids of the business passages that define the terms of the question."""

    data_source: NonEmptyStr
    tables: tuple[TableChoice, ...] = ()
    definitions: tuple[PositiveInt, ...] = ()


class InvalidDiscoveryError(InvalidReplyError):
    """The model's reply selects a source, table, column or passage this run did not return."""


class Discovery:
    """Finds the context of a question. It keeps nothing between requests."""

    name = AGENT_NAME

    def __init__(
        self,
        llm: LLMAdapter,
        sources: Mapping[str, DiscoverySource],
        trace: EventLog,
        limits: LoopLimits = DISCOVERY_LIMITS,
        business_search: BusinessSearch = no_business_docs,
    ) -> None:
        self.llm = llm
        self.sources = sources
        self.trace = trace
        self.limits = limits
        self.business_search = business_search
        self.prompt = discovery_prompt()

    async def run(self, request: DiscoveryInput, context: RunContext) -> DiscoveryOutput:
        """Return the relevant tables and columns, or raise `AgentError`."""
        described = DescribedTables(self.sources)
        found = FoundPassages()
        tools = ToolRegistry(discovery_tools(described, found, self.business_search))
        loop = AgentLoop(AGENT_NAME, self.llm, tools, self.trace, self.limits, self.prompt)
        state = context.new_session()
        state.start_turn(discovery_request(request.question, self.sources))

        def parse(message: AssistantMessage) -> DiscoveryOutput:
            reply = read_json(message, DiscoveryReply, InvalidDiscoveryError)
            return DiscoveryOutput(context=discovered_context(reply, described, found))

        return await ask_json(loop, self.trace, state, parse, what="reply", activity="discovery")


def discovered_context(
    reply: DiscoveryReply, described: DescribedTables, found: FoundPassages
) -> DataContext:
    """The context the model chose, with the facts of the tables and passages of this run."""
    if reply.data_source not in described.sources:
        raise InvalidDiscoveryError(
            f"data_source: unknown source {reply.data_source!r};"
            f" known sources: {described.known_sources()}"
        )
    chosen = {choice.name: set(choice.columns) for choice in reply.tables}
    if len(chosen) != len(reply.tables):
        raise InvalidDiscoveryError("tables: each table must appear once")
    tables = []
    for choice in reply.tables:
        table = described.get(reply.data_source, choice.name)
        if table is None:
            raise InvalidDiscoveryError(
                f"tables: {choice.name!r} was not returned by {DESCRIBE_TOOL} on"
                f" {reply.data_source!r} in this run; describe it before selecting it"
            )
        tables.append(selected_columns(table, choice.columns, chosen))
    return DataContext(
        data_source=reply.data_source,
        tables=tuple(tables),
        definitions=tuple(chosen_definitions(reply.definitions, found)),
    )


def chosen_definitions(ids: tuple[int, ...], found: FoundPassages) -> list[BusinessDefinition]:
    """The definitions of the passages `ids`, in the reply's order, each once."""
    definitions = []
    for passage_id in dict.fromkeys(ids):
        chunk = found.get(passage_id)
        if chunk is None:
            raise InvalidDiscoveryError(
                f"definitions: passage {passage_id} was not returned by {BUSINESS_TOOL} in this run"
            )
        definitions.append(
            BusinessDefinition(
                term=chunk.term,
                definition=chunk.text,
                document=chunk.document,
                location=chunk.location,
            )
        )
    return definitions


def selected_columns(
    table: Table, columns: tuple[str, ...], chosen: Mapping[str, set[str]]
) -> Table:
    """`table` with only `columns`, in the source order, and the keys among the chosen columns.

    `chosen` maps each selected table to its selected columns. The primary key is kept only when
    all its columns are selected, and a foreign key only when both of its columns are selected.
    """
    if len(set(columns)) != len(columns):
        raise InvalidDiscoveryError(f"tables: {table.name!r} lists a column more than once")
    known = {column.name for column in table.columns}
    unknown = [name for name in columns if name not in known]
    if unknown:
        raise InvalidDiscoveryError(f"tables: {table.name!r} has no column {unknown[0]!r}")
    wanted = set(columns)
    primary_key = table.primary_key if wanted.issuperset(table.primary_key) else ()
    return Table(
        name=table.name,
        columns=tuple(column for column in table.columns if column.name in wanted),
        primary_key=primary_key,
        foreign_keys=tuple(
            key
            for key in table.foreign_keys
            if key.column in wanted
            and key.references_column in chosen.get(key.references_table, set())
        ),
    )
