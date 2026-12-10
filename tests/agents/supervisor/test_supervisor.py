import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from askmydata.agents import AgentError, RunContext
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
from askmydata.agents.supervisor import AgentTeam, Answer, StepFailedError, Supervisor
from askmydata.connectors import Capabilities, Column, QueryResult, Table
from askmydata.harness.models import (
    AssistantMessage,
    DelegationStartedPayload,
    Event,
    PlanPayload,
    TokenUsage,
)
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMResponse
from askmydata.llm.mock import MockAdapter

QUESTION = "Compare the average order value of web and mobile orders in 2025."
ORDERS = Table(name="ecommerce.orders", columns=(Column(name="amount", data_type="DOUBLE"),))
VALUES = {"Average web order value in 2025.": 82.4, "Average mobile order value in 2025.": 67.1}


def step(step_id: str, agent: str, task: str, *depends_on: str) -> dict[str, Any]:
    return {"id": step_id, "agent": agent, "task": task, "reason": "R.", "depends_on": depends_on}


PLAN = {
    "steps": [
        step("t1", "discovery", "Find the orders table."),
        step("t2", "sql_analyst", "Average web order value in 2025.", "t1"),
        step("t3", "sql_analyst", "Average mobile order value in 2025.", "t1"),
        step("t4", "validator", "Check web.", "t2"),
        step("t5", "validator", "Check mobile.", "t3"),
    ]
}
TEXT = "Web orders were worth more on average in 2025: 82.4 against 67.1."


class Discovery:
    name = "discovery"

    async def run(self, request: DiscoveryInput, context: RunContext) -> DiscoveryOutput:
        return DiscoveryOutput(context=DataContext(data_source="ecommerce", tables=(ORDERS,)))


class Analyst:
    name = "sql_analyst"

    def __init__(self, failing: bool = False) -> None:
        self.failing = failing

    async def run(self, request: SQLAnalystInput, context: RunContext) -> SQLAnalystOutput:
        if self.failing:
            raise AgentError("max_iterations")
        value = VALUES[request.task]
        result = QueryResult(columns=("aov",), rows=((value,),))
        query = ExecutedQuery(sql=f"SELECT {value} AS aov", result=result)
        return SQLAnalystOutput(query=query, analysis=f"The average is {value}.")


class Validator:
    name = "validator"

    async def run(self, request: ValidatorInput, context: RunContext) -> ValidatorOutput:
        return ValidatorOutput(verdict="valid", reasons=("Correct filters and period.",))


def reply(content: dict[str, Any]) -> LLMResponse:
    message = AssistantMessage(content=json.dumps(content))
    return LLMResponse(message=message, usage=TokenUsage(), model="mock")


class Scenario:
    def __init__(self, tmp_path: Path, analyst: Analyst | None = None) -> None:
        self.model = MockAdapter([reply(PLAN), reply({"answer": TEXT})])
        self.trace = EventLog(tmp_path / "traces", {})
        team = AgentTeam(Discovery(), analyst or Analyst(), Validator())
        capabilities = Capabilities(dialect="duckdb", supports_joins=True, max_rows=1000)
        self.supervisor = Supervisor(self.model, team, lambda _: capabilities, self.trace)
        self.context = RunContext()

    def answer(self) -> Answer:
        return asyncio.run(self.supervisor.answer(QUESTION, "ecommerce", self.context))

    def events(self) -> list[Event]:
        return self.trace.load(self.context.session_id)

    def all_events(self) -> list[Event]:
        return [e for p in self.trace.directory.iterdir() for e in self.trace.load(p.stem)]


def test_a_question_is_planned_delegated_and_answered(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)

    answer = scenario.answer()

    assert answer.text == TEXT
    assert answer.verification == "verified"
    assert [r.query.sql for r in answer.results] == ["SELECT 82.4 AS aov", "SELECT 67.1 AS aov"]
    assert answer.sources.tables == ("ecommerce.orders",)
    assert len(scenario.model.calls) == 2  # planning, then synthesis


def test_the_user_session_shows_every_decision_and_ends_with_the_answer(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)

    scenario.answer()

    events = scenario.events()
    assert events[-1].type == "answer"
    started = {e.payload.agent for e in events if isinstance(e.payload, DelegationStartedPayload)}
    assert started == {"discovery", "sql_analyst", "validator"}
    # The plan is in the planning session, a child of the user's session.
    [plan] = [e for e in scenario.all_events() if isinstance(e.payload, PlanPayload)]
    assert plan.session_id != scenario.context.session_id


def test_a_failure_is_raised_and_no_answer_is_recorded(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, Analyst(failing=True))

    with pytest.raises(StepFailedError):
        scenario.answer()

    assert "answer" not in {e.type for e in scenario.all_events()}
    assert len(scenario.model.calls) == 1  # no synthesis call
