"""An injected agent failure through the real supervisor and `ask` (#25).

The model is scripted and the agents are stubs with fixed outputs, as in the F02 tests: what is
tested is the supervisor's arbitration of a failing agent, not the agents themselves.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from askmydata.agents import RunContext
from askmydata.agents.contracts import (
    DataContext,
    DiscoveryInput,
    DiscoveryOutput,
    ExecutedQuery,
    SQLAnalystInput,
    SQLAnalystOutput,
    ValidatorInput,
    ValidatorOutput,
)
from askmydata.agents.supervisor import AgentTeam, Answer, Supervisor
from askmydata.ask import Failure, ask
from askmydata.connectors import Capabilities, Column, QueryResult, Table
from askmydata.faults import FaultInjector, FaultPlan, faulty_team
from askmydata.harness.models import AssistantMessage, TokenUsage
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMResponse
from askmydata.llm.mock import MockAdapter

pytestmark = pytest.mark.usefixtures("offline")

TASK = "Number of delivered orders in 2025."
ORDERS = Table(name="ecommerce.orders", columns=(Column(name="status", data_type="VARCHAR"),))
PLAN = {
    "steps": [
        {
            "id": "t1",
            "agent": "discovery",
            "task": "Find orders.",
            "reason": "R.",
            "depends_on": [],
        },
        {"id": "t2", "agent": "sql_analyst", "task": TASK, "reason": "R.", "depends_on": ["t1"]},
        {"id": "t3", "agent": "validator", "task": "Check.", "reason": "R.", "depends_on": ["t2"]},
    ]
}
TEXT = "1532 orders were delivered in 2025."


class Discovery:
    name = "discovery"

    async def run(self, request: DiscoveryInput, context: RunContext) -> DiscoveryOutput:
        return DiscoveryOutput(context=DataContext(data_source="ecommerce", tables=(ORDERS,)))


class Analyst:
    name = "sql_analyst"

    def __init__(self) -> None:
        self.runs = 0

    async def run(self, request: SQLAnalystInput, context: RunContext) -> SQLAnalystOutput:
        self.runs += 1
        result = QueryResult(columns=("delivered",), rows=((1532,),))
        query = ExecutedQuery(sql="SELECT 1532 AS delivered", result=result)
        return SQLAnalystOutput(query=query, analysis="1532 orders.")


class Validator:
    name = "validator"

    async def run(self, request: ValidatorInput, context: RunContext) -> ValidatorOutput:
        return ValidatorOutput(verdict="valid", reasons=("Correct.",))


def response(content: dict[str, Any]) -> LLMResponse:
    message = AssistantMessage(content=json.dumps(content))
    return LLMResponse(message=message, usage=TokenUsage(), model="mock")


def answer(tmp_path: Path, spec: str) -> tuple[Answer | Failure, Analyst, list[str]]:
    """The outcome of the question with `spec` injected, the analyst, and the trace's errors."""
    model = MockAdapter([response(PLAN), response({"answer": TEXT})])
    trace = EventLog(tmp_path / "traces", {})
    analyst = Analyst()
    team = faulty_team(
        AgentTeam(Discovery(), analyst, Validator()), FaultInjector(FaultPlan.parse(spec))
    )
    capabilities = Capabilities(dialect="duckdb", supports_joins=True, max_rows=1000)
    supervisor = Supervisor(model, team, lambda _: capabilities, trace)
    outcome = asyncio.run(ask(supervisor, "How many orders were delivered?", "ecommerce"))
    error_types = [
        line_type
        for path in sorted(trace.directory.iterdir())
        for event in trace.load(path.stem)
        if (line_type := getattr(event.payload, "error_type", None))
    ]
    return outcome, analyst, error_types


def test_an_agent_failing_once_is_run_again_by_the_supervisor(tmp_path: Path) -> None:
    outcome, analyst, error_types = answer(tmp_path, "agent_failure@sql_analyst:1")

    assert isinstance(outcome, Answer)
    assert [r.query.sql for r in outcome.results] == ["SELECT 1532 AS delivered"]
    assert analyst.runs == 1  # the injected failure stopped the first run before the agent
    assert "InjectedAgentError" in error_types


def test_an_agent_that_always_fails_ends_with_an_explicit_failure(tmp_path: Path) -> None:
    outcome, analyst, error_types = answer(tmp_path, "agent_failure@sql_analyst")

    assert isinstance(outcome, Failure)
    assert (outcome.code, outcome.retryable) == ("step_failed", False)
    assert analyst.runs == 0
    assert "InjectedAgentError" in error_types


def test_the_same_agent_failures_give_the_same_outcome(tmp_path: Path) -> None:
    first = answer(tmp_path / "first", "agent_failure@sql_analyst")
    second = answer(tmp_path / "second", "agent_failure@sql_analyst")

    assert (first[0].model_dump(exclude={"session_id"}), first[2]) == (
        second[0].model_dump(exclude={"session_id"}),
        second[2],
    )
