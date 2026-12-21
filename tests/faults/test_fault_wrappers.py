"""Each wrapper raises the error its fault imitates, and is transparent otherwise (#25)."""

import asyncio

import pytest

from askmydata.agents import AgentError, RunContext
from askmydata.agents.contracts import DiscoveryInput, DiscoveryOutput
from askmydata.agents.supervisor import AgentTeam
from askmydata.connectors import Capabilities, ConnectorError, QueryResult, Schema
from askmydata.errors import error_code, is_retryable
from askmydata.faults import (
    FaultInjector,
    FaultPlan,
    FaultyAgent,
    FaultyConnector,
    FaultyLLM,
    InjectedAgentError,
    InjectedLLMTimeoutError,
    InjectedSourceUnavailableError,
    InjectedSQLError,
    faulty_team,
)
from askmydata.harness.models import AssistantMessage, TokenUsage, UserMessage
from askmydata.llm import LLMResponse, LLMTimeoutError
from askmydata.llm.mock import MockAdapter

CAPABILITIES = Capabilities(dialect="duckdb", supports_joins=True, max_rows=10)
RESULT = QueryResult(columns=("n",), rows=((1,),))
QUESTION = [UserMessage(content="How many?")]


class Source:
    def __init__(self) -> None:
        self.closed = False

    @property
    def capabilities(self) -> Capabilities:
        return CAPABILITIES

    async def schema(self) -> Schema:
        return Schema()

    async def execute(self, sql: str) -> QueryResult:
        return RESULT

    async def aclose(self) -> None:
        self.closed = True


class Discovery:
    name = "discovery"

    async def run(self, request: DiscoveryInput, context: RunContext) -> DiscoveryOutput:
        raise AssertionError("not called in these tests")


def injector(spec: str) -> FaultInjector:
    return FaultInjector(FaultPlan.parse(spec))


@pytest.mark.parametrize(
    ("error", "code", "retryable"),
    [
        (InjectedLLMTimeoutError, "llm_timeout", True),
        (InjectedSQLError, "source_error", False),
        (InjectedSourceUnavailableError, "source_unavailable", True),
        (InjectedAgentError, "agent_failed", True),
    ],
)
def test_an_injected_error_behaves_like_the_real_one(
    error: type[Exception], code: str, retryable: bool
) -> None:
    assert (error_code(error("x")), is_retryable(error("x"))) == (code, retryable)


def test_the_model_times_out_only_when_the_fault_fires() -> None:
    answer = LLMResponse(message=AssistantMessage(content="1"), usage=TokenUsage(), model="mock")
    llm = FaultyLLM(MockAdapter([answer]), injector("llm_timeout@planner:1"), "planner")

    with pytest.raises(LLMTimeoutError, match="Injected fault"):
        asyncio.run(llm.complete(QUESTION))
    assert asyncio.run(llm.complete(QUESTION, max_output_tokens=5)) == answer


def test_a_model_of_another_target_is_not_affected() -> None:
    answer = LLMResponse(message=AssistantMessage(content="1"), usage=TokenUsage(), model="mock")
    llm = FaultyLLM(MockAdapter([answer]), injector("llm_timeout@planner"), "validator")

    assert asyncio.run(llm.complete(QUESTION)) == answer


def test_a_sql_error_fails_queries_but_not_the_schema() -> None:
    source = FaultyConnector(Source(), injector("sql_error@shop"), "shop")

    with pytest.raises(ConnectorError, match="Injected fault"):
        asyncio.run(source.execute("SELECT 1"))
    assert asyncio.run(source.schema()) == Schema()


def test_an_unavailable_source_fails_queries_and_the_schema() -> None:
    source = FaultyConnector(Source(), injector("tool_unavailable@shop:2"), "shop")

    with pytest.raises(InjectedSourceUnavailableError):
        asyncio.run(source.schema())
    with pytest.raises(InjectedSourceUnavailableError):
        asyncio.run(source.execute("SELECT 1"))
    assert asyncio.run(source.execute("SELECT 1")) == RESULT


def test_a_faulty_source_passes_capabilities_and_closing_through() -> None:
    wrapped = Source()
    source = FaultyConnector(wrapped, injector("sql_error"), "shop")

    asyncio.run(source.aclose())

    assert source.capabilities == CAPABILITIES
    assert wrapped.closed


def test_an_agent_fails_before_running_when_the_fault_fires() -> None:
    agent = FaultyAgent(Discovery(), injector("agent_failure@discovery"))
    request = DiscoveryInput(question="How many orders?")

    assert agent.name == "discovery"
    with pytest.raises(AgentError, match="Injected fault: agent discovery failed"):
        asyncio.run(agent.run(request, RunContext()))


def test_a_team_is_left_as_is_when_nothing_is_injected() -> None:
    team = AgentTeam(Discovery(), Discovery(), Discovery())  # type: ignore[arg-type]  # only identity matters

    assert faulty_team(team, FaultInjector()) is team
    assert isinstance(faulty_team(team, injector("sql_error")).validator, FaultyAgent)
