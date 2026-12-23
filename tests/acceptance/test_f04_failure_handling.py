"""Acceptance test F04: inject a tool failure; the maximum number of attempts is respected and
the run ends, never loops (#26).

Everything is real except the model and two agents: `ask`, the supervisor, the SQL Analyst, its
agentic loop, the tool registry and its retries, the DuckDB source and the event log on disk.
The model is the scripted mock adapter and the network is blocked (`offline` fixture), so the
test is deterministic and runs offline. Discovery and the Validator are stubs with fixed outputs,
as in F02: the failure is in the SQL Analyst's tool. The fault is injected by the fault injection
framework (#25): the source behind `run_sql` cannot be reached.

The tool retry limit is set to 3 attempts, not the default 2, so the test shows the configured
limit is the one respected.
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
    ValidatorInput,
    ValidatorOutput,
)
from askmydata.agents.sql_analyst import SQLAnalyst
from askmydata.agents.sql_analyst.analyst import ANALYST_LIMITS
from askmydata.agents.supervisor import AgentTeam, Answer, Supervisor
from askmydata.ask import Failure, ask
from askmydata.connectors import Column, CsvConnector, Table
from askmydata.faults import FaultInjector, FaultPlan, FaultyConnector
from askmydata.harness.models import AssistantMessage, Event, TokenUsage, ToolCall
from askmydata.harness.retry import RetryPolicy
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMResponse
from askmydata.llm.mock import MockAdapter

pytestmark = pytest.mark.usefixtures("offline")

SOURCE = "shop"
MAX_ATTEMPTS = 3
"""The configured tool retry limit: each `run_sql` call reaches the source at most 3 times."""
LIMITS = ANALYST_LIMITS.model_copy(
    update={"max_iterations": 2, "tool_retry": RetryPolicy(max_attempts=MAX_ATTEMPTS)}
)
DEADLINE = 10.0
"""Seconds after which the test fails: a run that loops would never end on its own."""

COUNT = "SELECT COUNT(*) AS delivered FROM shop.orders WHERE status = 'delivered'"
ORDERS = Table(
    name="shop.orders",
    columns=(
        Column(name="order_id", data_type="BIGINT"),
        Column(name="status", data_type="VARCHAR"),
    ),
)


def step(step_id: str, agent: str, task: str, *depends_on: str) -> dict[str, Any]:
    return {"id": step_id, "agent": agent, "task": task, "reason": "R.", "depends_on": depends_on}


PLAN = {
    "steps": [
        step("t1", "discovery", "Find the orders table."),
        step("t2", "sql_analyst", "Count delivered orders.", "t1"),
        step("t3", "validator", "Check the count.", "t2"),
    ]
}


class Discovery:
    name = "discovery"

    async def run(self, request: DiscoveryInput, context: RunContext) -> DiscoveryOutput:
        return DiscoveryOutput(context=DataContext(data_source=SOURCE, tables=(ORDERS,)))


class Validator:
    name = "validator"

    async def run(self, request: ValidatorInput, context: RunContext) -> ValidatorOutput:
        return ValidatorOutput(verdict="valid", reasons=("Correct filter.",))


def scripted(*messages: AssistantMessage) -> MockAdapter:
    usage = TokenUsage(input_tokens=10, output_tokens=5)
    return MockAdapter([LLMResponse(message=m, usage=usage, model="mock") for m in messages])


def run_sql(call_id: str) -> AssistantMessage:
    call = ToolCall(id=call_id, name="run_sql", arguments={"sql": COUNT})
    return AssistantMessage(tool_calls=(call,))


def reply(query_id: int) -> AssistantMessage:
    return AssistantMessage(content=json.dumps({"query_id": query_id, "analysis": "20 orders."}))


class Question:
    """`ask` with the source behind `run_sql` failing as `spec` says."""

    def __init__(self, tmp_path: Path, spec: str, analyst_model: MockAdapter) -> None:
        self.root = tmp_path / "data"
        (self.root / SOURCE).mkdir(parents=True)
        rows = [f"{i},{'delivered' if i % 3 else 'cancelled'}" for i in range(1, 31)]
        (self.root / SOURCE / "orders.csv").write_text("order_id,status\n" + "\n".join(rows))
        self.trace = EventLog(tmp_path / "traces", {})
        self.injector = FaultInjector(FaultPlan.parse(spec))
        self.planner_model = scripted(AssistantMessage(content=json.dumps(PLAN)))
        self.analyst_model = analyst_model

    def ask(self) -> Answer | Failure:
        async def go() -> Answer | Failure:
            connector = await CsvConnector.open(self.root)
            source = FaultyConnector(connector, self.injector, SOURCE)
            try:
                analyst = SQLAnalyst(
                    self.analyst_model, {SOURCE: source}.__getitem__, self.trace, LIMITS
                )
                team = AgentTeam(Discovery(), analyst, Validator())
                supervisor = Supervisor(
                    self.planner_model, team, lambda _: connector.capabilities, self.trace
                )
                async with asyncio.timeout(DEADLINE):
                    return await ask(supervisor, "How many orders were delivered?", SOURCE)
            finally:
                await source.aclose()

        return asyncio.run(go())

    def events(self, kind: str) -> list[dict[str, Any]]:
        everything: list[Event] = [
            event for path in self.trace.directory.iterdir() for event in self.trace.load(path.stem)
        ]
        everything.sort(key=lambda event: event.timestamp)
        return [e.payload.model_dump(mode="json") for e in everything if e.type == kind]


def test_a_tool_that_keeps_failing_is_tried_max_attempts_times_then_the_run_fails(
    tmp_path: Path,
) -> None:
    question = Question(
        tmp_path, "tool_unavailable@shop", scripted(*(run_sql(f"c{n}") for n in range(1, 5)))
    )

    outcome = question.ask()

    # An explicit failure, not an exception, a hang or an empty answer.
    assert isinstance(outcome, Failure)
    assert (outcome.code, outcome.retryable) == ("step_failed", False)
    # 2 runs of the step (max_runs_per_input) × 2 tool calls (max_iterations) × 3 attempts.
    tool_calls = question.events("tool_call")
    assert len(tool_calls) == 4
    assert question.injector.injected == len(tool_calls) * MAX_ATTEMPTS
    assert {(e["observation"]["status"], e["observation"]["error_code"]) for e in tool_calls} == {
        ("error", "source_unavailable")
    }
    # Each call shows every failed attempt before the last one, never more than the limit.
    retries = question.events("retry")
    assert [r["attempt"] for r in retries] == [1, 2] * len(tool_calls)
    assert {(r["target"], r["max_attempts"]) for r in retries} == {("tool", MAX_ATTEMPTS)}
    # The supervisor ran the step again once, then stopped at its own limit.
    decisions = [(e["decision"], e["limit"]) for e in question.events("arbitration")]
    assert decisions == [("retry", None), ("fail", "max_runs_per_input")]
    assert question.events("failure")[0]["code"] == "step_failed"
    assert len(question.analyst_model.calls) == 4  # every scripted reply used, no more


def test_a_tool_that_fails_less_than_max_attempts_times_recovers(tmp_path: Path) -> None:
    failing = MAX_ATTEMPTS - 1
    question = Question(
        tmp_path, f"tool_unavailable@shop:{failing}", scripted(run_sql("c1"), reply(1))
    )

    outcome = question.ask()

    assert isinstance(outcome, Answer)
    assert [r.query.result.rows for r in outcome.results] == [((20,),)]
    [tool_call] = question.events("tool_call")
    assert tool_call["observation"]["status"] == "ok"
    assert [r["attempt"] for r in question.events("retry")] == list(range(1, failing + 1))
    assert question.injector.injected == failing
    assert question.events("arbitration") == []  # recovered inside the tool call
