"""SQL Analyst (#19): writes and runs SQL for one task, then explains the result.

The model runs queries with `run_sql` only, then replies `{"query_id": ..., "analysis": ...}`
(ADR 0003). Code checks that the query ran in this run with a complete result, and returns
that query with all its rows: the model never copies SQL or rows into its output. An invalid
reply gets one correction; then the run fails with `AgentError`. See `docs/sql-analyst.md`.
"""

from collections.abc import Callable
from importlib.resources import files

from pydantic import PositiveInt

from askmydata.agents.base import AgentError, RunContext
from askmydata.agents.contracts import ExecutedQuery, SQLAnalystInput, SQLAnalystOutput
from askmydata.agents.sql_analyst.request import analysis_request
from askmydata.agents.sql_analyst.sql_tool import QueryLog, sql_tool
from askmydata.agents.supervisor.structured import InvalidReplyError, ask_json, read_json
from askmydata.connectors import Connector
from askmydata.harness.loop import AgentLoop, LoopLimits
from askmydata.harness.models import AssistantMessage, NonEmptyStr, Record
from askmydata.harness.tools import ToolRegistry
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMAdapter

AGENT_NAME = "sql_analyst"

ANALYST_LIMITS = LoopLimits(max_iterations=8, max_tool_calls=8)
"""Room to explore, fix a refused query and aggregate a truncated one, within one task."""

ConnectorLookup = Callable[[str], Connector]
"""Returns the connector of a data source by name, or raises `LookupError`."""


def analyst_prompt() -> str:
    path = files("askmydata.agents.sql_analyst").joinpath("prompts/sql_analyst.md")
    return path.read_text("utf-8")


class AnalystReply(Record):
    """What the model returns: which query answers the task, and its explanation."""

    query_id: PositiveInt
    analysis: NonEmptyStr


class InvalidAnalysisError(InvalidReplyError):
    """The model's reply does not point to a complete query of this run."""


class SQLAnalyst:
    """Answers one task with one query. It keeps nothing between requests."""

    name = AGENT_NAME

    def __init__(
        self,
        llm: LLMAdapter,
        connector_for: ConnectorLookup,
        trace: EventLog,
        limits: LoopLimits = ANALYST_LIMITS,
    ) -> None:
        self.llm = llm
        self.connector_for = connector_for
        self.trace = trace
        self.limits = limits
        self.prompt = analyst_prompt()

    async def run(self, request: SQLAnalystInput, context: RunContext) -> SQLAnalystOutput:
        """Return the query that answers the task and its analysis, or raise `AgentError`."""
        source = request.context.data_source
        try:
            connector = self.connector_for(source)
        except LookupError as error:
            raise AgentError(f"unknown data source {source!r}") from error
        log = QueryLog()
        tools = ToolRegistry([sql_tool(connector, log)])
        loop = AgentLoop(AGENT_NAME, self.llm, tools, self.trace, self.limits, self.prompt)
        state = context.new_session()
        state.start_turn(analysis_request(request))

        def parse(message: AssistantMessage) -> SQLAnalystOutput:
            reply = read_json(message, AnalystReply, InvalidAnalysisError)
            return SQLAnalystOutput(query=chosen_query(reply, log), analysis=reply.analysis)

        return await ask_json(loop, self.trace, state, parse, what="reply", activity="SQL analysis")


def chosen_query(reply: AnalystReply, log: QueryLog) -> ExecutedQuery:
    """The query the model chose, with all its rows; it must have run with a complete result."""
    query = log.get(reply.query_id)
    if query is None:
        raise InvalidAnalysisError(
            f"query_id: no query {reply.query_id} ran successfully in this run;"
            " use an id returned by run_sql"
        )
    if query.result.truncated:
        raise InvalidAnalysisError(
            f"query_id: the result of query {reply.query_id} is truncated;"
            " run a query that aggregates or narrows it, then answer with its id"
        )
    return query
