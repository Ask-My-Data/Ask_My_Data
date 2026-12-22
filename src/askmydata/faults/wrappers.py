"""Wrappers that make a model adapter, a data source or an agent fail on demand (#25).

They sit behind the same interfaces as what they wrap, so no agent, tool or supervisor code
knows about faults. When the injector does not fire, every call goes to the wrapped object
unchanged.
"""

from collections.abc import Sequence

from askmydata.agents.base import Agent, RunContext
from askmydata.agents.contracts import Contract
from askmydata.agents.supervisor import AgentTeam
from askmydata.connectors import Capabilities, Connector, QueryResult, Schema
from askmydata.faults.errors import (
    PREFIX,
    InjectedAgentError,
    InjectedLLMTimeoutError,
    InjectedSourceUnavailableError,
    InjectedSQLError,
)
from askmydata.faults.injector import FaultInjector
from askmydata.harness.models import Message, ToolSpec
from askmydata.llm import LLMAdapter, LLMResponse


class FaultyLLM:
    """A model adapter whose calls time out when `llm_timeout` fires for `target`.

    The error is raised at once instead of waiting for the loop's timeout, so the scenario
    takes no time and does not depend on the machine's speed.
    """

    def __init__(self, llm: LLMAdapter, injector: FaultInjector, target: str = "llm") -> None:
        self.llm = llm
        self.injector = injector
        self.target = target

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        max_output_tokens: int | None = None,
    ) -> LLMResponse:
        if self.injector.fires("llm_timeout", self.target):
            raise InjectedLLMTimeoutError(f"{PREFIX}the model did not answer in time")
        return await self.llm.complete(messages, tools, max_output_tokens)


class FaultyConnector:
    """A data source whose calls fail when `sql_error` or `tool_unavailable` fires.

    `target` is the name of the source. `tool_unavailable` applies to `schema` and `execute`,
    so every tool that reads the source fails; `sql_error` applies to `execute` only.
    """

    def __init__(self, connector: Connector, injector: FaultInjector, target: str) -> None:
        self.connector = connector
        self.injector = injector
        self.target = target

    @property
    def capabilities(self) -> Capabilities:
        return self.connector.capabilities

    async def schema(self) -> Schema:
        self._check_available()
        return await self.connector.schema()

    async def execute(self, sql: str) -> QueryResult:
        self._check_available()
        if self.injector.fires("sql_error", self.target):
            raise InjectedSQLError(f"{PREFIX}the query failed on the source")
        return await self.connector.execute(sql)

    async def aclose(self) -> None:
        await self.connector.aclose()

    def _check_available(self) -> None:
        if self.injector.fires("tool_unavailable", self.target):
            raise InjectedSourceUnavailableError(f"{PREFIX}the source cannot be reached")


class FaultyAgent[InputT: Contract, OutputT: Contract]:
    """An agent whose runs fail when `agent_failure` fires for its name."""

    def __init__(self, agent: Agent[InputT, OutputT], injector: FaultInjector) -> None:
        self.agent = agent
        self.injector = injector

    @property
    def name(self) -> str:
        return self.agent.name

    async def run(self, request: InputT, context: RunContext) -> OutputT:
        if self.injector.fires("agent_failure", self.name):
            raise InjectedAgentError(f"{PREFIX}agent {self.name} failed")
        return await self.agent.run(request, context)


def faulty_team(team: AgentTeam, injector: FaultInjector) -> AgentTeam:
    """`team` with each agent wrapped, or `team` itself when nothing is injected."""
    if not injector.enabled:
        return team
    return AgentTeam(
        discovery=FaultyAgent(team.discovery, injector),
        sql_analyst=FaultyAgent(team.sql_analyst, injector),
        validator=FaultyAgent(team.validator, injector),
    )
